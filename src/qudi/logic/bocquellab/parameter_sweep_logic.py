# -*- coding: utf-8 -*-
"""
Parameter sweep: repeats a CW ODMR scan or a pulsed measurement (e.g. Rabi) for a list of microwave powers
or frequencies, collects every step's trace into a 2D map, fits each step and saves the result.

Copyright (c) 2021, the qudi developers. See the AUTHORS.md file at the top-level directory of this
distribution and on <https://github.com/Ulm-IQO/qudi-iqo-modules/>

This file is part of qudi.

Qudi is free software: you can redistribute it and/or modify it under the terms of
the GNU Lesser General Public License as published by the Free Software Foundation,
either version 3 of the License, or (at your option) any later version.

Qudi is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
See the GNU Lesser General Public License for more details.

You should have received a copy of the GNU Lesser General Public License along with qudi.
If not, see <https://www.gnu.org/licenses/>.
"""

__all__ = ['BocquelLabParameterSweepLogic']

import os
import time
import datetime

import numpy as np
from PySide6 import QtCore

from qudi.core.module import LogicBase
from qudi.core.connector import Connector
from qudi.core.configoption import ConfigOption
from qudi.core.statusvariable import StatusVar
from qudi.util.mutex import RecursiveMutex
from qudi.util.network import netobtain
from qudi.util.fit_models.lorentzian import Lorentzian
from qudi.util.fit_models.sine import ExponentialDecaySine

# Results of the per-step fit: key -> (label, unit)
ODMR_FIT_QUANTITIES = {'center': ('Resonance', 'Hz'),
                       'fwhm': ('Linewidth (FWHM)', 'Hz'),
                       'contrast': ('Contrast', '%')}
PULSED_FIT_QUANTITIES = {'rabi_frequency': ('Rabi frequency', 'Hz'),
                         'pi_pulse': ('Pi pulse', 's'),
                         'contrast': ('Contrast', '%'),
                         'decay': ('Decay time', 's')}
# swept parameters: key -> label; which measurement can sweep which
PARAMETER_LABELS = {'power': 'Microwave power', 'frequency': 'Microwave frequency', 'laser_power': 'Laser power'}
PARAMETERS_PER_MEASUREMENT = {'odmr': ('power', 'laser_power'), 'pulsed': ('power', 'frequency', 'laser_power')}
LASER_SETTLE_TIME = 1.5  # s between a laser power change and the start of the measurement


class BocquelLabParameterSweepLogic(LogicBase):
    """ Repeats an ODMR scan or a pulsed measurement for a list of microwave powers, laser powers or (pulsed
    only) microwave frequencies, using the existing logic modules (their GUIs keep working and show every step):

    - 'odmr': odmr_logic runs its usual scan (frequency ranges, data rate as set in the ODMR GUI) with the
      scan power (or laser power) of each step, for 'step_time' seconds. Fit: Lorentzian dip (resonance, FWHM,
      contrast).
    - 'pulsed': the loaded pulse sequence (e.g. rabi) runs with the external microwave power or frequency (or
      laser power) of each step, for 'step_time' seconds of counting or 'step_sweeps' sweeps (whichever comes
      first; checked at every analysis of the pulsed logic, i.e. every "analysis interval" of the pulsed GUI).
      The sequence is not changed. Fit: exponentially decaying sine (Rabi frequency, pi pulse, contrast, decay).
      Refused while a laser with run modes is in constant power (no pulsed contrast without modulation).
    - laser power: the modulation ON power if the laser is in digital modulation, else its power setpoint; the
      measurement starts 1.5 s after the change; the power the laser reports is saved per step.

    Data: save_data() at any time (also automatically at the end): a 2D matrix file (first row the x axis,
    first column the swept values), the fit results per step and a figure, each with every setting of the
    sweep, the measurement, the microwave and the laser in the header.

    Optionally the NV is refocused (optimizer) before every n-th step. The confocal scan needs the laser in
    constant power: with a laser logic that has run modes (BocquelLabLaserLogic + Cobolt), a laser in digital
    modulation is put in constant power for the refocus and back to digital modulation afterwards.

    At the end (or on stop) the swept parameter is set back to its value before the sweep, and the data are
    saved in the daily data folder (2D map, fit results per step, figure). A stop discards the unfinished step.

    Example config for copy-paste:

    parameter_sweep_logic:
        module.Class: 'bocquellab.parameter_sweep_logic.BocquelLabParameterSweepLogic'
        options:
            power_unit: 'gain'  # unit of the microwave "power" of both measurements ('dBm' or 'gain')
            odmr_channel: null  # data channel of the ODMR logic; null = the first one
        connect:
            odmr_logic: 'odmr_logic_rfsoc'  # optional
            pulsed_master_logic: 'pulsed_master_logic_rfsoc'  # optional
            optimize_logic: 'scanning_optimize_logic'  # optional, for the refocus
            laser_logic: 'laser_logic'  # optional, laser run mode switch around the refocus
    """

    _odmr_logic = Connector(name='odmr_logic', interface='OdmrLogic', optional=True)
    _pulsed_master_logic = Connector(name='pulsed_master_logic', interface='PulsedMasterLogic', optional=True)
    _optimize_logic = Connector(name='optimize_logic', interface='ScanningOptimizeLogic', optional=True)
    _laser_logic = Connector(name='laser_logic', interface='LaserLogic', optional=True)

    _power_unit = ConfigOption(name='power_unit', default='dBm', missing='nothing')
    _odmr_channel = ConfigOption(name='odmr_channel', default=None, missing='nothing')
    _refocus_timeout = ConfigOption(name='refocus_timeout', default=300.0, missing='nothing')

    _measurement = StatusVar(name='measurement', default='pulsed')  # 'odmr' or 'pulsed'
    _parameter = StatusVar(name='parameter', default='power')  # 'power', 'frequency' (pulsed), 'laser_power'
    _start = StatusVar(name='start', default=4000.0)
    _stop = StatusVar(name='stop', default=16000.0)
    _points = StatusVar(name='points', default=7)
    _step_time = StatusVar(name='step_time', default=300.0)  # s per step
    _step_sweeps = StatusVar(name='step_sweeps', default=0)  # pulsed: sweeps per step, 0 = no limit
    _refocus_every = StatusVar(name='refocus_every', default=0)  # refocus before every n-th step, 0 = never

    sigSettingsUpdated = QtCore.Signal(dict)
    sigStateUpdated = QtCore.Signal(bool)  # sweep running
    sigStatusUpdated = QtCore.Signal(dict)  # step, steps, value, phase, step_elapsed, step_sweeps
    sigDataUpdated = QtCore.Signal()

    # internal: run other logics' slots in their own threads
    _sigOdmrStart = QtCore.Signal()
    _sigOdmrStop = QtCore.Signal()
    _sigOptimize = QtCore.Signal(bool)
    _sigNextStep = QtCore.Signal()

    _PHASE_IDLE, _PHASE_REFOCUS, _PHASE_MEASURE = 'idle', 'refocus', 'measure'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = RecursiveMutex()
        self._poll_timer = None
        self._values = np.zeros(0)
        self._x = None
        self._x_unit = ''
        self._map = np.zeros((0, 0))
        self._errors = np.zeros((0, 0))
        self._fits = dict()
        self._fit_errors = dict()
        self._fit_curves = dict()
        self._step = -1
        self._phase = self._PHASE_IDLE
        self._stop_requested = False
        self._step_started = 0.0
        self._measure_running = False
        self._stop_sent = False
        self._count_time = 0.0
        self._sweeps = 0
        self._timer_interval = 5.0
        self._refocus_started = False
        self._laser_was_modulated = False
        self._restore = None
        self._restore_info = None
        self._laser_digital = False
        self._applied = np.zeros(0)
        self._parameters_at_start = dict()
        self._run_measurement = None
        self._run_parameter = None
        self._started_at = None
        self._last_save_path = None
        self._connections = list()

    # ------------------------------------------------------------------------------------------- lifecycle
    def on_activate(self):
        if self._power_unit not in ('dBm', 'gain'):
            raise ValueError(f"power_unit must be 'dBm' or 'gain', got {self._power_unit!r}.")
        if self._odmr_logic() is None and self._pulsed_master_logic() is None:
            raise ValueError('Connect odmr_logic and / or pulsed_master_logic.')
        if self._measurement not in self.available_measurements:
            self._measurement = self.available_measurements[0]
        if self._parameter not in self.available_parameters(self._measurement):
            self._parameter = 'power'
        self._poll_timer = QtCore.QTimer()
        self._poll_timer.setInterval(500)
        self._poll_timer.timeout.connect(self._poll_step, QtCore.Qt.ConnectionType.QueuedConnection)
        self._sigNextStep.connect(self._next_step, QtCore.Qt.ConnectionType.QueuedConnection)
        queued = QtCore.Qt.ConnectionType.QueuedConnection
        odmr = self._odmr_logic()
        if odmr is not None:
            self._sigOdmrStart.connect(odmr.start_odmr_scan, queued)
            self._sigOdmrStop.connect(odmr.stop_odmr_scan, queued)
            self._connect(odmr.sigScanStateUpdated, self._odmr_state_updated)
            self._connect(odmr.sigScanDataUpdated, self._live_data_updated)
        pulsed = self._pulsed_master_logic()
        if pulsed is not None:
            self._connect(pulsed.sigMeasurementStatusUpdated, self._pulsed_state_updated)
            self._connect(pulsed.sigMeasurementDataUpdated, self._live_data_updated)
            self._connect(pulsed.sigTimerUpdated, self._pulsed_timer_updated)
            try:
                self._timer_interval = float(netobtain(pulsed.timer_interval))
            except Exception:
                pass
        optimizer = self._optimize_logic()
        if optimizer is not None:
            self._sigOptimize.connect(optimizer.toggle_optimize, queued)
            self._connect(optimizer.sigOptimizeStateChanged, self._optimize_state_updated)

    def on_deactivate(self):
        if self._phase != self._PHASE_IDLE:
            self._stop_requested = True
            self._abort_running_parts()
            self._finish('module deactivated')
        self._poll_timer.stop()
        self._poll_timer.timeout.disconnect()
        self._sigNextStep.disconnect()
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._connections = list()
        for signal in (self._sigOdmrStart, self._sigOdmrStop, self._sigOptimize):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _connect(self, signal, slot):
        signal.connect(slot, QtCore.Qt.ConnectionType.QueuedConnection)
        self._connections.append((signal, slot))

    # ------------------------------------------------------------------------------------------- settings
    @property
    def available_measurements(self):
        result = list()
        if self._odmr_logic() is not None:
            result.append('odmr')
        if self._pulsed_master_logic() is not None:
            result.append('pulsed')
        return result

    def available_parameters(self, measurement):
        """ Parameters this measurement can sweep with the connected modules. """
        return tuple(p for p in PARAMETERS_PER_MEASUREMENT.get(measurement, ('power',))
                     if p != 'laser_power' or self._laser_logic() is not None)

    @property
    def power_unit(self):
        return self._power_unit

    @property
    def laser_power_range(self):
        """ (min, max) laser power in W, or None without laser logic. """
        laser = self._laser_logic()
        return None if laser is None else tuple(float(v) for v in netobtain(laser.power_range))

    @property
    def refocus_available(self):
        return self._optimize_logic() is not None

    @property
    def settings(self):
        with self._lock:
            return {'measurement': self._measurement, 'parameter': self._parameter, 'start': float(self._start),
                    'stop': float(self._stop), 'points': int(self._points), 'step_time': float(self._step_time),
                    'step_sweeps': int(self._step_sweeps), 'refocus_every': int(self._refocus_every)}

    @QtCore.Slot(dict)
    def set_settings(self, settings):
        """ Change any of the keys of ``settings`` (not while a sweep runs). """
        with self._lock:
            if self._phase != self._PHASE_IDLE:
                self.log.error('Sweep settings cannot change while a sweep runs.')
            else:
                try:
                    if 'measurement' in settings:
                        if settings['measurement'] not in self.available_measurements:
                            raise ValueError(f'Measurement "{settings["measurement"]}" is not connected.')
                        self._measurement = str(settings['measurement'])
                    if 'parameter' in settings:
                        if settings['parameter'] not in PARAMETER_LABELS:
                            raise ValueError(f'Unknown parameter "{settings["parameter"]}".')
                        self._parameter = str(settings['parameter'])
                    if self._parameter not in self.available_parameters(self._measurement):
                        self._parameter = 'power'
                    for key in ('start', 'stop', 'step_time'):
                        if key in settings:
                            setattr(self, f'_{key}', float(settings[key]))
                    for key in ('points', 'step_sweeps', 'refocus_every'):
                        if key in settings:
                            setattr(self, f'_{key}', max(0, int(settings[key])))
                    self._points = max(1, self._points)
                    self._step_time = max(1.0, self._step_time)
                except (ValueError, TypeError) as err:
                    self.log.error(f'Sweep settings not applied: {err}')
            self.sigSettingsUpdated.emit(self.settings)

    def sweep_values(self, settings=None):
        """ The values of the swept parameter (power in power_unit, or frequency in Hz). """
        s = self.settings if settings is None else settings
        values = np.linspace(s['start'], s['stop'], int(s['points']))
        if s['parameter'] == 'power' and self._power_unit == 'gain':
            values = np.round(values)
        return values

    # ------------------------------------------------------------------------------------------- results
    @property
    def running(self):
        return self._phase != self._PHASE_IDLE

    @property
    def data(self):
        """ dict: values (swept parameter), x (frequency / tau axis or None), map (steps x points, NaN where
        not measured), errors, fits {key: array}, fit_errors, fit_curves {step: (x, y)}, step (current),
        measurement, parameter, x_unit, value_unit.
        """
        with self._lock:
            return {'values': self._values.copy(), 'applied': self._applied.copy(),
                    'x': None if self._x is None else self._x.copy(),
                    'map': self._map.copy(), 'errors': self._errors.copy(),
                    'fits': {k: v.copy() for k, v in self._fits.items()},
                    'fit_errors': {k: v.copy() for k, v in self._fit_errors.items()},
                    'fit_curves': dict(self._fit_curves), 'step': self._step,
                    'measurement': self._run_measurement or self._measurement,
                    'parameter': self._run_parameter or self._parameter,
                    'x_unit': self._x_unit, 'value_unit': self._value_unit(self._run_parameter or self._parameter)}

    @property
    def fit_quantities(self):
        measurement = self._run_measurement or self._measurement
        return dict(ODMR_FIT_QUANTITIES if measurement == 'odmr' else PULSED_FIT_QUANTITIES)

    @property
    def last_save_path(self):
        return self._last_save_path

    def _value_unit(self, parameter):
        return {'frequency': 'Hz', 'laser_power': 'W'}.get(parameter, self._power_unit)

    # ------------------------------------------------------------------------------------------- run control
    @QtCore.Slot()
    def start_sweep(self):
        with self._lock:
            if self._phase != self._PHASE_IDLE:
                self.log.warning('A parameter sweep is already running.')
                return
            try:
                self._prepare()
            except Exception as err:
                self.log.error(f'Parameter sweep not started: {err}')
                self.sigStateUpdated.emit(False)
                return
            self.module_state.lock()
            self._phase = self._PHASE_MEASURE  # anything but idle; set properly by _next_step
            self._started_at = datetime.datetime.now()
            self.sigStateUpdated.emit(True)
            self.sigDataUpdated.emit()
            unit = self._value_unit(self._run_parameter)
            self.log.info(f'Parameter sweep started: {self._run_measurement} vs {self._run_parameter}, '
                          f'{len(self._values)} steps {self._values[0]:g} .. {self._values[-1]:g} {unit}.')
            self._sigNextStep.emit()

    @QtCore.Slot()
    def stop_sweep(self):
        with self._lock:
            if self._phase == self._PHASE_IDLE:
                self.sigStateUpdated.emit(False)
                return
            self._stop_requested = True
            self.log.info('Parameter sweep: stop requested, the unfinished step is discarded.')
            if self._phase == self._PHASE_REFOCUS and not self._refocus_started:
                self._finish('stopped')  # waiting for the laser switch only
                return
            self._abort_running_parts()

    def _prepare(self):
        """ Check everything before the first step; raise ValueError with the reason. """
        self._run_measurement, self._run_parameter = self._measurement, self._parameter
        if self._run_measurement not in self.available_measurements:
            raise ValueError(f'measurement "{self._run_measurement}" not connected')
        values = self.sweep_values()
        if self._run_measurement == 'odmr':
            odmr = self._odmr_logic()
            if odmr.module_state() != 'idle':
                raise ValueError('the ODMR logic is busy: stop the ODMR scan first')
            unit = getattr(odmr, 'power_unit', 'dBm')
            if unit != self._power_unit:
                raise ValueError(f'the ODMR source works in {unit}, this sweep in {self._power_unit} (power_unit)')
            constraints = odmr.microwave_constraints
            self._restore = {'scan_power': float(odmr.scan_power), 'run_time': float(odmr.runtime)}
            self._x_unit = 'Hz'
        else:
            pulsed = self._pulsed_master_logic()
            if pulsed.status_dict.get('measurement_running'):
                raise ValueError('a pulsed measurement is running: stop it first')
            mw = dict(netobtain(pulsed.ext_microwave_settings))
            if not mw.get('use_ext_microwave'):
                raise ValueError('"use ext. microwave" is not ticked in the pulsed GUI (Analysis tab)')
            constraints = pulsed.ext_microwave_constraints
            if constraints is None:
                raise ValueError('the pulsed logic has no external microwave connected')
            if not pulsed.loaded_asset or not pulsed.loaded_asset[0]:
                raise ValueError('no pulse sequence loaded: "Sample & Load" it in the pulsed GUI first')
            self._restore = {'power': float(mw['power']), 'frequency': float(mw['frequency'])}
            settings = netobtain(pulsed.measurement_settings)
            units = settings.get('units') or ('s', '')
            self._x_unit = units[0] if units else ''
        laser = self._laser_logic()
        laser_digital = False
        if laser is not None and getattr(laser, 'has_modulation', False):
            laser_digital = laser.is_digital_modulation(laser.modulation_settings)
            if self._run_measurement == 'pulsed' and not laser_digital:
                raise ValueError('the laser is in constant power: switch it to "Digital modulation" in the laser GUI '
                                 '(a pulsed measurement needs the laser switched by the pulse sequence)')
        if self._run_parameter == 'laser_power':
            if laser is None:
                raise ValueError('laser power sweep without a connected laser_logic')
            low, high = self.laser_power_range
            bad = [v for v in values if not low <= v <= high]
            if bad:
                raise ValueError(f'{len(bad)} laser power(s) outside {low * 1e3:g} .. {high * 1e3:g} mW '
                                 f'(e.g. {bad[0] * 1e3:g} mW)')
            self._laser_digital = laser_digital
            if laser_digital:
                self._restore['laser_modulation_power'] = float(laser.modulation_settings['modulation_power'])
            else:
                self._restore['laser_power_setpoint'] = float(netobtain(laser.power_setpoint))
        else:
            check = constraints.power_in_range if self._run_parameter == 'power' else constraints.frequency_in_range
            bad = [v for v in values if not check(float(v))[0]]
            if bad:
                limits = (constraints.min_power, constraints.max_power) if self._run_parameter == 'power' else \
                    (constraints.min_frequency, constraints.max_frequency)
                raise ValueError(f'{len(bad)} value(s) outside the limits {limits[0]:g} .. {limits[1]:g} '
                                 f'{self._value_unit(self._run_parameter)} of the microwave source (e.g. {bad[0]:g})')
        if self._refocus_every > 0 and self._optimize_logic() is None:
            raise ValueError('refocus requested but no optimize_logic is connected')
        self._restore_info = dict(self._restore)
        self._applied = np.full(len(values), np.nan)
        self._parameters_at_start = self.collect_parameters(self._run_measurement)
        self._values = values
        self._x = None
        self._map = np.full((len(values), 0), np.nan)
        self._errors = np.full((len(values), 0), np.nan)
        quantities = ODMR_FIT_QUANTITIES if self._run_measurement == 'odmr' else PULSED_FIT_QUANTITIES
        self._fits = {k: np.full(len(values), np.nan) for k in quantities}
        self._fit_errors = {k: np.full(len(values), np.nan) for k in quantities}
        self._fit_curves = dict()
        self._step = -1
        self._stop_requested = False
        self._last_save_path = None

    @QtCore.Slot()
    def _next_step(self):
        with self._lock:
            if self._phase == self._PHASE_IDLE:
                return
            if self._stop_requested:
                self._finish('stopped')
                return
            self._step += 1
            if self._step >= len(self._values):
                self._finish('finished')
                return
            if self._refocus_every > 0 and self._step > 0 and self._step % self._refocus_every == 0:
                self._start_refocus()
            else:
                self._start_measurement()

    # ------------------------------------------------------------------------------------------- refocus
    def _start_refocus(self):
        self._phase = self._PHASE_REFOCUS
        self._refocus_started = False
        self._step_started = time.time()
        self._emit_status()
        laser = self._laser_logic()
        self._laser_was_modulated = False
        if laser is not None and getattr(laser, 'has_modulation', False):
            settings = laser.modulation_settings
            if laser.is_digital_modulation(settings):
                self._laser_was_modulated = True
                laser.set_constant_power_mode()
        delay_ms = 1500 if self._laser_was_modulated else 0  # let the laser settle in constant power
        QtCore.QTimer.singleShot(delay_ms, self._trigger_refocus)
        self._poll_timer.start()

    @QtCore.Slot()
    def _trigger_refocus(self):
        with self._lock:
            if self._phase != self._PHASE_REFOCUS:
                return
            if self._stop_requested:
                self._end_refocus()
                return
            self.log.info(f'Parameter sweep: refocus before {self._value_text(self._values[self._step])}.')
            self._sigOptimize.emit(True)

    @QtCore.Slot(bool, dict, object)
    def _optimize_state_updated(self, running, position, fit_data):
        with self._lock:
            if self._phase != self._PHASE_REFOCUS:
                return
            if running:
                self._refocus_started = True
            elif self._refocus_started:
                self._end_refocus()

    def _end_refocus(self):
        self._poll_timer.stop()
        if self._laser_was_modulated:
            self._laser_logic().set_digital_modulation()
            self._laser_was_modulated = False
        if self._stop_requested:
            self._finish('stopped')
        else:
            self._start_measurement()

    # ------------------------------------------------------------------------------------------- measurement
    def _start_measurement(self):
        self._phase = self._PHASE_MEASURE
        self._measure_running = False
        self._stop_sent = False
        self._count_time = 0.0
        self._sweeps = 0
        value = float(self._values[self._step])
        try:
            if self._run_parameter == 'laser_power':
                self._applied[self._step] = self._set_laser_power(value)
            elif self._run_measurement == 'odmr':
                odmr = self._odmr_logic()
                odmr.set_scan_power(value)
                applied = float(odmr.scan_power)
                if abs(applied - value) > 1e-6 * max(1.0, abs(value)):
                    raise RuntimeError(f'the ODMR logic took scan power {applied:g} instead of {value:g}')
                self._applied[self._step] = applied
            else:
                pulsed = self._pulsed_master_logic()
                # queued to the pulsed measurement logic: read back once the measurement runs (_measurement_state)
                pulsed.set_ext_microwave_settings({self._run_parameter: value, 'use_ext_microwave': True})
        except Exception as err:
            self.log.error(f'Parameter sweep aborted at {self._value_text(value)}: {err}')
            self._stop_requested = True
            self._finish('error')
            return
        self._step_started = time.time()
        self._emit_status()
        delay = LASER_SETTLE_TIME if self._run_parameter == 'laser_power' else 0.0
        QtCore.QTimer.singleShot(int(delay * 1000), self._launch_measurement)

    @QtCore.Slot()
    def _launch_measurement(self):
        with self._lock:
            if self._phase != self._PHASE_MEASURE:
                return
            if self._stop_requested:
                self._finish('stopped')
                return
            self._step_started = time.time()
            if self._run_measurement == 'odmr':
                self._odmr_logic().set_runtime(self._step_time)
                self._sigOdmrStart.emit()
            else:
                self._pulsed_master_logic().toggle_pulsed_measurement(True, '')
            self._poll_timer.start()
            self._emit_status()

    def _set_laser_power(self, power):
        """ Set the laser power (W) the way the laser runs now; returns the power the laser reports. """
        laser = self._laser_logic()
        if self._laser_digital:
            laser.set_digital_modulation(power)
            settings = laser.modulation_settings
            if not laser.is_digital_modulation(settings):
                raise RuntimeError('the laser left digital modulation')
            applied = float(settings['modulation_power'])
        else:
            laser.set_power(power)
            applied = float(netobtain(laser.power_setpoint))
        if abs(applied - power) > max(1e-3, 0.02 * power):
            raise RuntimeError(f'the laser reports {applied * 1e3:.2f} mW instead of {power * 1e3:.2f} mW')
        return applied

    def _value_text(self, value, parameter=None):
        unit = self._value_unit(parameter or self._run_parameter)
        if unit == 'W':
            return f'{value * 1e3:.4g} mW'
        if unit == 'Hz':
            return f'{value / 1e6:.6g} MHz'
        if unit == 'gain':
            return f'gain {value:.0f}'
        return f'{value:g} {unit}'

    @QtCore.Slot(bool)
    def _odmr_state_updated(self, running):
        with self._lock:
            if self._phase != self._PHASE_MEASURE or self._run_measurement != 'odmr':
                return
            self._measurement_state(running, 'ODMR scan')

    @QtCore.Slot(bool, bool)
    def _pulsed_state_updated(self, running, paused):
        with self._lock:
            if self._phase != self._PHASE_MEASURE or self._run_measurement != 'pulsed':
                return
            self._measurement_state(running, 'pulsed measurement')

    def _measurement_state(self, running, name):
        if running:
            self._measure_running = True
            if self._run_measurement == 'pulsed' and self._run_parameter != 'laser_power':
                try:
                    self._applied[self._step] = float(
                        netobtain(self._pulsed_master_logic().ext_microwave_settings)[self._run_parameter])
                except Exception:
                    pass
        elif self._measure_running:
            self._measure_running = False
            self._end_measurement()  # step done (time / sweeps reached, or stopped in its own GUI)
        elif not self._stop_requested:
            self.log.error(f'Parameter sweep: the {name} did not start (see the log above). Sweep aborted.')
            self._stop_requested = True
            self._end_measurement()

    @QtCore.Slot()
    def _poll_step(self):
        """ Step timeout / stop condition, every 0.5 s while a step or a refocus runs. """
        with self._lock:
            elapsed = time.time() - self._step_started
            if self._phase == self._PHASE_REFOCUS:
                if elapsed > self._refocus_timeout:
                    self.log.warning(f'Parameter sweep: refocus took more than {self._refocus_timeout:g} s; '
                                     f'stopping it and continuing.')
                    self._sigOptimize.emit(False)
                    if not self._refocus_started:
                        self._end_refocus()
                return
            if self._phase != self._PHASE_MEASURE:
                self._poll_timer.stop()
                return
            if self._run_measurement == 'odmr':
                odmr = self._odmr_logic()
                if not self._measure_running and elapsed > 30.0:
                    self.log.error('Parameter sweep: the ODMR scan did not start. Sweep aborted.')
                    self._stop_requested = True
                    self._end_measurement()
                elif self._measure_running and elapsed > self._step_time + 120.0:
                    self.log.error('Parameter sweep: the ODMR scan did not end on time; stopping it.')
                    self._sigOdmrStop.emit()
                self._emit_status()
                return
            pulsed = self._pulsed_master_logic()
            if not self._measure_running and elapsed > 30.0:
                self.log.error('Parameter sweep: the pulsed measurement did not start. Sweep aborted.')
                self._stop_requested = True
                self._end_measurement()
                return
            if self._measure_running and not self._stop_sent:
                # values of this step only: reset at the step start, updated by the pulsed analysis
                if self._sweeps == 0 and elapsed > max(30.0, 4 * self._timer_interval):
                    self.log.error('Parameter sweep: the pulsed measurement gets no sweeps (pulse generator not '
                                   'running, or no gate marker?). Sweep aborted.')
                    self._stop_requested = True
                    self._stop_sent = True
                    pulsed.toggle_pulsed_measurement(False, '')
                elif self._count_time > 0 and (self._count_time >= self._step_time or
                                               (self._step_sweeps > 0 and self._sweeps >= self._step_sweeps)):
                    self._stop_sent = True  # the "not running" status that follows ends the step
                    pulsed.toggle_pulsed_measurement(False, '')
            self._emit_status(sweeps=self._sweeps, count_time=self._count_time)

    @QtCore.Slot(float, int, float)
    def _pulsed_timer_updated(self, elapsed_time, elapsed_sweeps, interval):
        with self._lock:
            self._timer_interval = float(interval) if interval and interval > 0 else self._timer_interval
            if self._phase == self._PHASE_MEASURE and self._run_measurement == 'pulsed' and self._measure_running:
                self._count_time = float(elapsed_time)
                self._sweeps = int(elapsed_sweeps) if elapsed_time > 0 else 0  # sweeps are stale until then

    def _abort_running_parts(self):
        if self._phase == self._PHASE_MEASURE:
            if self._run_measurement == 'odmr':
                self._sigOdmrStop.emit()
            else:
                self._stop_sent = True
                self._pulsed_master_logic().toggle_pulsed_measurement(False, '')
        elif self._phase == self._PHASE_REFOCUS:
            self._sigOptimize.emit(False)

    def _end_measurement(self):
        self._poll_timer.stop()
        if not self._stop_requested:
            try:
                x, y, err = self._current_trace()
                self._store_step(x, y, err, final=True)
            except Exception as error:
                self.log.error(f'Parameter sweep aborted: data at {self._value_text(self._values[self._step])} '
                               f'not usable: {error}')
                self._stop_requested = True
        else:
            self._clear_row(self._step)
        self._phase = self._PHASE_MEASURE
        self._sigNextStep.emit()

    # ------------------------------------------------------------------------------------------- data
    def _current_trace(self):
        """ (x, y, error or None) of the running / last measurement. """
        if self._run_measurement == 'odmr':
            odmr = self._odmr_logic()
            freqs = [np.asarray(netobtain(f), dtype=float) for f in netobtain(odmr.frequency_data)]
            signal = netobtain(odmr.signal_data)
            channel = self._odmr_channel if self._odmr_channel is not None else next(iter(signal))
            if channel not in signal:
                raise ValueError(f'ODMR channel "{channel}" not found ({list(signal)})')
            y = np.concatenate([np.asarray(r, dtype=float) for r in signal[channel]])
            return np.concatenate(freqs), y, None
        pulsed = self._pulsed_master_logic()
        data = np.asarray(netobtain(pulsed.signal_data), dtype=float)
        error = np.asarray(netobtain(pulsed.measurement_error), dtype=float)
        return data[0], data[1], (error[1] if error.ndim > 1 and len(error) > 1 else None)

    @QtCore.Slot()
    def _live_data_updated(self):
        with self._lock:
            if self._phase != self._PHASE_MEASURE or not self._measure_running or self._step < 0:
                return
            try:
                x, y, err = self._current_trace()
                self._store_step(x, y, err, final=False)
            except Exception:
                pass  # partial data: the step end checks properly

    def _store_step(self, x, y, err, final):
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        if x.size == 0 or x.size != y.size:
            raise ValueError(f'trace with {x.size} x / {y.size} y points')
        if self._x is None or self._x.size != x.size:
            if self._x is not None and np.any(np.isfinite(self._map)) and final:
                raise ValueError(f'the measurement now has {x.size} points instead of {self._x.size}: the '
                                 f'frequency range or pulse sequence changed during the sweep')
            self._x = x.copy()
            self._map = np.full((len(self._values), x.size), np.nan)
            self._errors = np.full((len(self._values), x.size), np.nan)
        self._map[self._step] = y
        if err is not None and err.size == y.size:
            self._errors[self._step] = err
        if final:
            self._fit_step(self._step, x, y)
            self.log.info(f'Parameter sweep: {self._value_text(self._values[self._step])} done.')
        self.sigDataUpdated.emit()

    def _clear_row(self, step):
        if 0 <= step < self._map.shape[0]:
            self._map[step] = np.nan
            self._errors[step] = np.nan
        self.sigDataUpdated.emit()

    def _fit_step(self, step, x, y):
        mask = np.isfinite(y)
        x, y = x[mask], y[mask]
        if x.size < 6 or np.ptp(y) == 0:
            return
        try:
            if self._run_measurement == 'odmr':
                model = Lorentzian()
                params = model.estimators['Dip'](y, x)
                # qudi's estimator smooths over 1/20 of the range and bounds the depth to twice the smoothed
                # one: a line narrower than that comes out too shallow and too wide. Free depth and width.
                span = float(np.ptp(y))
                params['amplitude'].set(min=-3 * span, max=0)
                params['sigma'].set(min=0.25 * float(np.min(np.abs(np.diff(np.sort(x))))))
                result = model.fit(y, params, x=x)
                p = result.params
                values = {'center': (p['center'].value, p['center'].stderr),
                          'fwhm': (2 * p['sigma'].value, None if p['sigma'].stderr is None else 2 * p['sigma'].stderr),
                          'contrast': (-100 * p['amplitude'].value / p['offset'].value, None)}
            else:
                model = ExponentialDecaySine()
                result = model.fit(y, model.estimators['Decay'](y, x), x=x)
                p = result.params
                f, df = p['frequency'].value, p['frequency'].stderr
                amplitude = abs(p['amplitude'].value)
                bright = p['offset'].value + amplitude
                values = {'rabi_frequency': (f, df),
                          'pi_pulse': (0.5 / f if f > 0 else np.nan,
                                       None if (df is None or f <= 0) else 0.5 * df / f ** 2),
                          # (bright - dark) / bright, same definition as the "Contrast" plots
                          'contrast': (200 * amplitude / bright if bright > 0 else np.nan, None),
                          'decay': (p['decay'].value, p['decay'].stderr)}
        except Exception as err:
            self.log.warning(f'Parameter sweep: fit at {self._value_text(self._values[step])} failed: {err}')
            return
        for key, (value, error) in values.items():
            self._fits[key][step] = value
            self._fit_errors[key][step] = np.nan if error is None else error
        x_fine = np.linspace(x.min(), x.max(), max(200, 4 * x.size))
        self._fit_curves[step] = (x_fine, result.eval(x=x_fine))

    def _emit_status(self, sweeps=None, count_time=None):
        step = max(0, self._step)
        value = float(self._values[step]) if step < len(self._values) else float('nan')
        self.sigStatusUpdated.emit({'step': step + 1, 'steps': len(self._values), 'value': value,
                                    'value_unit': self._value_unit(self._run_parameter), 'phase': self._phase,
                                    'step_elapsed': time.time() - self._step_started,
                                    'sweeps': sweeps, 'count_time': count_time, 'step_time': self._step_time})

    # ------------------------------------------------------------------------------------------- finish
    def _finish(self, reason):
        self._poll_timer.stop()
        self._phase = self._PHASE_IDLE
        try:
            self._restore_parameter()
        except Exception:
            self.log.exception('Parameter sweep: the setting before the sweep was not restored:')
        done = self._measured_steps()
        if done > 0:
            try:
                self._last_save_path = self._save(reason)
            except Exception:
                self.log.exception('Parameter sweep: saving failed:')
        if self.module_state() == 'locked':
            self.module_state.unlock()
        self.log.info(f'Parameter sweep {reason}: {done} of {len(self._values)} values measured'
                      + (f', saved as {self._last_save_path}' if self._last_save_path else '') + '.')
        self.sigStateUpdated.emit(False)
        self.sigDataUpdated.emit()
        self._emit_status()

    def _measured_steps(self):
        return int(np.sum(np.any(np.isfinite(self._map), axis=1))) if self._map.size else 0

    def _restore_parameter(self):
        if not self._restore:
            return
        restore, self._restore = self._restore, None
        if 'laser_modulation_power' in restore:
            self._laser_logic().set_digital_modulation(restore['laser_modulation_power'])
        if 'laser_power_setpoint' in restore:
            self._laser_logic().set_power(restore['laser_power_setpoint'])
        if self._run_measurement == 'odmr':
            odmr = self._odmr_logic()
            if odmr.module_state() == 'idle':
                odmr.set_scan_power(restore['scan_power'])
                odmr.set_runtime(restore['run_time'])
        else:
            self._pulsed_master_logic().set_ext_microwave_settings(
                {'power': restore['power'], 'frequency': restore['frequency']})

    # ------------------------------------------------------------------------------------------- saving
    @QtCore.Slot(str)
    def save_data(self, tag=''):
        """ Save the present data (also during a sweep: the steps done so far). """
        with self._lock:
            if self._measured_steps() == 0:
                self.log.error('Parameter sweep: nothing measured yet, nothing saved.')
                return
            try:
                reason = 'saved during the sweep' if self._phase != self._PHASE_IDLE else 'saved by hand'
                self._last_save_path = self._save(reason, tag)
                self.log.info(f'Parameter sweep data saved: {self._last_save_path}')
            except Exception:
                self.log.exception('Parameter sweep: saving failed:')
            self.sigStateUpdated.emit(self._phase != self._PHASE_IDLE)

    def collect_parameters(self, measurement=None):
        """ Every setting worth saving: sweep, measurement module(s) (only `measurement` if given),
        microwave, laser (nested dict). """
        params = {'sweep': dict(self.settings, power_unit=self._power_unit)}
        odmr = self._odmr_logic() if measurement in (None, 'odmr') else None
        if odmr is not None:
            params['odmr'] = self._safe(lambda: {
                'scan_parameters': netobtain(odmr.scan_parameters),
                'frequency_ranges': netobtain(odmr.frequency_ranges),
                'data_rate': netobtain(odmr.data_rate), 'oversampling': netobtain(odmr.oversampling),
                'cw_parameters': netobtain(odmr.cw_parameters),
                'settle_time': netobtain(getattr(odmr, 'settle_time', None)),
                'power_unit': netobtain(getattr(odmr, 'power_unit', 'dBm'))})
        pulsed = self._pulsed_master_logic() if measurement in (None, 'pulsed') else None
        if pulsed is not None:
            params['pulsed'] = self._safe(lambda: {
                'loaded_asset': netobtain(pulsed.loaded_asset),
                'ext_microwave': netobtain(pulsed.ext_microwave_settings),
                'measurement': netobtain(pulsed.measurement_settings),
                'fast_counter': netobtain(pulsed.fast_counter_settings),
                'analysis': netobtain(pulsed.analysis_settings),
                'extraction': netobtain(pulsed.extraction_settings),
                'generation': netobtain(pulsed.generation_parameters),
                'analysis_interval_s': netobtain(pulsed.timer_interval)})
        laser = self._laser_logic()
        if laser is not None:
            def laser_params():
                result = {'power_setpoint_W': netobtain(laser.power_setpoint), 'power_W': netobtain(laser.power),
                          'control_mode': str(netobtain(laser.control_mode)),
                          'laser_state': str(netobtain(laser.laser_state))}
                if getattr(laser, 'has_modulation', False):
                    result['modulation'] = laser.modulation_settings
                return result
            params['laser'] = self._safe(laser_params)
        return params

    def _safe(self, getter):
        try:
            return getter()
        except Exception as err:
            return {'not read': str(err)}

    @staticmethod
    def _flatten(prefix, value, out):
        """ Nested dict -> 'a.b.c: value' lines (arrays as lists, long ones shortened). """
        if isinstance(value, dict):
            for key, item in value.items():
                BocquelLabParameterSweepLogic._flatten(f'{prefix}.{key}' if prefix else str(key), item, out)
            return
        if isinstance(value, np.ndarray):
            value = value.tolist()
        if isinstance(value, (list, tuple)) and len(value) > 12 and all(isinstance(v, (int, float)) for v in value):
            arr = np.asarray(value, dtype=float)
            text = f'{len(arr)} values {arr[0]:.6g} .. {arr[-1]:.6g}'
            if len(arr) > 1 and np.allclose(np.diff(arr), arr[1] - arr[0], rtol=1e-6, atol=0):
                text += f' (step {arr[1] - arr[0]:.6g})'
            out.append(f'{prefix}: {text}')
            return
        out.append(f'{prefix}: {value}')

    def _header(self, reason, title, extra=()):
        lines = [title, f'saved: {datetime.datetime.now().isoformat(timespec="seconds")} ({reason})',
                 f'started: {self._started_at.isoformat(timespec="seconds") if self._started_at else ""}',
                 f'swept: {PARAMETER_LABELS[self._run_parameter]} ({self._value_unit(self._run_parameter)}), '
                 f'values {", ".join(self._value_text(v) for v in self._values)}',
                 f'values measured: {self._measured_steps()} of {len(self._values)}']
        lines += list(extra)
        out = list()
        self._flatten('before the sweep', self._restore_info or {}, out)
        start = list()
        self._flatten('', self._parameters_at_start, start)
        now = list()
        self._flatten('', self.collect_parameters(self._run_measurement), now)
        # the swept parameter itself changes by design: only other changes are listed
        changed = [line for line in now if line not in start and not line.startswith('laser.power_W')]
        return '\n'.join(lines + ['--- parameters at the start of the sweep ---'] + out + start +
                         ['--- changed during the sweep (value at saving) ---'] + (changed or ['nothing']))

    def _save(self, reason, tag=''):
        timestamp = datetime.datetime.now()
        folder = self.module_default_data_dir
        os.makedirs(folder, exist_ok=True)
        tag = f'{tag.strip()}_' if tag and tag.strip() else ''
        stem = os.path.join(folder, f'{timestamp:%Y%m%d-%H%M-%S}_{tag}{self._run_measurement}_vs_'
                                    f'{self._run_parameter}')
        value_unit = self._value_unit(self._run_parameter)
        x_label = 'frequency' if self._x_unit == 'Hz' else ('tau' if self._x_unit == 's' else 'x')
        x = self._x if self._x is not None else np.zeros(0)
        # 2D matrix: corner NaN, first row the x axis, first column the swept values; NaN = not measured
        matrix = np.full((len(self._values) + 1, x.size + 1), np.nan)
        matrix[0, 1:] = x
        matrix[1:, 0] = self._values
        if x.size:
            matrix[1:, 1:] = self._map
        layout = (f'2D matrix: row 0 = {x_label} ({self._x_unit}) from column 1; column 0 = '
                  f'{PARAMETER_LABELS[self._run_parameter]} ({value_unit}) from row 1; element [0, 0] = NaN; '
                  f'NaN = not measured. Load with numpy.loadtxt(file).')
        np.savetxt(f'{stem}_matrix.dat', matrix, fmt='%.10e', delimiter='\t',
                   header=self._header(reason, 'Parameter sweep: signal matrix', [layout]))
        if x.size and np.any(np.isfinite(self._errors)):
            errors = matrix.copy()
            errors[1:, 1:] = self._errors
            np.savetxt(f'{stem}_errors_matrix.dat', errors, fmt='%.10e', delimiter='\t',
                       header=self._header(reason, 'Parameter sweep: error matrix (same layout)', [layout]))
        # one row per value: set value, applied value, fit results
        quantities = ODMR_FIT_QUANTITIES if self._run_measurement == 'odmr' else PULSED_FIT_QUANTITIES
        columns = [self._values, self._applied]
        names = [f'{self._run_parameter} set ({value_unit})', f'{self._run_parameter} applied ({value_unit})']
        for key, (label, unit) in quantities.items():
            unit = 'percent' if unit == '%' else unit
            columns += [self._fits[key], self._fit_errors[key]]
            names += [f'{label} ({unit})', f'{label} error ({unit})']
        np.savetxt(f'{stem}_fits.dat', np.column_stack(columns), fmt='%.10e', delimiter='\t',
                   header=self._header(reason, 'Parameter sweep: fit results per value',
                                       ['columns: ' + '\t'.join(names)]) + '\n' + '\t'.join(names))
        try:
            import matplotlib.pyplot as plt
            fig = self._draw_figure()
            fig.savefig(f'{stem}.png', dpi=150)
            plt.close(fig)
        except Exception:
            self.log.exception('Parameter sweep: figure not saved:')
        return f'{stem}_matrix.dat'

    def _draw_figure(self):
        import matplotlib.pyplot as plt
        measurement, parameter = self._run_measurement, self._run_parameter
        value_unit = self._value_unit(parameter)
        quantities = ODMR_FIT_QUANTITIES if measurement == 'odmr' else PULSED_FIT_QUANTITIES
        main_key = 'center' if measurement == 'odmr' else 'rabi_frequency'
        fig, (ax_map, ax_fit) = plt.subplots(1, 2, figsize=(12, 5))
        v_scale, v_unit = {'Hz': (1e-6, 'MHz'), 'W': (1e3, 'mW')}.get(value_unit, (1.0, value_unit))
        v_label = f'{PARAMETER_LABELS[parameter]} ({v_unit})'
        if self._x is not None and self._map.size:
            x_scale = 1e-6 if self._x_unit == 'Hz' else (1e9 if self._x_unit == 's' else 1.0)
            x_label = 'Frequency (MHz)' if self._x_unit == 'Hz' else ('Tau (ns)' if self._x_unit == 's' else 'x')
            x = self._x * x_scale
            v = self._values * v_scale
            dx = (x[-1] - x[0]) / max(1, x.size - 1) if x.size > 1 else 1.0
            dv = (v[-1] - v[0]) / max(1, v.size - 1) if v.size > 1 else 1.0
            image = ax_map.imshow(self._map, aspect='auto', origin='lower', interpolation='nearest',
                                  extent=(x[0] - dx / 2, x[-1] + dx / 2, v[0] - dv / 2, v[-1] + dv / 2))
            fig.colorbar(image, ax=ax_map, label='signal')
            ax_map.set_xlabel(x_label)
            ax_map.set_ylabel(v_label)
            label, unit = quantities[main_key]
            scale = 1e-6 if unit == 'Hz' else 1.0
            ax_fit.errorbar(v, self._fits[main_key] * scale, yerr=self._fit_errors[main_key] * scale, marker='o',
                            linestyle='-')
            ax_fit.set_xlabel(v_label)
            ax_fit.set_ylabel(f'{label} ({"MHz" if unit == "Hz" else unit})')
            ax2 = ax_fit.twinx()
            ax2.plot(v, self._fits['contrast'], marker='s', linestyle=':', color='tab:orange')
            ax2.set_ylabel('Contrast (%)', color='tab:orange')
        fig.suptitle(f'{measurement} vs {PARAMETER_LABELS[parameter].lower()}')
        fig.tight_layout()
        return fig