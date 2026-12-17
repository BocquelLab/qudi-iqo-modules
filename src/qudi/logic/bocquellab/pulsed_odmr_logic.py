# -*- coding: utf-8 -*-
"""
Pulsed ODMR with a pi pulse: narrower lines than CW ODMR (no power broadening by the microwave during the readout).
Steps the external microwave frequency of the pulsed measurement and measures one short pulse sequence per point.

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

__all__ = ['BocquelLabPulsedOdmrLogic']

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
from qudi.util.fit_models.lorentzian import Lorentzian, DoubleLorentzian, TripleLorentzian

ENSEMBLE_NAME = 'pulsed_odmr'
GENERATE_METHOD = 'pulsed_odmr_point'  # logic/pulsed/predefined_generate_methods/bocquellab_predefined_methods.py
FIT_MODELS = {'lorentzian': 'Lorentzian (1 line)', 'double': 'Double Lorentzian', 'triple': 'Triple Lorentzian',
              'none': 'No fit'}
LOAD_TIMEOUT = 120.0  # s for generating, sampling and loading the sequence


class BocquelLabPulsedOdmrLogic(LogicBase):
    """ Pulsed ODMR through the pulsed measurement chain (RFSoC pulser + NI gated counter):

    - At the start the sequence "pulsed_odmr" is generated, sampled and loaded (predefined method pulsed_odmr_point):
      laser readout (bright reference) - wait - microwave pi pulse - laser readout - wait, repeated. Laser length,
      wait time, channels: the generation parameters of the pulsed GUI. The measurement settings are taken from the
      sequence ("invoke settings" on during the run).
    - For every frequency: the external microwave frequency (and the power) are set, the pulsed measurement runs
      for "time per point" and stops; its two values (reference, after pi) give the point: ratio = after pi /
      reference; contrast = (ratio - 1) x 100 %. The extraction and analysis settings of the pulsed GUI are used
      (e.g. mean_norm: each readout already divided by its own late window).
    - Sweeps are repeated (up to "sweeps", 0 = until Stop) and averaged; optional refocus (optimizer) before every
      n-th sweep, with the laser in constant power for it and back to digital modulation.
    - Fit of the averaged contrast: 1, 2 or 3 Lorentzian dips (resonance, FWHM, depth).
    - At the end: the external microwave settings, the measurement settings ("invoke settings", fast counter) and
      the previously loaded sequence (sampled and loaded again) are restored; saved automatically with auto-save.

    Each point costs the dwell time plus about 0.3-0.5 s for starting and stopping the pulsed measurement.

    Example config for copy-paste:

    pulsed_odmr_logic:
        module.Class: 'bocquellab.pulsed_odmr_logic.BocquelLabPulsedOdmrLogic'
        options:
            power_unit: 'gain'  # unit of the external microwave power of the pulsed logic ('dBm' or 'gain')
        connect:
            pulsed_master_logic: 'pulsed_master_logic_rfsoc'
            optimize_logic: 'scanning_optimize_logic'  # optional, for the refocus
            laser_logic: 'laser_logic'  # optional: checks digital modulation, switches it around the refocus
    """

    _pulsed_master_logic = Connector(name='pulsed_master_logic', interface='PulsedMasterLogic')
    _optimize_logic = Connector(name='optimize_logic', interface='ScanningOptimizeLogic', optional=True)
    _laser_logic = Connector(name='laser_logic', interface='LaserLogic', optional=True)

    _power_unit = ConfigOption(name='power_unit', default='dBm', missing='nothing')
    _refocus_timeout = ConfigOption(name='refocus_timeout', default=300.0, missing='nothing')

    _start = StatusVar(name='start', default=2.860e9)
    _stop = StatusVar(name='stop', default=2.880e9)
    _points = StatusVar(name='points', default=41)
    _pi_pulse = StatusVar(name='pi_pulse', default=500e-9)
    _power = StatusVar(name='power', default=None)  # None: the power of the pulsed logic at the first start
    _dwell = StatusVar(name='dwell', default=2.0)  # s of measurement per point
    _sweeps = StatusVar(name='sweeps', default=0)  # 0 = until stopped
    _refocus_every = StatusVar(name='refocus_every', default=0)  # refocus before every n-th sweep, 0 = never
    _fit_model = StatusVar(name='fit_model', default='lorentzian')
    _auto_save = StatusVar(name='auto_save', default=True)

    sigSettingsUpdated = QtCore.Signal(dict)
    sigStateUpdated = QtCore.Signal(bool)  # running
    sigStatusUpdated = QtCore.Signal(dict)
    sigDataUpdated = QtCore.Signal()
    sigFitUpdated = QtCore.Signal()
    sigPiPulseFound = QtCore.Signal(float, str)  # pi pulse length (s), where it came from

    _sigOptimize = QtCore.Signal(bool)
    _sigNext = QtCore.Signal()
    _sigStart = QtCore.Signal()  # start / stop run in this module's thread (callable from any thread)
    _sigStop = QtCore.Signal()

    _IDLE, _LOAD, _MEASURE, _REFOCUS = 'idle', 'loading sequence', 'measuring', 'refocus'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = RecursiveMutex()
        self._phase = self._IDLE
        self._poll_timer = None
        self._dwell_timer = None
        self._connections = list()
        self._frequencies = np.zeros(0)
        self._ref = np.zeros((0, 0))  # sweeps x points
        self._sig = np.zeros((0, 0))
        self._ratio_err = np.zeros((0, 0))
        self._applied = np.zeros((0, 0))
        self._sweep = 0
        self._point = -1
        self._stop_requested = False
        self._abort_reason = ''
        self._phase_started = 0.0
        self._measure_running = False
        self._start_sent = False  # a start of the pulsed measurement is sent and its point has not ended yet
        self._stop_sent = False
        self._restore = None
        self._run_settings = dict()
        self._parameters_at_start = dict()
        self._started_at = None
        self._refocus_started = False
        self._laser_was_modulated = False
        self._fit = None  # dict: model, values {name: (value, error)}, curve (x, y)
        self._last_save_path = None
        self._save_tag = ''  # name tag of the automatic saves (set_save_tag, from the GUI's save field)

    # ------------------------------------------------------------------------------------------- lifecycle
    def on_activate(self):
        if self._power_unit not in ('dBm', 'gain'):
            raise ValueError(f"power_unit must be 'dBm' or 'gain', got {self._power_unit!r}.")
        if self._fit_model not in FIT_MODELS:
            self._fit_model = 'lorentzian'
        if not 2e-9 <= float(self._pi_pulse) <= 100e-6:
            self._pi_pulse = 500e-9
        queued = QtCore.Qt.ConnectionType.QueuedConnection
        self._poll_timer = QtCore.QTimer()
        self._poll_timer.setInterval(500)
        self._poll_timer.timeout.connect(self._poll, queued)
        self._dwell_timer = QtCore.QTimer()
        self._dwell_timer.setSingleShot(True)
        self._dwell_timer.timeout.connect(self._dwell_elapsed, queued)
        self._sigNext.connect(self._next_point, queued)
        self._sigStart.connect(self._start_measurement, queued)
        self._sigStop.connect(self._stop_measurement, queued)
        pulsed = self._pulsed_master_logic()
        self._connect(pulsed.sigMeasurementStatusUpdated, self._pulsed_state_updated)
        self._connect(pulsed.sigLoadedAssetUpdated, self._loaded_asset_updated)
        self._connect(pulsed.sigPredefinedSequenceGenerated, self._sequence_generated)
        optimizer = self._optimize_logic()
        if optimizer is not None:
            self._sigOptimize.connect(optimizer.toggle_optimize, queued)
            self._connect(optimizer.sigOptimizeStateChanged, self._optimize_state_updated)
        if self._power is None:
            try:
                self._power = float(netobtain(pulsed.ext_microwave_settings)['power'])
            except Exception:
                self._power = 0.0

    def on_deactivate(self):
        if self._phase != self._IDLE:
            self._stop_requested = True
            self._abort_running_parts()
            self._finish('module deactivated')
        self._poll_timer.stop()
        self._dwell_timer.stop()
        self._poll_timer.timeout.disconnect()
        self._dwell_timer.timeout.disconnect()
        self._sigNext.disconnect()
        self._sigStart.disconnect()
        self._sigStop.disconnect()
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._connections = list()
        try:
            self._sigOptimize.disconnect()
        except (RuntimeError, TypeError):
            pass

    def _connect(self, signal, slot):
        signal.connect(slot, QtCore.Qt.ConnectionType.QueuedConnection)
        self._connections.append((signal, slot))

    # ------------------------------------------------------------------------------------------- settings
    @property
    def power_unit(self):
        return self._power_unit

    @property
    def refocus_available(self):
        return self._optimize_logic() is not None

    @property
    def fit_models(self):
        return dict(FIT_MODELS)

    @property
    def power_limits(self):
        """ (min, max) external microwave power in power_unit, or None if unknown. """
        try:
            c = self._pulsed_master_logic().ext_microwave_constraints
            return float(c.min_power), float(c.max_power)
        except Exception:
            return None

    @property
    def settings(self):
        with self._lock:
            return {'start': float(self._start), 'stop': float(self._stop), 'points': int(self._points),
                    'pi_pulse': float(self._pi_pulse), 'power': float(self._power or 0.0),
                    'dwell': float(self._dwell), 'sweeps': int(self._sweeps),
                    'refocus_every': int(self._refocus_every), 'fit_model': self._fit_model,
                    'auto_save': bool(self._auto_save)}

    @QtCore.Slot(dict)
    def set_settings(self, settings):
        """ Change any key of ``settings``. During a run only fit_model, auto_save, sweeps, refocus_every. """
        with self._lock:
            running_ok = {'fit_model', 'auto_save', 'sweeps', 'refocus_every'}
            if self._phase != self._IDLE and not set(settings) <= running_ok:
                self.log.error('Pulsed ODMR: frequencies, pi pulse, power and time per point cannot change during '
                               'a run (fit, auto-save, sweeps and refocus can).')
                settings = {k: v for k, v in settings.items() if k in running_ok}
            try:
                if 'pi_pulse' in settings and not 2e-9 <= float(settings['pi_pulse']) <= 100e-6:
                    raise ValueError(f'pi pulse {float(settings["pi_pulse"]):.3g} s outside 2 ns .. 100 us')
                for key in ('start', 'stop', 'pi_pulse', 'power', 'dwell'):
                    if key in settings:
                        setattr(self, f'_{key}', float(settings[key]))
                for key in ('points', 'sweeps', 'refocus_every'):
                    if key in settings:
                        setattr(self, f'_{key}', max(0, int(settings[key])))
                if 'fit_model' in settings:
                    if settings['fit_model'] not in FIT_MODELS:
                        raise ValueError(f'unknown fit model {settings["fit_model"]!r}')
                    self._fit_model = str(settings['fit_model'])
                if 'auto_save' in settings:
                    self._auto_save = bool(settings['auto_save'])
                self._points = max(2, self._points)
                self._dwell = max(0.2, self._dwell)
                if self._power_unit == 'gain':
                    self._power = float(round(self._power))
            except (ValueError, TypeError) as err:
                self.log.error(f'Pulsed ODMR settings not applied: {err}')
            self.sigSettingsUpdated.emit(self.settings)

    def frequencies(self, settings=None):
        s = self.settings if settings is None else settings
        return np.linspace(s['start'], s['stop'], int(s['points']))

    @QtCore.Slot()
    def pi_pulse_from_rabi_fit(self):
        """ pi pulse = 1 / (2 f_Rabi) from the last fit of the pulsed GUI (a sine fit with a 'frequency'). Sets it
        and emits sigPiPulseFound; logs an error if there is no such fit. """
        try:
            fc = self._pulsed_master_logic().fit_containers[0]
            name, result = fc.last_fit
            frequency = None if result is None else result.params.get('frequency')
            if frequency is None or not frequency.value > 0:
                raise ValueError(f'the last fit of the pulsed GUI ({name}) has no Rabi frequency: fit the Rabi with a '
                                 f'sine fit first')
            pi_pulse = 0.5 / float(frequency.value)
            if not 2e-9 <= pi_pulse <= 100e-6:
                raise ValueError(f'the fit "{name}" gives a Rabi frequency of {frequency.value:.4g} Hz, i.e. a pi '
                                 f'pulse of {pi_pulse:.3g} s: not a usable Rabi fit')
        except Exception as err:
            self.log.error(f'Pulsed ODMR: no pi pulse from the Rabi fit: {err}')
            return
        if self._phase != self._IDLE:
            self.log.error('Pulsed ODMR: the pi pulse cannot change during a run.')
            return
        self._pi_pulse = pi_pulse
        source = f'fit "{name}" of the pulsed GUI: Rabi frequency {frequency.value / 1e6:.4g} MHz'
        self.log.info(f'Pulsed ODMR: pi pulse {pi_pulse * 1e9:.1f} ns from the {source}.')
        self.sigPiPulseFound.emit(pi_pulse, source)
        self.sigSettingsUpdated.emit(self.settings)

    # ------------------------------------------------------------------------------------------- results
    @property
    def running(self):
        return self._phase != self._IDLE

    @property
    def last_save_path(self):
        return self._last_save_path

    def _ratio(self):
        with np.errstate(divide='ignore', invalid='ignore'):
            ratio = self._sig / self._ref
        ratio[~np.isfinite(ratio)] = np.nan
        return ratio

    def _averaged(self):
        """ frequencies, mean contrast (%), its error (%), number of sweeps per point """
        ratio = self._ratio()
        n = np.sum(np.isfinite(ratio), axis=0) if ratio.size else np.zeros(len(self._frequencies), dtype=int)
        with np.errstate(invalid='ignore', divide='ignore'), _no_nan_warnings():
            mean = np.nanmean(ratio, axis=0) if ratio.size else np.full(len(self._frequencies), np.nan)
            spread = np.nanstd(ratio, axis=0, ddof=1) / np.sqrt(n) if ratio.size else np.full_like(mean, np.nan)
            measured = np.sqrt(np.nansum(self._ratio_err ** 2, axis=0)) / n if ratio.size else np.full_like(mean,
                                                                                                         np.nan)
        error = np.where(n > 1, spread, measured)
        return self._frequencies.copy(), 100 * (mean - 1), 100 * error, n

    @property
    def data(self):
        """ dict: frequency, contrast (mean, %), error (%), n (sweeps per point), sweeps (contrast per sweep, %,
        sweeps x points), current (sweep, point), reference / signal per sweep. """
        with self._lock:
            f, contrast, error, n = self._averaged()
            return {'frequency': f, 'contrast': contrast, 'error': error, 'n': n,
                    'sweeps': 100 * (self._ratio() - 1), 'reference': self._ref.copy(), 'signal': self._sig.copy(),
                    'sweep': self._sweep, 'point': self._point}

    @property
    def fit(self):
        with self._lock:
            return None if self._fit is None else dict(self._fit)

    # ------------------------------------------------------------------------------------------- run control
    @QtCore.Slot()
    def start_measurement(self):
        """ Any thread. """
        self._sigStart.emit()

    @QtCore.Slot()
    def stop_measurement(self):
        """ Any thread. """
        self._sigStop.emit()

    @QtCore.Slot()
    def _start_measurement(self):
        with self._lock:
            if self._phase != self._IDLE:
                self.log.warning('Pulsed ODMR already running.')
                return
            try:
                self._prepare()
            except Exception as err:
                self.log.error(f'Pulsed ODMR not started: {err}')
                self._restore_settings()
                self.sigStateUpdated.emit(False)
                return
            self.module_state.lock()
            self._phase = self._LOAD
            self._phase_started = time.time()
            self._started_at = datetime.datetime.now()
            self.sigStateUpdated.emit(True)
            self.sigDataUpdated.emit()
            self._emit_status()
            s = self._run_settings
            self.log.info(f'Pulsed ODMR started: {s["points"]} points {s["start"] / 1e6:.6g} .. {s["stop"] / 1e6:.6g} '
                          f'MHz, pi pulse {s["pi_pulse"] * 1e9:.1f} ns, {self._power_text(s["power"])}, '
                          f'{s["dwell"]:g} s per point. Generating and loading "{ENSEMBLE_NAME}".')
            self._pulsed_master_logic().generate_predefined_sequence(
                GENERATE_METHOD, {'name': ENSEMBLE_NAME, 'pi_pulse': s['pi_pulse']}, True)
            self._poll_timer.start()

    @QtCore.Slot()
    def _stop_measurement(self):
        with self._lock:
            if self._phase == self._IDLE:
                self.sigStateUpdated.emit(False)
                return
            self._stop_requested = True
            self.log.info('Pulsed ODMR: stop requested (the point in progress is discarded).')
            if self._phase == self._LOAD or (self._phase == self._REFOCUS and not self._refocus_started) or \
                    (self._phase == self._MEASURE and not self._start_sent):
                self._finish('stopped')  # nothing of the pulsed chain runs (a queued next step sees the idle phase)
                return
            # a start sent but not reported yet is stopped as soon as it reports running (_pulsed_state_updated)
            self._abort_running_parts()

    def _prepare(self):
        s = self._run_settings = self.settings
        pulsed = self._pulsed_master_logic()
        status = pulsed.status_dict
        if status.get('measurement_running'):
            raise ValueError('a pulsed measurement is running: stop it first')
        if any(status.get(k) for k in ('sampload_busy', 'sampling_ensemble_busy', 'loading_busy',
                                       'predefined_generation_busy')):
            raise ValueError('the pulsed logic is busy (sampling or loading)')
        if GENERATE_METHOD not in netobtain(pulsed.generate_methods):
            raise ValueError(f'the sequence generator has no method "{GENERATE_METHOD}" (restart qudi once after '
                             f'installing bocquellab_predefined_methods.py)')
        constraints = pulsed.ext_microwave_constraints
        if constraints is None:
            raise ValueError('the pulsed logic has no external microwave connected')
        frequencies = self.frequencies(s)
        bad = [f for f in frequencies if not constraints.frequency_in_range(float(f))[0]]
        if bad:
            raise ValueError(f'{len(bad)} frequencies outside {constraints.min_frequency / 1e6:g} .. '
                             f'{constraints.max_frequency / 1e6:g} MHz')
        if not constraints.power_in_range(s['power'])[0]:
            raise ValueError(f'{self._power_text(s["power"])} outside {constraints.min_power:g} .. '
                             f'{constraints.max_power:g} {self._power_unit}')
        if not s['pi_pulse'] > 0:
            raise ValueError('pi pulse must be > 0')
        laser = self._laser_logic()
        if laser is not None and getattr(laser, 'has_modulation', False):
            if not laser.is_digital_modulation(laser.modulation_settings):
                raise ValueError('the laser is in constant power: switch it to "Digital modulation" in the laser GUI')
        if s['refocus_every'] > 0 and self._optimize_logic() is None:
            raise ValueError('refocus requested but no optimize_logic is connected')
        mw = dict(netobtain(pulsed.ext_microwave_settings))
        measurement = dict(netobtain(pulsed.measurement_settings))
        loaded = tuple(netobtain(pulsed.loaded_asset) or ('', ''))
        self._restore = {'ext_microwave': {k: mw[k] for k in ('frequency', 'power', 'use_ext_microwave') if k in mw},
                         'invoke_settings': bool(measurement.get('invoke_settings')),
                         'measurement': {k: v for k, v in measurement.items() if k != 'invoke_settings'},
                         'fast_counter': {k: v for k, v in dict(netobtain(pulsed.fast_counter_settings)).items()
                                          if k in ('bin_width', 'record_length', 'number_of_gates')},
                         'loaded_asset': loaded}
        self._parameters_at_start = self.collect_parameters()
        pulsed.set_measurement_settings({'invoke_settings': True})  # the sequence brings its 2 lasers, record length
        self._frequencies = frequencies
        self._ref = np.full((0, len(frequencies)), np.nan)
        self._sig = self._ref.copy()
        self._ratio_err = self._ref.copy()
        self._applied = self._ref.copy()
        self._sweep, self._point = 0, -1
        self._stop_requested = False
        self._abort_reason = ''
        self._fit = None
        self._last_save_path = None
        self.sigFitUpdated.emit()

    # ------------------------------------------------------------------------------------------- loading
    @QtCore.Slot(object, bool)
    def _sequence_generated(self, asset_name, is_sequence):
        with self._lock:
            if self._phase == self._LOAD and asset_name is None:
                self.log.error(f'Pulsed ODMR: generating "{ENSEMBLE_NAME}" failed (see the log above).')
                self._stop_requested = True
                self._finish('error')

    @QtCore.Slot(str, str)
    def _loaded_asset_updated(self, asset_name, asset_type):
        with self._lock:
            if self._phase != self._LOAD or asset_name != ENSEMBLE_NAME:
                return
            if self._stop_requested:
                self._finish('stopped')
                return
            self.log.info(f'Pulsed ODMR: "{ENSEMBLE_NAME}" loaded, measuring.')
            self._new_sweep_row()
            self._phase = self._MEASURE
            self._sigNext.emit()

    def _new_sweep_row(self):
        nan_row = np.full((1, len(self._frequencies)), np.nan)
        self._ref = np.vstack([self._ref, nan_row])
        self._sig = np.vstack([self._sig, nan_row])
        self._ratio_err = np.vstack([self._ratio_err, nan_row])
        self._applied = np.vstack([self._applied, nan_row])
        self._point = -1

    # ------------------------------------------------------------------------------------------- points
    @QtCore.Slot()
    def _next_point(self):
        with self._lock:
            if self._phase == self._IDLE:
                return
            if self._stop_requested:
                self._finish(self._abort_reason or 'stopped')
                return
            self._point += 1
            if self._point >= len(self._frequencies):
                self._sweep += 1
                self._do_fit()
                self.log.info(f'Pulsed ODMR: sweep {self._sweep} done.')
                limit = int(self._sweeps)
                if limit > 0 and self._sweep >= limit:
                    self._finish('finished')
                    return
                self._new_sweep_row()
                self._point = 0
                every = int(self._refocus_every)
                if every > 0 and self._sweep % every == 0:
                    self._start_refocus()
                    return
            self._start_point()

    def _start_point(self):
        self._phase = self._MEASURE
        self._measure_running = False
        self._stop_sent = False
        self._start_sent = True
        frequency = float(self._frequencies[self._point])
        pulsed = self._pulsed_master_logic()
        pulsed.set_ext_microwave_settings({'frequency': frequency, 'power': self._run_settings['power'],
                                           'use_ext_microwave': True})
        pulsed.toggle_pulsed_measurement(True, '')  # queued after the settings: runs with this frequency
        self._phase_started = time.time()
        self._poll_timer.start()
        self._emit_status()

    @QtCore.Slot(bool, bool)
    def _pulsed_state_updated(self, running, paused):
        with self._lock:
            if self._phase != self._MEASURE:
                return
            if running:
                if self._stop_requested and not self._stop_sent:
                    self._measure_running = True
                    self._stop_sent = True
                    self._pulsed_master_logic().toggle_pulsed_measurement(False, '')
                elif not self._measure_running:
                    self._measure_running = True
                    self._phase_started = time.time()
                    try:
                        self._applied[self._sweep, self._point] = float(
                            netobtain(self._pulsed_master_logic().ext_microwave_settings)['frequency'])
                    except Exception:
                        pass
                    self._dwell_timer.start(int(1000 * self._run_settings['dwell']))
            elif self._measure_running:
                self._measure_running = False
                self._dwell_timer.stop()
                self._end_point()
            elif not self._stop_requested:
                self.log.error('Pulsed ODMR: the pulsed measurement did not start (see the log above). Stopped.')
                self._stop_requested = True
                self._abort_reason = 'error'
                self._end_point()

    @QtCore.Slot()
    def _dwell_elapsed(self):
        with self._lock:
            if self._phase == self._MEASURE and self._measure_running and not self._stop_sent:
                self._stop_sent = True  # the "not running" status that follows ends the point
                self._pulsed_master_logic().toggle_pulsed_measurement(False, '')

    def _end_point(self):
        self._poll_timer.stop()
        self._start_sent = False
        if not self._stop_requested:
            try:
                self._store_point()
            except Exception as err:
                self.log.error(f'Pulsed ODMR: data at {self._frequencies[self._point] / 1e6:.6g} MHz not usable: '
                               f'{err}. Stopped.')
                self._stop_requested = True
                self._abort_reason = 'error'
        self._sigNext.emit()

    def _store_point(self):
        pulsed = self._pulsed_master_logic()
        data = np.asarray(netobtain(pulsed.signal_data), dtype=float)
        if data.ndim != 2 or data.shape[1] != 2:
            raise ValueError(f'expected 2 values (reference, after pi), got signal data of shape {data.shape}; is '
                             f'"{ENSEMBLE_NAME}" loaded and are the measurement settings invoked?')
        ref, sig = float(data[1, 0]), float(data[1, 1])
        if not (np.isfinite(ref) and ref > 0 and np.isfinite(sig)):
            raise ValueError(f'reference {ref:g}, signal {sig:g} (no counts?)')
        error = np.asarray(netobtain(pulsed.measurement_error), dtype=float)
        ratio_err = np.nan
        if error.ndim == 2 and error.shape == data.shape:
            e_ref, e_sig = float(error[1, 0]), float(error[1, 1])
            ratio_err = abs(sig / ref) * np.sqrt((e_ref / ref) ** 2 + (e_sig / sig) ** 2) if sig != 0 else np.nan
        self._ref[self._sweep, self._point] = ref
        self._sig[self._sweep, self._point] = sig
        self._ratio_err[self._sweep, self._point] = ratio_err
        self.sigDataUpdated.emit()

    @QtCore.Slot()
    def _poll(self):
        with self._lock:
            elapsed = time.time() - self._phase_started
            if self._phase == self._LOAD:
                if elapsed > LOAD_TIMEOUT:
                    self.log.error(f'Pulsed ODMR: "{ENSEMBLE_NAME}" not loaded after {LOAD_TIMEOUT:g} s. Stopped.')
                    self._stop_requested = True
                    self._finish('error')
                return
            if self._phase == self._REFOCUS:
                if elapsed > self._refocus_timeout:
                    self.log.warning(f'Pulsed ODMR: refocus took more than {self._refocus_timeout:g} s; stopping it '
                                     f'and continuing.')
                    self._sigOptimize.emit(False)
                    if not self._refocus_started:
                        self._end_refocus()
                return
            if self._phase != self._MEASURE:
                self._poll_timer.stop()
                return
            if not self._measure_running and not self._stop_sent and elapsed > 30.0:
                self.log.error('Pulsed ODMR: the pulsed measurement did not start. Stopped.')
                self._stop_requested = True
                self._abort_reason = 'error'
                self._end_point()
                return
            if self._measure_running and elapsed > self._run_settings['dwell'] + 60.0:
                self.log.error('Pulsed ODMR: the pulsed measurement did not stop. Stopping it again.')
                self._phase_started = time.time()
                self._pulsed_master_logic().toggle_pulsed_measurement(False, '')
            self._emit_status()

    def _abort_running_parts(self):
        if self._phase == self._MEASURE and self._measure_running and not self._stop_sent:
            self._dwell_timer.stop()
            self._stop_sent = True
            self._pulsed_master_logic().toggle_pulsed_measurement(False, '')
        elif self._phase == self._REFOCUS:
            self._sigOptimize.emit(False)

    # ------------------------------------------------------------------------------------------- refocus
    def _start_refocus(self):
        self._phase = self._REFOCUS
        self._refocus_started = False
        self._phase_started = time.time()
        self._emit_status()
        laser = self._laser_logic()
        self._laser_was_modulated = False
        if laser is not None and getattr(laser, 'has_modulation', False):
            if laser.is_digital_modulation(laser.modulation_settings):
                self._laser_was_modulated = True
                laser.set_constant_power_mode()
        QtCore.QTimer.singleShot(1500 if self._laser_was_modulated else 0, self._trigger_refocus)
        self._poll_timer.start()

    @QtCore.Slot()
    def _trigger_refocus(self):
        with self._lock:
            if self._phase != self._REFOCUS:
                return
            if self._stop_requested:
                self._end_refocus()
                return
            self.log.info(f'Pulsed ODMR: refocus before sweep {self._sweep + 1}.')
            self._sigOptimize.emit(True)

    @QtCore.Slot(bool, dict, object)
    def _optimize_state_updated(self, running, position, fit_data):
        with self._lock:
            if self._phase != self._REFOCUS:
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
            return
        # laser back in modulation: let it settle before the first point
        self._phase = self._MEASURE
        self._measure_running = False
        self._start_sent = False
        self._stop_sent = False
        QtCore.QTimer.singleShot(1500, self._resume_after_refocus)

    @QtCore.Slot()
    def _resume_after_refocus(self):
        with self._lock:
            if self._phase != self._MEASURE or self._measure_running:
                return
            if self._stop_requested:
                self._finish('stopped')
                return
            self._start_point()

    # ------------------------------------------------------------------------------------------- fit
    @QtCore.Slot()
    def do_fit(self):
        with self._lock:
            self._do_fit(log_errors=True)

    def _do_fit(self, log_errors=False):
        model_key = self._fit_model
        f, y, _, _ = self._averaged()
        mask = np.isfinite(y)
        f, y = f[mask], y[mask]
        if model_key == 'none' or f.size < 5 or np.ptp(y) == 0:
            if log_errors and model_key != 'none':
                self.log.error('Pulsed ODMR: not enough points to fit.')
            self._fit = None
            self.sigFitUpdated.emit()
            return
        try:
            if model_key == 'lorentzian':
                model = Lorentzian()
                params = model.estimators['Dip'](y, f)
                span = float(np.ptp(y))  # free depth and width (qudi's estimator bounds them to the smoothed data)
                params['amplitude'].set(min=-3 * span, max=0)
                params['sigma'].set(min=0.25 * float(np.min(np.abs(np.diff(np.sort(f))))))
                lines = ('',)
            elif model_key == 'double':
                model = DoubleLorentzian()
                params = model.estimators['Dips'](y, f)
                lines = ('_1', '_2')
            else:
                model = TripleLorentzian()
                params = model.estimators['Dips'](y, f)
                lines = ('_1', '_2', '_3')
            result = model.fit(y, params, x=f)
        except Exception as err:
            self._fit = None
            self.sigFitUpdated.emit()
            if log_errors:
                self.log.error(f'Pulsed ODMR: fit failed: {err}')
            else:
                self.log.warning(f'Pulsed ODMR: fit failed: {err}')
            return
        p = result.params
        values = dict()
        order = sorted(lines, key=lambda s: p[f'center{s}'].value)
        for i, suffix in enumerate(order, start=1):
            label = '' if len(lines) == 1 else f' {i}'
            sigma = p[f'sigma{suffix}']
            values[f'resonance{label} (Hz)'] = (p[f'center{suffix}'].value, p[f'center{suffix}'].stderr)
            values[f'FWHM{label} (Hz)'] = (2 * sigma.value, None if sigma.stderr is None else 2 * sigma.stderr)
            values[f'depth{label} (percent)'] = (-p[f'amplitude{suffix}'].value, p[f'amplitude{suffix}'].stderr)
        values['offset (percent)'] = (p['offset'].value, p['offset'].stderr)
        if len(lines) > 1:
            centers = [p[f'center{s}'].value for s in order]
            for i in range(len(centers) - 1):
                values[f'splitting {i + 1}-{i + 2} (Hz)'] = (centers[i + 1] - centers[i], None)
        x_fine = np.linspace(f.min(), f.max(), max(400, 8 * f.size))
        self._fit = {'model': model_key, 'values': values, 'curve': (x_fine, result.eval(x=x_fine)),
                     'sweeps': self._sweep}
        self.sigFitUpdated.emit()

    # ------------------------------------------------------------------------------------------- finish
    def _finish(self, reason):
        self._poll_timer.stop()
        self._dwell_timer.stop()
        self._phase = self._IDLE
        self._restore_settings()
        measured = self._measured_points()
        if measured and (self._fit is None or self._fit.get('sweeps') != self._sweep):
            self._do_fit()  # includes the unfinished last sweep
        if measured and self._auto_save:
            try:
                self._last_save_path = self._save(reason, self._save_tag)
            except Exception:
                self.log.exception('Pulsed ODMR: saving failed:')
        if self.module_state() == 'locked':
            self.module_state.unlock()
        self.log.info(f'Pulsed ODMR {reason}: {self._sweep} full sweep(s), {measured} points measured'
                      + (f', saved as {self._last_save_path}' if self._last_save_path else '') + '.')
        self.sigStateUpdated.emit(False)
        self.sigDataUpdated.emit()
        self._emit_status()

    def _restore_settings(self):
        if not self._restore:
            return
        restore, self._restore = self._restore, None
        pulsed = self._pulsed_master_logic()
        try:
            pulsed.set_ext_microwave_settings(restore['ext_microwave'])
            pulsed.set_measurement_settings({'invoke_settings': restore['invoke_settings']})
            if not restore['invoke_settings']:
                pulsed.set_measurement_settings(restore['measurement'])
                pulsed.set_fast_counter_settings(restore['fast_counter'])
            name, kind = restore['loaded_asset']
            if name and name != ENSEMBLE_NAME:
                if kind == 'PulseBlockEnsemble' and name in netobtain(pulsed.saved_pulse_block_ensembles):
                    pulsed.sample_ensemble(name, True)
                    self.log.info(f'Pulsed ODMR: sampling and loading "{name}" again (loaded before the run).')
                elif kind == 'PulseSequence' and name in netobtain(pulsed.saved_pulse_sequences):
                    pulsed.sample_sequence(name, True)
                    self.log.info(f'Pulsed ODMR: sampling and loading "{name}" again (loaded before the run).')
                else:
                    self.log.warning(f'Pulsed ODMR: "{name}" (loaded before the run) not found; "{ENSEMBLE_NAME}" '
                                     f'stays loaded.')
        except Exception:
            self.log.exception('Pulsed ODMR: the pulsed settings before the run were not all restored:')

    def _measured_points(self):
        return int(np.sum(np.isfinite(self._ratio()))) if self._ref.size else 0

    def _emit_status(self):
        points = len(self._frequencies)
        point = min(max(self._point, 0), max(points - 1, 0))
        frequency = float(self._frequencies[point]) if points else float('nan')
        per_point = float(self._run_settings.get('dwell', self._dwell)) + 0.4
        self.sigStatusUpdated.emit({'phase': self._phase, 'sweep': self._sweep + (1 if self.running else 0),
                                    'sweeps': int(self._sweeps), 'point': point + 1, 'points': points,
                                    'frequency': frequency, 'phase_elapsed': time.time() - self._phase_started,
                                    'sweep_duration': per_point * points,
                                    'started': self._started_at.isoformat(timespec='seconds')
                                    if self._started_at else ''})

    def _power_text(self, power):
        return f'gain {power:.0f}' if self._power_unit == 'gain' else f'{power:g} {self._power_unit}'

    # ------------------------------------------------------------------------------------------- saving
    @QtCore.Slot(str)
    def set_save_tag(self, tag):
        """ Name tag of the automatic saves. """
        self._save_tag = str(tag)

    @QtCore.Slot(str)
    def save_data(self, tag=''):
        with self._lock:
            if self._measured_points() == 0:
                self.log.error('Pulsed ODMR: nothing measured yet, nothing saved.')
                return
            try:
                self._last_save_path = self._save('saved during the run' if self.running else 'saved by hand', tag)
                self.log.info(f'Pulsed ODMR data saved: {self._last_save_path}')
            except Exception:
                self.log.exception('Pulsed ODMR: saving failed:')
            self.sigStateUpdated.emit(self.running)

    def collect_parameters(self):
        pulsed = self._pulsed_master_logic()
        params = {'pulsed_odmr': dict(self._run_settings or self.settings, power_unit=self._power_unit)}
        params['pulsed'] = _safe(lambda: {
            'ext_microwave': netobtain(pulsed.ext_microwave_settings),
            'fast_counter': netobtain(pulsed.fast_counter_settings),
            'analysis': netobtain(pulsed.analysis_settings),
            'extraction': netobtain(pulsed.extraction_settings),
            'generation': netobtain(pulsed.generation_parameters)})
        laser = self._laser_logic()
        if laser is not None:
            def laser_params():
                result = {'power_setpoint_W': netobtain(laser.power_setpoint), 'power_W': netobtain(laser.power),
                          'control_mode': str(netobtain(laser.control_mode))}
                if getattr(laser, 'has_modulation', False):
                    result['modulation'] = laser.modulation_settings
                return result
            params['laser'] = _safe(laser_params)
        return params

    def _header(self, reason, title, extra=()):
        lines = [title, f'saved: {datetime.datetime.now().isoformat(timespec="seconds")} ({reason})',
                 f'started: {self._started_at.isoformat(timespec="seconds") if self._started_at else ""}',
                 f'full sweeps: {self._sweep}, points measured: {self._measured_points()}',
                 'sequence: laser readout (reference) - wait - MW pi pulse - laser readout - wait; '
                 'ratio = after pi / reference, contrast = (ratio - 1) x 100 percent']
        if self._fit is not None:
            lines.append(f'fit: {FIT_MODELS[self._fit["model"]]} of the mean contrast, after {self._fit["sweeps"]} '
                         f'sweep(s)')
            for name, (value, error) in self._fit['values'].items():
                lines.append(f'fit {name}: {value:.8g}' + ('' if error is None else f' +- {error:.3g}'))
        lines += list(extra)
        out = list()
        _flatten('', self._parameters_at_start, out)
        return '\n'.join(lines + ['--- parameters at the start ---'] + out)

    def _save(self, reason, tag=''):
        timestamp = datetime.datetime.now()
        folder = self.module_default_data_dir
        os.makedirs(folder, exist_ok=True)
        tag = f'{tag.strip()}_' if tag and tag.strip() else ''
        stem = os.path.join(folder, f'{timestamp:%Y%m%d-%H%M-%S}_{tag}pulsed_odmr')
        f, contrast, error, n = self._averaged()
        with np.errstate(invalid='ignore'), _no_nan_warnings():
            ref = np.nanmean(self._ref, axis=0) if self._ref.size else np.full(len(f), np.nan)
            sig = np.nanmean(self._sig, axis=0) if self._sig.size else np.full(len(f), np.nan)
        names = ['frequency (Hz)', 'contrast mean (percent)', 'contrast error (percent)', 'reference mean',
                 'after pi mean', 'sweeps averaged']
        np.savetxt(f'{stem}.dat', np.column_stack([f, contrast, error, ref, sig, n]), fmt='%.10e', delimiter='\t',
                   header=self._header(reason, 'Pulsed ODMR: mean of all sweeps') + '\n' + '\t'.join(names))
        matrix = np.full((self._ref.shape[0] + 1, len(f) + 1), np.nan)
        matrix[0, 1:] = f
        matrix[1:, 0] = np.arange(1, self._ref.shape[0] + 1)
        matrix[1:, 1:] = 100 * (self._ratio() - 1)
        np.savetxt(f'{stem}_sweeps.dat', matrix, fmt='%.10e', delimiter='\t',
                   header=self._header(reason, 'Pulsed ODMR: contrast (percent) of every sweep',
                                       ['2D matrix: row 0 = frequency (Hz) from column 1; column 0 = sweep number '
                                        'from row 1; element [0, 0] = NaN; NaN = not measured. '
                                        'Load with numpy.loadtxt(file).']))
        try:
            import matplotlib.pyplot as plt
            fig = self._draw_figure(stem)
            fig.savefig(f'{stem}.png', dpi=150)
            plt.close(fig)
        except Exception:
            self.log.exception('Pulsed ODMR: figure not saved:')
        return f'{stem}.dat'

    def _draw_figure(self, stem):
        import matplotlib.pyplot as plt
        f, contrast, error, _ = self._averaged()
        fig, (ax, ax_map) = plt.subplots(1, 2, figsize=(12, 4.6), gridspec_kw={'width_ratios': [3, 2]})
        ax.errorbar(f / 1e6, contrast, yerr=error, fmt='o', ms=3, label=f'mean of {self._sweep} sweep(s)')
        if self._fit is not None:
            x, y = self._fit['curve']
            label = ', '.join(f'{k.split(" (")[0]} {v[0] / 1e6:.4f} MHz' for k, v in self._fit['values'].items()
                              if k.startswith('resonance'))
            ax.plot(np.asarray(x) / 1e6, y, '-', label=f'fit: {label}')
        ax.set_xlabel('Frequency (MHz)')
        ax.set_ylabel('Contrast (%)')
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
        sweeps = 100 * (self._ratio() - 1)
        if sweeps.size and len(f) > 1:
            df = (f[-1] - f[0]) / (len(f) - 1) / 1e6
            image = ax_map.imshow(sweeps, aspect='auto', origin='lower', interpolation='nearest',
                                  extent=(f[0] / 1e6 - df / 2, f[-1] / 1e6 + df / 2, 0.5, sweeps.shape[0] + 0.5))
            fig.colorbar(image, ax=ax_map, label='Contrast (%)')
        ax_map.set_xlabel('Frequency (MHz)')
        ax_map.set_ylabel('Sweep')
        s = self._run_settings or self.settings
        fig.suptitle(f'{os.path.basename(stem)}\npulsed ODMR, pi pulse {s["pi_pulse"] * 1e9:.1f} ns, '
                     f'{self._power_text(s["power"])}, {s["dwell"]:g} s per point', fontsize=9)
        fig.tight_layout()
        return fig


class _no_nan_warnings:
    """ Silences numpy's "mean of empty slice" / "degrees of freedom" warnings for columns without data. """

    def __enter__(self):
        import warnings
        self._catcher = warnings.catch_warnings()
        self._catcher.__enter__()
        warnings.simplefilter('ignore', category=RuntimeWarning)

    def __exit__(self, *args):
        return self._catcher.__exit__(*args)


def _safe(getter):
    try:
        return getter()
    except Exception as err:
        return {'not read': str(err)}


def _flatten(prefix, value, out):
    """ Nested dict -> 'a.b.c: value' lines (arrays as lists, long ones shortened). """
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(f'{prefix}.{key}' if prefix else str(key), item, out)
        return
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if isinstance(value, (list, tuple)) and len(value) > 12 and all(isinstance(v, (int, float)) for v in value):
        arr = np.asarray(value, dtype=float)
        out.append(f'{prefix}: {len(arr)} values {arr[0]:.6g} .. {arr[-1]:.6g}')
        return
    out.append(f'{prefix}: {value}')
