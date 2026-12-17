# -*- coding: utf-8 -*-
"""
NV saturation curve: APD count rate vs laser power at the objective (qudi version of
qudi-config/scripts/saturation_curve.py, same files).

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

__all__ = ['BocquelLabSaturationLogic', 'split_filters', 'same_filters', 'describe_filters']

import os
import re
import time
import datetime

import numpy as np
from PySide6 import QtCore
from scipy.optimize import curve_fit

from qudi.core.module import LogicBase
from qudi.core.connector import Connector
from qudi.core.statusvariable import StatusVar
from qudi.util.mutex import RecursiveMutex
from qudi.util.network import netobtain

DEFAULT_POWERS_MW = [0.1, 0.2, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 40, 60, 80]
FOLDER = 'saturation_curve'  # next to the module folders of the daily data folder, as the script


# ---------------------------------------------------------------------------------------------- ND filter helpers
def split_filters(text):
    """ 'ND1, ND0.5' / 'ND1 + ND0.5' -> ['ND1', 'ND0.5']; 'none', '0' or '' -> [] """
    items = [f.strip() for f in re.split(r'[,;+]', str(text)) if f.strip()]
    return [] if [f.lower() for f in items] in ([], ['none'], ['0']) else items


def total_od(filters):
    """ Sum of the optical densities if every filter is written as a number (ND1, OD0.5, NE10A -> 1.0), else None. """
    total = 0.0
    for f in filters:
        match = re.fullmatch(r'(?:ND|OD)?\s*([0-9]*\.?[0-9]+)', f, re.IGNORECASE)
        if match is None:
            match = re.fullmatch(r'NE([0-9]+)[AB]?', f, re.IGNORECASE)  # Thorlabs NE10A = OD 1.0
            if match is None:
                return None
            total += float(match.group(1)) / 10
        else:
            total += float(match.group(1))
    return total


def describe_filters(filters):
    if not filters:
        return 'none'
    od = total_od(filters)
    return ' + '.join(filters) + (f' (total OD {od:g})' if od is not None and len(filters) > 1 else '')


def same_filters(a, b):
    return sorted(f.lower().replace(' ', '') for f in a) == sorted(f.lower().replace(' ', '') for f in b)


def _file_tag(filters):
    text = '+'.join(filters) if filters else 'none'
    return ''.join(c if c.isalnum() or c in '.-+' else '-' for c in text)


def _saturation(p, i_sat, p_sat):
    return i_sat * p / (p + p_sat)


def _saturation_lin(p, i_sat, p_sat, c, d):
    return i_sat * p / (p + p_sat) + c * p + d


class BocquelLabSaturationLogic(LogicBase):
    """ Saturation curve of an NV, as qudi-config/scripts/saturation_curve.py but driven from a GUI:

    1. Calibration: the PM100D2 sensor at the objective; the laser steps through the powers and the power meter
       reading (power at the objective) is recorded for each set power. Saved as *_calibration.dat at once; a saved
       calibration can be loaded instead (the excitation ND filters in its header are compared with the present
       ones).
    2. NV: sensor removed, cursor on the NV; same power steps, APD counts of the time series averaged. Optional
       refocus (optimizer) before every n-th point.
    3. Background (optional): the same sweep with the cursor off the NV, subtracted before the fit.
    Fit: I(P) = I_sat P / (P + P_sat) against the power at the objective (with background subtraction), or with an
    extra linear term c P + d without background. The laser power is set back to its value before each sweep, also
    on Stop. The laser must emit in constant power (not digital modulation). The time series and the power monitor
    are started if they do not run.

    Files: <daily data folder>/saturation_curve/<time>_saturation_exc-<filters>_det-<filter>[_tag].dat / .png and
    _calibration.dat (same format as the script).

    Example config for copy-paste:

    saturation_logic:
        module.Class: 'bocquellab.saturation_logic.BocquelLabSaturationLogic'
        connect:
            laser_logic: 'laser_logic'
            time_series_logic: 'time_series_reader_logic'
            power_monitor_logic: 'power_monitor_logic'  # optional: only to measure a calibration
            optimize_logic: 'scanning_optimize_logic'  # optional: refocus during the NV sweep
    """

    _laser_logic = Connector(name='laser_logic', interface='LaserLogic')
    _time_series_logic = Connector(name='time_series_logic', interface='TimeSeriesReaderLogic')
    _power_monitor_logic = Connector(name='power_monitor_logic', interface='PowerMonitorLogic', optional=True)
    _optimize_logic = Connector(name='optimize_logic', interface='ScanningOptimizeLogic', optional=True)

    _powers_mw = StatusVar(name='powers_mw', default=list(DEFAULT_POWERS_MW))
    _settle = StatusVar(name='settle_time', default=1.0)
    _average = StatusVar(name='average_time', default=2.0)
    _channel = StatusVar(name='channel', default='')
    _measure_background = StatusVar(name='measure_background', default=True)
    _excitation_filters = StatusVar(name='excitation_filters', default='')
    _detection_filter = StatusVar(name='detection_filter', default='')
    _refocus_every = StatusVar(name='refocus_every', default=0)
    _auto_save = StatusVar(name='auto_save', default=True)
    _last_calibration_path = StatusVar(name='last_calibration_path', default='')

    sigSettingsUpdated = QtCore.Signal(dict)
    sigStateUpdated = QtCore.Signal(bool, str)  # running, sweep kind ('calibration', 'nv', 'background' or '')
    sigStatusUpdated = QtCore.Signal(dict)
    sigDataUpdated = QtCore.Signal()

    _sigStartTimeSeries = QtCore.Signal()
    _sigStartMonitor = QtCore.Signal()
    _sigOptimize = QtCore.Signal(bool)
    _sigStartSweep = QtCore.Signal(str)  # start / stop run in this module's thread (callable from any thread)
    _sigStopSweep = QtCore.Signal()

    KINDS = ('calibration', 'nv', 'background')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = RecursiveMutex()
        self._kind = ''  # running sweep
        self._index = -1
        self._rows = list()
        self._powers = list()
        self._p_start = None
        self._stop_requested = False
        self._phase = 'idle'  # 'idle', 'settling', 'refocus'
        self._phase_started = 0.0
        self._refocus_started = False
        self._timer = None
        self._calibration = None  # (N, 4) set mW, laser mW, objective mW, std mW
        self._calibration_info = dict()
        self._nv = None  # (N, 4) set mW, laser mW, counts mean, counts std (c/s)
        self._background = None
        self._filters_of = dict()  # kind -> (excitation filters, detection filter) at the time of its sweep
        self._fit = None
        self._last_save_stem = ''
        self._save_tag = ''  # name tag for automatic saves (set_save_tag, from the GUI's save field)
        self._run_channel = ''
        self._connections = list()

    # ------------------------------------------------------------------------------------------- lifecycle
    def on_activate(self):
        queued = QtCore.Qt.ConnectionType.QueuedConnection
        self._timer = QtCore.QTimer()
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._timer_elapsed, queued)
        self._sigStartSweep.connect(self._start_sweep, queued)
        self._sigStopSweep.connect(self._stop_sweep, queued)
        self._sigStartTimeSeries.connect(self._time_series_logic().start_reading, queued)
        monitor = self._power_monitor_logic()
        if monitor is not None:
            self._sigStartMonitor.connect(monitor.start_monitoring, queued)
        optimizer = self._optimize_logic()
        if optimizer is not None:
            self._sigOptimize.connect(optimizer.toggle_optimize, queued)
            optimizer.sigOptimizeStateChanged.connect(self._optimize_state_updated, queued)
            self._connections.append((optimizer.sigOptimizeStateChanged, self._optimize_state_updated))
        if self._last_calibration_path and os.path.isfile(self._last_calibration_path):
            try:
                self._load_calibration(self._last_calibration_path)
            except Exception as err:
                self.log.warning(f'Saturation: last calibration not loaded again: {err}')

    def on_deactivate(self):
        if self._kind:
            self._stop_requested = True
            self._end_sweep('module deactivated')
        self._timer.stop()
        self._timer.timeout.disconnect()
        for signal in (self._sigStartTimeSeries, self._sigStartMonitor, self._sigOptimize, self._sigStartSweep,
                       self._sigStopSweep):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._connections = list()

    # ------------------------------------------------------------------------------------------- settings
    @property
    def settings(self):
        with self._lock:
            return {'powers_mw': [float(p) for p in self._powers_mw], 'settle_time': float(self._settle),
                    'average_time': float(self._average), 'channel': str(self._channel),
                    'measure_background': bool(self._measure_background),
                    'excitation_filters': str(self._excitation_filters),
                    'detection_filter': str(self._detection_filter), 'refocus_every': int(self._refocus_every),
                    'auto_save': bool(self._auto_save)}

    @QtCore.Slot(dict)
    def set_settings(self, settings):
        with self._lock:
            if self._kind and not set(settings) <= {'auto_save', 'measure_background'}:
                self.log.error('Saturation: settings cannot change during a sweep (except auto-save).')
                settings = {k: v for k, v in settings.items() if k in ('auto_save', 'measure_background')}
            try:
                if 'powers_mw' in settings:
                    powers = [float(p) for p in settings['powers_mw']]
                    if not powers or any(p <= 0 for p in powers):
                        raise ValueError('powers must be > 0 mW')
                    self._powers_mw = powers
                if 'settle_time' in settings:
                    self._settle = max(0.0, float(settings['settle_time']))
                if 'average_time' in settings:
                    self._average = max(0.1, float(settings['average_time']))
                if 'channel' in settings:
                    self._channel = str(settings['channel'])
                for key in ('measure_background', 'auto_save'):
                    if key in settings:
                        setattr(self, f'_{key}', bool(settings[key]))
                if 'excitation_filters' in settings:
                    self._excitation_filters = str(settings['excitation_filters']).strip()
                if 'detection_filter' in settings:
                    detection = split_filters(settings['detection_filter'])
                    if len(detection) > 1:
                        raise ValueError('one detection filter only (or none)')
                    self._detection_filter = str(settings['detection_filter']).strip()
                if 'refocus_every' in settings:
                    self._refocus_every = max(0, int(settings['refocus_every']))
            except (ValueError, TypeError) as err:
                self.log.error(f'Saturation settings not applied: {err}')
            self.sigSettingsUpdated.emit(self.settings)

    @property
    def available_channels(self):
        try:
            return list(netobtain(self._time_series_logic().active_channel_names))
        except Exception:
            return []

    @property
    def refocus_available(self):
        return self._optimize_logic() is not None

    @property
    def calibration_available(self):
        return self._power_monitor_logic() is not None

    def _channel_name(self):
        channels = self.available_channels
        if self._channel in channels:
            return self._channel
        if not channels:
            raise ValueError('the time series has no active channel')
        return channels[0]

    # ------------------------------------------------------------------------------------------- results
    @property
    def running(self):
        return bool(self._kind)

    @property
    def calibration_info(self):
        with self._lock:
            return dict(self._calibration_info)

    @property
    def last_save_stem(self):
        return self._last_save_stem

    @property
    def data(self):
        """ dict: calibration / nv / background (arrays or None), objective (power at the objective of the NV
        points, mW, or None), net (NV - background, c/s, or None), fit (dict or None), kind / index of the sweep
        running. """
        with self._lock:
            objective = net = None
            if self._nv is not None and self._calibration is not None:
                objective = self._objective_power(self._nv[:, 0])
            if self._nv is not None and self._background is not None and len(self._background) == len(self._nv):
                net = self._nv[:, 2] - self._background[:, 2]
            current = None
            if self._kind:
                current = np.array(self._rows) if self._rows else np.zeros((0, 4))
            return {'calibration': None if self._calibration is None else self._calibration.copy(),
                    'nv': None if self._nv is None else self._nv.copy(),
                    'background': None if self._background is None else self._background.copy(),
                    'objective': objective, 'net': net, 'fit': None if self._fit is None else dict(self._fit),
                    'kind': self._kind, 'index': self._index, 'current': current}

    def calibration_mismatch(self):
        """ None if the calibration matches the present excitation filters, else a text describing the mismatch. """
        if self._calibration is None:
            return None
        cal = self._calibration_info.get('excitation')
        now = split_filters(self._excitation_filters)
        if cal is None:
            return (f'the calibration does not record its excitation ND filters; you have {describe_filters(now)}')
        if not same_filters(cal, now):
            return (f'the calibration was taken with excitation ND filters {describe_filters(cal)}, you have '
                    f'{describe_filters(now)}')
        return None

    def _objective_power(self, set_powers):
        """ Power at the objective for the given set powers (interpolated if the calibration used other steps). """
        cal = self._calibration
        order = np.argsort(cal[:, 0])
        return np.interp(set_powers, cal[order, 0], cal[order, 2])

    # ------------------------------------------------------------------------------------------- calibration file
    @QtCore.Slot(str)
    def load_calibration(self, path):
        with self._lock:
            if self._kind:
                self.log.error('Saturation: no calibration change during a sweep.')
                return
            try:
                self._load_calibration(path)
                self.log.info(f'Saturation: calibration loaded from {path}')
            except Exception as err:
                self.log.error(f'Saturation: calibration not loaded from {path}: {err}')
            self.sigDataUpdated.emit()

    def _load_calibration(self, path):
        calibration = np.loadtxt(path, ndmin=2)
        if calibration.shape[1] < 3:
            raise ValueError(f'{calibration.shape[1]} columns, expected set / laser / objective power (mW)')
        if calibration.shape[1] == 3:
            calibration = np.column_stack([calibration, np.zeros(len(calibration))])
        excitation = None
        with open(path, encoding='utf-8') as file:
            for line in file:
                if not line.startswith('#'):
                    break
                key, _, value = line[1:].partition(':')
                if key.strip().lower() in ('excitation nd filters', 'nd filter'):
                    excitation = split_filters(re.sub(r'\(total OD.*\)', '', value))
        self._calibration = calibration[:, :4]
        self._calibration_info = {'source': path, 'excitation': excitation,
                                  'time': datetime.datetime.fromtimestamp(os.path.getmtime(path)).isoformat(
                                      timespec='minutes')}
        self._last_calibration_path = path
        self._update_fit()

    # ------------------------------------------------------------------------------------------- sweeps
    @QtCore.Slot(str)
    def start_sweep(self, kind):
        """ kind: 'calibration' (power meter at the objective), 'nv' or 'background' (APD counts). Any thread. """
        self._sigStartSweep.emit(str(kind))

    @QtCore.Slot()
    def stop_sweep(self):
        """ Any thread. """
        self._sigStopSweep.emit()

    @QtCore.Slot(str)
    def _start_sweep(self, kind):
        with self._lock:
            if self._kind:
                self.log.warning('Saturation: a sweep is already running.')
                return
            try:
                wait = self._prepare(kind)
            except Exception as err:
                self.log.error(f'Saturation: {kind} sweep not started: {err}')
                self.sigStateUpdated.emit(False, '')
                return
            self.module_state.lock()
            self._kind = kind
            self._rows = list()
            self._index = -1
            self._stop_requested = False
            self.sigStateUpdated.emit(True, kind)
            self.log.info(f'Saturation: {kind} sweep started, {len(self._powers)} powers '
                          f'{self._powers[0]:g} .. {self._powers[-1]:g} mW.')
            self._phase = 'settling'
            self._phase_started = time.time()
            self._timer.start(int(1000 * wait))  # 0, or the start-up of the time series / power monitor
            self._index = -1
            self._emit_status()

    def _prepare(self, kind):
        """ Checks; starts the time series / power monitor if needed; returns the extra wait before the first point. """
        if kind not in self.KINDS:
            raise ValueError(f'unknown sweep {kind!r}')
        laser = self._laser_logic()
        powers = [float(p) for p in self._powers_mw]
        p_max = float(netobtain(laser.power_range)[1]) * 1e3
        too_high = [p for p in powers if p > p_max]
        if too_high:
            raise ValueError(f'powers {too_high} mW above the laser limit {p_max:.1f} mW')
        if getattr(laser, 'has_modulation', False) and laser.is_digital_modulation(laser.modulation_settings):
            raise ValueError('the laser is in digital modulation: switch it to constant power in the laser GUI')
        state = str(netobtain(laser.laser_state)).lower().split('.')[-1]
        if state == 'off':
            raise ValueError('the laser is off: switch it on in the laser GUI')
        if state != 'on':
            self.log.warning(f'Saturation: laser state {state!r} (not ON): check that it emits.')
        wait = 0.0
        if kind == 'calibration':
            monitor = self._power_monitor_logic()
            if monitor is None:
                raise ValueError('no power_monitor_logic connected: load a saved calibration instead')
            if str(monitor.unit) != 'W':
                raise ValueError(f'power meter unit {monitor.unit!r}, expected W')
            if not monitor.is_running:
                self.log.info('Saturation: starting the power monitor.')
                self._sigStartMonitor.emit()
                wait = 1.0
        else:
            if self._calibration is None:
                raise ValueError('no calibration: measure one (sensor at the objective) or load a saved one')
            series = self._time_series_logic()
            channel = self._channel_name()
            window = float(netobtain(series.trace_window_size))
            if window < self._average + 0.5:
                raise ValueError(f'time series window {window:g} s too short for {self._average:g} s of averaging: '
                                 f'enlarge it in the time series GUI')
            if series.module_state() != 'locked':
                self.log.info('Saturation: starting the time series.')
                self._sigStartTimeSeries.emit()
                wait = 1.0
            self._run_channel = channel
            if kind == 'nv' and self._refocus_every > 0 and self._optimize_logic() is None:
                raise ValueError('refocus requested but no optimize_logic is connected')
        self._powers = powers
        self._filters_of[kind] = (split_filters(self._excitation_filters), split_filters(self._detection_filter))
        self._p_start = float(netobtain(laser.power_setpoint))
        return wait

    @QtCore.Slot()
    def _stop_sweep(self):
        with self._lock:
            if not self._kind:
                self.sigStateUpdated.emit(False, '')
                return
            self._stop_requested = True
            self.log.info('Saturation: stop requested.')
            if self._phase == 'refocus' and self._refocus_started:
                self._sigOptimize.emit(False)  # its end continues in _optimize_state_updated
                return
            self._timer.stop()
            self._end_sweep('stopped')

    @QtCore.Slot()
    def _timer_elapsed(self):
        """ Settle + average time of the point at self._index elapsed (or the start-up wait for index -1). """
        with self._lock:
            if not self._kind or self._phase != 'settling':
                return
            if self._index >= 0:
                try:
                    self._read_point()
                except Exception as err:
                    self.log.error(f'Saturation: {self._kind} sweep stopped at {self._powers[self._index]:g} mW: '
                                   f'{err}')
                    self._stop_requested = True
                    self._end_sweep('error')
                    return
            self._next_point()

    def _next_point(self):
        if self._stop_requested:
            self._end_sweep('stopped')
            return
        self._index += 1
        if self._index >= len(self._powers):
            self._end_sweep('finished')
            return
        if self._kind == 'nv' and self._refocus_every > 0 and self._index > 0 and \
                self._index % self._refocus_every == 0 and self._phase != 'refocus':
            self._start_refocus()
            return
        self._set_point()

    def _set_point(self):
        power = self._powers[self._index]
        try:
            self._laser_logic().set_power(power * 1e-3)
        except Exception as err:
            self.log.error(f'Saturation: laser power {power:g} mW not set: {err}')
            self._stop_requested = True
            self._end_sweep('error')
            return
        self._phase = 'settling'
        self._phase_started = time.time()
        self._timer.start(int(1000 * (self._settle + self._average)))
        self._emit_status()

    def _read_point(self):
        power = self._powers[self._index]
        p_laser = float(netobtain(self._laser_logic().power)) * 1e3
        if self._kind == 'calibration':
            times, values = (np.asarray(netobtain(a), dtype=float) for a in self._power_monitor_logic().data)
            if values.size == 0:
                raise ValueError('no power meter readings (is the power monitor running?)')
            last = values[times >= times[-1] - self._average]
            mean, std = float(np.mean(last)) * 1e3, float(np.std(last)) * 1e3
            self.log.info(f'Saturation calibration: set {power:g} mW, laser {p_laser:.3f} mW: objective '
                          f'{mean:.4f} +- {std:.4f} mW')
        else:
            series = self._time_series_logic()
            _, data = series.trace_data
            trace = np.asarray(netobtain(data[self._run_channel]), dtype=float)
            n = max(1, int(round(self._average * float(netobtain(series.data_rate)))))
            last = trace[-n:]
            mean, std = float(np.mean(last)), float(np.std(last))
            if mean <= 0:
                self.log.warning(f'Saturation: no counts at {power:g} mW (channel {self._run_channel}).')
            self.log.info(f'Saturation {self._kind}: set {power:g} mW, laser {p_laser:.3f} mW: '
                          f'{mean / 1e3:.2f} +- {std / 1e3:.2f} kcps')
        self._rows.append([power, p_laser, mean, std])
        self.sigDataUpdated.emit()

    # ------------------------------------------------------------------------------------------- refocus
    def _start_refocus(self):
        self._phase = 'refocus'
        self._refocus_started = False
        self._phase_started = time.time()
        self._emit_status()
        self.log.info(f'Saturation: refocus before {self._powers[self._index]:g} mW.')
        self._sigOptimize.emit(True)
        QtCore.QTimer.singleShot(30000, self._refocus_watchdog)

    @QtCore.Slot()
    def _refocus_watchdog(self):
        with self._lock:
            if self._kind and self._phase == 'refocus' and not self._refocus_started:
                self.log.warning('Saturation: the refocus did not start; continuing without it.')
                self._phase = 'settling'
                self._set_point()

    @QtCore.Slot(bool, dict, object)
    def _optimize_state_updated(self, running, position, fit_data):
        with self._lock:
            if not self._kind or self._phase != 'refocus':
                return
            if running:
                self._refocus_started = True
            elif self._refocus_started:
                self._phase = 'settling'
                if self._stop_requested:
                    self._end_sweep('stopped')
                else:
                    self._set_point()

    # ------------------------------------------------------------------------------------------- end of a sweep
    def _end_sweep(self, reason):
        kind = self._kind
        self._timer.stop()
        try:
            if self._p_start is not None:
                self._laser_logic().set_power(self._p_start)
                self.log.info(f'Saturation: laser power set back to {self._p_start * 1e3:.2f} mW.')
        except Exception:
            self.log.exception('Saturation: the laser power was not set back:')
        self._p_start = None
        rows = np.array(self._rows) if self._rows else None
        complete = rows is not None and len(rows) == len(self._powers)
        if rows is not None and (complete or kind != 'calibration'):
            if kind == 'calibration':
                self._calibration = rows
                excitation = self._filters_of[kind][0]
                self._calibration_info = {'source': 'measured', 'excitation': excitation,
                                          'time': datetime.datetime.now().isoformat(timespec='minutes')}
                try:
                    path = self._save_calibration()
                    self._calibration_info['source'] = path
                    self._last_calibration_path = path
                except Exception:
                    self.log.exception('Saturation: calibration not saved:')
            elif kind == 'nv':
                self._nv = rows
                self._background = None  # a background belongs to the NV sweep before it
            else:
                self._background = rows
        elif kind == 'calibration' and rows is not None:
            self.log.warning('Saturation: incomplete calibration discarded.')
        self._kind = ''
        self._phase = 'idle'
        self._rows = list()
        self._update_fit()
        if self.module_state() == 'locked':
            self.module_state.unlock()
        self.log.info(f'Saturation: {kind} sweep {reason}.')
        # auto-save after the last count sweep of the procedure (background if it is measured, else the NV)
        last_step = 'background' if self._measure_background else 'nv'
        if self._auto_save and kind == last_step and self._nv is not None and reason in ('finished', 'stopped'):
            self._save()
        self.sigStateUpdated.emit(False, '')
        self.sigDataUpdated.emit()
        self._emit_status()

    def _update_fit(self):
        self._fit = None
        if self._nv is None or self._calibration is None or len(self._nv) < 4:
            return
        x = self._objective_power(self._nv[:, 0])
        with_bg = self._background is not None and len(self._background) == len(self._nv)
        y = self._nv[:, 2] - self._background[:, 2] if with_bg else self._nv[:, 2]
        try:
            if with_bg:
                popt, pcov = curve_fit(_saturation, x, y, p0=[y.max() * 1.5, np.median(x)], maxfev=10000)
                names = ['I_sat (c/s)', 'P_sat (mW)']
            else:
                popt, pcov = curve_fit(_saturation_lin, x, y, p0=[y.max(), np.median(x), 0, y.min()], maxfev=10000)
                names = ['I_sat (c/s)', 'P_sat (mW)', 'c (c/s/mW)', 'd (c/s)']
            errors = np.sqrt(np.diag(pcov))
            self._fit = {'names': names, 'values': [float(v) for v in popt], 'errors': [float(e) for e in errors],
                         'background_subtracted': with_bg}
        except Exception as err:
            self.log.warning(f'Saturation: fit failed: {err}')

    def fit_curve(self, x):
        fit = self._fit
        if fit is None:
            return None
        function = _saturation if fit['background_subtracted'] else _saturation_lin
        return function(np.asarray(x, dtype=float), *fit['values'])

    def _emit_status(self):
        total = len(self._powers)
        index = max(self._index, 0)
        self.sigStatusUpdated.emit({'kind': self._kind, 'phase': self._phase, 'index': index + 1, 'points': total,
                                    'power': self._powers[min(index, total - 1)] if total else float('nan'),
                                    'point_time': self._settle + self._average})

    # ------------------------------------------------------------------------------------------- saving
    def _folder(self):
        folder = os.path.join(os.path.dirname(str(self.module_default_data_dir)), FOLDER)
        os.makedirs(folder, exist_ok=True)
        return folder

    def _filters_text(self, kind):
        excitation, detection = self._filters_of.get(kind, (split_filters(self._excitation_filters),
                                                            split_filters(self._detection_filter)))
        return (f'excitation ND filters: {describe_filters(excitation)}\n'
                f'detection ND filter: {describe_filters(detection)}\n'), excitation, detection

    def _save_calibration(self):
        text, excitation, detection = self._filters_text('calibration')
        stem = os.path.join(self._folder(), f'{datetime.datetime.now():%Y%m%d-%H%M-%S}_saturation_exc-'
                                            f'{_file_tag(excitation)}')
        path = stem + '_calibration.dat'
        np.savetxt(path, self._calibration, delimiter='\t',
                   header=f'Power at the objective (PM100D2), settle {self._settle} s, average {self._average} s\n'
                          + text + 'set_power_mW\tlaser_power_mW\tobjective_power_mW\tobjective_std_mW')
        self.log.info(f'Saturation: calibration saved: {path}')
        return path

    @QtCore.Slot(str)
    def set_save_tag(self, tag):
        """ Name tag of the automatic saves. """
        self._save_tag = str(tag)

    @QtCore.Slot(str)
    def save_data(self, tag=''):
        with self._lock:
            if self._nv is None:
                self.log.error('Saturation: no NV sweep measured, nothing saved.')
                return
            self._save(tag)
            self.sigStateUpdated.emit(bool(self._kind), self._kind)

    def _save(self, tag=None):
        try:
            text, excitation, detection = self._filters_text('nv')
            tag = str(self._save_tag if tag is None else tag).strip()
            stem = os.path.join(self._folder(), f'{datetime.datetime.now():%Y%m%d-%H%M-%S}_saturation_exc-'
                                                f'{_file_tag(excitation)}_det-{_file_tag(detection)}'
                                + (f'_{"".join(c if c.isalnum() or c in ".-+_" else "-" for c in tag)}'
                                   if tag else ''))
            nv, bg = self._nv, self._background
            if bg is not None and len(bg) != len(nv):
                bg = None
            x = self._objective_power(nv[:, 0])
            cols = 'set_power_mW\tlaser_power_mW\tobjective_power_mW\tNV_cps\tNV_std_cps'
            table = np.column_stack([nv[:, 0], nv[:, 1], x, nv[:, 2], nv[:, 3]])
            if bg is not None:
                cols += '\tbackground_cps\tbackground_std_cps'
                table = np.column_stack([table, bg[:, 2], bg[:, 3]])
            header = (f'NV saturation curve, channel {self._run_channel or self._channel}, '
                      f'settle {self._settle} s, average {self._average} s\n' + text +
                      f'objective power from {self._calibration_info.get("source", "")}\n')
            mismatch = self.calibration_mismatch()
            if mismatch:
                header += f'WARNING: {mismatch}\n'
            if self._fit is not None:
                header += ''.join(f'{n} = {v:.6g} +- {e:.3g}\n'
                                  for n, v, e in zip(self._fit['names'], self._fit['values'], self._fit['errors']))
            np.savetxt(stem + '.dat', table, delimiter='\t', header=header + cols)
            self._draw_figure(stem, x, nv, bg, excitation, detection)
            self._last_save_stem = stem
            self.log.info(f'Saturation: saved {stem}.dat and .png')
        except Exception:
            self.log.exception('Saturation: saving failed:')

    def _draw_figure(self, stem, x, nv, bg, excitation, detection):
        import matplotlib.pyplot as plt
        cal = self._calibration
        fig, (ax_cal, ax) = plt.subplots(1, 2, figsize=(11, 4.2))
        ax_cal.errorbar(cal[:, 0], cal[:, 2], cal[:, 3], fmt='o', ms=4)
        ax_cal.set_xlabel('laser set power (mW)')
        ax_cal.set_ylabel('power at the objective (mW)')
        ax_cal.set_title('calibration')
        ax_cal.grid(alpha=0.3)
        ax.errorbar(x, nv[:, 2] / 1e3, nv[:, 3] / 1e3, fmt='o', ms=4, label='NV')
        if bg is not None:
            ax.errorbar(x, bg[:, 2] / 1e3, bg[:, 3] / 1e3, fmt='s', ms=3, label='background')
            ax.plot(x, (nv[:, 2] - bg[:, 2]) / 1e3, 'D', ms=4, label='NV - background')
        if self._fit is not None:
            xf = np.linspace(0, x.max() * 1.05, 300)
            v = self._fit['values']
            ax.plot(xf, self.fit_curve(xf) / 1e3, '-',
                    label=f'fit: I_sat = {v[0] / 1e3:.1f} kcps, P_sat = {v[1]:.3g} mW')
        ax.set_xlabel('power at the objective (mW)')
        ax.set_ylabel('count rate (kcps)')
        ax.set_title('saturation')
        ax.legend(fontsize=8)
        ax.grid(alpha=0.3)
        fig.suptitle(f'{os.path.basename(stem)}\nexcitation ND: {describe_filters(excitation)},  detection ND: '
                     f'{describe_filters(detection)}', fontsize=9)
        fig.tight_layout()
        fig.savefig(stem + '.png', dpi=150)
        plt.close(fig)
