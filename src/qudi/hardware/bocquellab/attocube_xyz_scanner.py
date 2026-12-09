# -*- coding: utf-8 -*-
"""
Qudi scanner module for the confocal scan in x, y and z: x and y come from the NI scanning probe interfuse
(attocube scanners on ANC300 DC-IN, see bocquellab/attocube_ni_scanning_probe_interfuse.py), z is an attocube
ANSz100 scanner driven by the ANC300 itself in offset mode (no NI output), stepped point by point (z scans) or line by
line (xz / yz scans).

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

__all__ = ['AttocubeXYZScanner']

import json
import os
import time
from contextlib import ExitStack
from typing import Dict, Optional

import numpy as np
from PySide6 import QtCore

from qudi.core.configoption import ConfigOption
from qudi.core.connector import Connector
from qudi.interface.finite_sampling_io_interface import SamplingOutputMode
from qudi.interface.scanning_probe_interface import ScanningProbeInterface, ScanConstraints, ScannerAxis, \
    ScanData, ScanSettings
from qudi.util.constraints import ScalarConstraint
from qudi.util.mutex import Mutex
from qudi.util.paths import get_appdata_dir


class AttocubeXYZScanner(ScanningProbeInterface):
    """ Confocal scanner x, y (NI card -> ANC300 DC-IN) + z (ANC300 offset mode).

    Connect the scanning logic to this module instead of the xy interfuse. What it does:
    - x / y: everything (cursor moves, 1D / 2D scans) is passed on to the xy interfuse unchanged.
    - z cursor moves: the ANC300 offset of the z axis is ramped at z_max_move_velocity (blocking, one console
      session, about 1 ms per step command).
    - z scans: only z alone (1D z scan, the optimizer z step). For every point: set z, count one short NI frame
      (z_samples_per_point samples at z_samples_per_point x frequency; the first sample is dropped as settling
      time) with x / y held at their voltages, mean in c/s. Then z returns to its start position. Expect about
      1/frequency + 30 ms per point.
    - xz / yz scans (x or y fast, z slow; z as the fast axis is refused): for every line z is set on the ANC300, then
      the xy interfuse runs a normal 1D line scan of the fast axis (forward and back, with the other xy axis held at
      its target). The fast axis waits at the line start between lines. Back scan settings (resolution) are passed
      on.
    - End of a z / xz / yz scan (or stop): the scanner stays where the scan ended (return_after_scan: False, default:
      z at the last point / line, the fast axis at the line start where the back line ends); with
      return_after_scan: True z ramps back and the fast axis moves back to the positions before the scan.
    - z safety: on activation the z axis is switched to offset mode at 0 V (ANC300 grounds it first), then ramped
      to the position saved at the last move (restore_z_position) or to the range start. On deactivation (also when
      qudi closes) z ramps to 0 V and is grounded. z voltage = linear map of z_position_range onto z_voltage_range;
      the ANC300 module refuses anything above its offset_max_voltage for z as a second limit.
    - The z position is written to %APPDATA%\\qudi\\<module name>_position.json at every z move.
    - Coordinate transformation (tilt correction) is not supported.

    Example config for copy-paste:

    xyz_scanner:
        module.Class: 'bocquellab.attocube_xyz_scanner.AttocubeXYZScanner'
        connect:
            xy_scanner: ni_scanner  # bocquellab AttocubeNiScanningProbeInterfuse
            anc300: anc300  # z must be an offset axis of the ANC300 module (offset_max_voltage)
            scan_hardware: ni_scanner_io  # NI finite sampling IO of the xy interfuse, used for z scans
        options:
            z_position_range: [0, 24e-6]  # m; ANSz100 at room temperature: 24 um for 0-60 V
            z_voltage_range: [0, 60]  # V at the ANC300 for z_position_range
            z_frequency_range: [1, 100]  # optional, z points per second
            z_resolution_range: [2, 500]  # optional
            z_max_move_velocity: 100e-6  # optional, m/s
            z_samples_per_point: 10  # optional
            restore_z_position: True  # optional
            return_after_scan: False  # optional, see above (x / y scans: option of the xy interfuse)
    """

    _threaded = True

    _xy_scanner = Connector(name='xy_scanner', interface='AttocubeNiScanningProbeInterfuse')
    _anc300 = Connector(name='anc300', interface='AttocubeANC300')
    _scan_hardware = Connector(name='scan_hardware', interface='FiniteSamplingIOInterface')

    _z_position_range = ConfigOption(name='z_position_range', missing='error')
    _z_voltage_range = ConfigOption(name='z_voltage_range', missing='error')
    _z_frequency_range = ConfigOption(name='z_frequency_range', default=[1, 100])
    _z_resolution_range = ConfigOption(name='z_resolution_range', default=[2, 500])
    _z_max_move_velocity = ConfigOption(name='z_max_move_velocity', default=100e-6)
    _z_samples_per_point = ConfigOption(name='z_samples_per_point', default=10)
    _restore_z_position = ConfigOption(name='restore_z_position', default=True)
    _return_after_scan = ConfigOption(name='return_after_scan', default=False)

    _Z = 'z'
    _RAMP_STEP_TIME = 0.01  # s between two z ramp steps

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._z_lock = Mutex()
        self._data_lock = Mutex()
        self._constraints: Optional[ScanConstraints] = None
        self._mode = None  # 'xy', 'z' or 'line' (x / y fast, z slow): kind of the configured scan
        self._z_target = 0.0
        self._z_voltage = 0.0  # voltage last written to the ANC300
        self._z_scan_data: Optional[ScanData] = None
        self._z_scan = None  # state of a running z scan
        self._xy_poll_timer = None
        self._z_step_timer = None
        self._line_settings: Optional[ScanSettings] = None  # configured xz / yz scan
        self._line_back_settings: Optional[ScanSettings] = None
        self._line_back_data: Optional[ScanData] = None
        self._line_scan = None  # state of a running xz / yz scan
        self._line_timer = None
        self._line_poll_timer = None

    # ---------------------------------------------------------------- module lifecycle
    def on_activate(self):
        p0, p1 = sorted(float(p) for p in self._z_position_range)
        v0, v1 = sorted(float(v) for v in self._z_voltage_range)
        anc = self._anc300()
        limit = anc.offset_axes.get(self._Z)
        if limit is None:
            raise RuntimeError(f'ANC300 module has no offset axis "{self._Z}" (option offset_max_voltage).')
        if not (0 <= v0 < v1 <= limit) or not p0 < p1:
            raise ValueError(f'z_voltage_range {self._z_voltage_range} must lie in 0 .. {limit} V (ANC300 limit) '
                             f'and z_position_range {self._z_position_range} must be increasing.')
        self._p_range = (p0, p1)
        self._v_range = (v0, v1)
        self._constraints = self._build_constraints()

        self._xy_poll_timer = QtCore.QTimer(parent=self)
        self._xy_poll_timer.setInterval(100)
        self._xy_poll_timer.timeout.connect(self._poll_xy_scan)
        self._z_step_timer = QtCore.QTimer(parent=self)
        self._z_step_timer.setSingleShot(True)
        self._z_step_timer.timeout.connect(self._z_scan_step)
        self._line_timer = QtCore.QTimer(parent=self)
        self._line_timer.setSingleShot(True)
        self._line_timer.timeout.connect(self._line_scan_step)
        self._line_poll_timer = QtCore.QTimer(parent=self)
        self._line_poll_timer.setInterval(20)
        self._line_poll_timer.timeout.connect(self._line_scan_poll)

        anc.enable_offset(self._Z)
        self._z_voltage = 0.0
        self._z_target = self._voltage_to_position(0.0)
        try:
            target = self._position_to_restore()
            with self._z_lock, anc.offset_session(self._Z) as set_voltage:
                self._ramp_z(target, set_voltage, self._z_max_move_velocity)
        except Exception:
            self._ground_z()
            raise
        self.log.info(f'z on ANC300 offset at {self._z_target * 1e6:.3f} um ({self._z_voltage:.3f} V).')

    def on_deactivate(self):
        try:
            if self.module_state() == 'locked':
                self._stop_scan()
        except Exception:
            self.log.exception('Could not stop the scan.')
        try:
            self._save_z_position('deactivation')
            with self._z_lock, self._anc300().offset_session(self._Z) as set_voltage:
                self._ramp_z_voltage(0.0, set_voltage, self._z_max_move_velocity)
        except Exception:
            self.log.exception('Ramp of z to 0 V failed; grounding anyway.')
        finally:
            self._ground_z()
            for timer in (self._xy_poll_timer, self._z_step_timer, self._line_timer, self._line_poll_timer):
                if timer is not None:
                    timer.stop()

    # ---------------------------------------------------------------- ScanningProbeInterface
    @property
    def constraints(self) -> ScanConstraints:
        return self._constraints

    def reset(self):
        pass

    @property
    def scan_settings(self) -> Optional[ScanSettings]:
        if self._mode in ('z', 'line'):
            with self._data_lock:
                return None if self._z_scan_data is None else self._z_scan_data.settings
        return self._xy_scanner().scan_settings

    @property
    def back_scan_settings(self) -> Optional[ScanSettings]:
        if self._mode == 'z':
            return None
        if self._mode == 'line':
            with self._data_lock:
                if self._line_back_data is not None:
                    return self._line_back_data.settings
                return self._line_back_settings
        return self._xy_scanner().back_scan_settings

    def configure_scan(self, settings: ScanSettings) -> None:
        if self.module_state() != 'idle':
            raise RuntimeError('Unable to configure a scan while a scan is running.')
        self._constraints.check_settings(settings)
        if self._Z in settings.axes:
            axes = tuple(settings.axes)
            if axes == (self._Z,):
                with self._data_lock:
                    self._z_scan_data = ScanData.from_constraints(settings, self._constraints)
                    self._line_back_data = None
                self._mode = 'z'
            elif len(axes) == 2 and axes[1] == self._Z:
                with self._data_lock:
                    self._z_scan_data = ScanData.from_constraints(settings, self._constraints)
                    self._line_back_data = None
                self._line_settings = settings
                self._line_back_settings = None
                self._mode = 'line'
            else:
                raise ValueError(f'z is set by the ANC300 and can only be the slow axis of a 2D scan (xz, yz) or '
                                 f'scanned alone; scan axes {axes} refused.')
        else:
            self._xy_scanner().configure_scan(settings)
            self._mode = 'xy'

    def configure_back_scan(self, settings: ScanSettings) -> None:
        if self._mode == 'z':
            # the logic sends back scan settings whenever the optimizer runs; a z scan has no back scan: ignore them
            return
        if self._mode == 'line':
            if self.module_state() != 'idle':
                raise RuntimeError('Unable to configure a back scan while a scan is running.')
            self._constraints.check_back_scan_settings(settings, self._line_settings)
            self._line_back_settings = settings
            return
        self._xy_scanner().configure_back_scan(settings)

    def move_absolute(self, position, velocity=None, blocking=False):
        if self.module_state() != 'idle':
            self.log.error('Cannot move the scanner while a scan is running.')
            return self.get_target()
        unknown = set(position) - set(self._constraints.axes)
        if unknown:
            self.log.error(f'Invalid axes {unknown} in position.')
            return self.get_target()
        xy = self._xy_scanner()
        xy_part = {ax: pos for ax, pos in position.items() if ax != self._Z}
        if xy_part:
            xy_target = xy.get_target()
            if any(abs(float(pos) - xy_target[ax]) > 1e-12 for ax, pos in xy_part.items()):
                xy.move_absolute(xy_part, velocity=velocity, blocking=blocking)
        if self._Z in position:
            z = float(position[self._Z])
            bounds = self._p_range
            if not bounds[0] <= z <= bounds[1]:
                z_clipped = min(max(z, bounds[0]), bounds[1])
                self.log.warning(f'z position {z} out of range {bounds}; clipped to {z_clipped}.')
                z = z_clipped
            if abs(z - self._z_target) > 1e-12:
                z_velocity = self._z_max_move_velocity if velocity is None else min(velocity,
                                                                                    self._z_max_move_velocity)
                try:
                    with self._z_lock, self._anc300().offset_session(self._Z) as set_voltage:
                        self._ramp_z(z, set_voltage, z_velocity)
                finally:
                    self._save_z_position('move')
        return self.get_target()

    def move_relative(self, distance, velocity=None, blocking=False):
        target = self.get_target()
        return self.move_absolute({ax: target[ax] + d for ax, d in distance.items()}, velocity, blocking)

    def get_target(self) -> Dict[str, float]:
        target = dict(self._xy_scanner().get_target())
        target[self._Z] = self._z_target
        return target

    def get_position(self) -> Dict[str, float]:
        position = dict(self._xy_scanner().get_position())
        position[self._Z] = self._z_target
        return position

    def start_scan(self):
        if self.thread() is not QtCore.QThread.currentThread():
            QtCore.QMetaObject.invokeMethod(self, '_start_scan', QtCore.Qt.ConnectionType.BlockingQueuedConnection)
        else:
            self._start_scan()

    def stop_scan(self):
        if self.thread() is not QtCore.QThread.currentThread():
            QtCore.QMetaObject.invokeMethod(self, '_stop_scan', QtCore.Qt.ConnectionType.BlockingQueuedConnection)
        else:
            self._stop_scan()

    def get_scan_data(self) -> Optional[ScanData]:
        if self._mode in ('z', 'line'):
            with self._data_lock:
                return None if self._z_scan_data is None else self._z_scan_data.copy()
        return self._xy_scanner().get_scan_data()

    def get_back_scan_data(self) -> Optional[ScanData]:
        if self._mode == 'z':
            return None
        if self._mode == 'line':
            with self._data_lock:
                return None if self._line_back_data is None else self._line_back_data.copy()
        return self._xy_scanner().get_back_scan_data()

    def emergency_stop(self):
        self.stop_scan()

    # ---------------------------------------------------------------- scans (module thread)
    @QtCore.Slot()
    def _start_scan(self):
        if self.module_state() != 'idle':
            self.log.error('A scan is already running.')
            return
        if self._mode == 'xy':
            self.module_state.lock()
            try:
                self._xy_scanner().start_scan()
            except Exception:
                self.module_state.unlock()
                raise
            self._xy_poll_timer.start()
        elif self._mode == 'z':
            self.module_state.lock()
            try:
                self._prepare_z_scan()
            except Exception:
                self.log.exception('Could not start the z scan.')
                self._finish_z_scan()
                return
            self._z_step_timer.start(0)
        elif self._mode == 'line':
            self.module_state.lock()
            try:
                self._prepare_line_scan()
            except Exception:
                self.log.exception('Could not start the xz / yz scan.')
                self._finish_line_scan()
                return
            self._line_timer.start(0)
        else:
            self.log.error('No scan configured.')

    @QtCore.Slot()
    def _stop_scan(self):
        if self._mode == 'z' and self._z_scan is not None:
            self._finish_z_scan()
            return
        if self._mode == 'line' and self._line_scan is not None:
            self._finish_line_scan()
            return
        self._xy_poll_timer.stop()
        try:
            xy = self._xy_scanner()
            if xy.module_state() != 'idle':
                xy.stop_scan()
        finally:
            if self.module_state() == 'locked':
                self.module_state.unlock()

    @QtCore.Slot()
    def _poll_xy_scan(self):
        if self._xy_scanner().module_state() == 'idle':
            self._xy_poll_timer.stop()
            if self.module_state() == 'locked':
                self.module_state.unlock()

    def _prepare_z_scan(self):
        with self._data_lock:
            data = self._z_scan_data
            settings = data.settings
            data.new_scan()
            data.scanner_target_at_start = self.get_target()
            data.data = {ch: np.full(settings.resolution, np.nan) for ch in settings.channels}
        xy = self._xy_scanner()
        io = self._scan_hardware()
        terminals = xy.input_channel_mapping
        inputs = {ch: terminals[ch] for ch in settings.channels}
        voltages = xy.target_voltages()
        k = max(2, int(self._z_samples_per_point))
        io.set_sample_rate(float(settings.frequency) * k)
        io.set_active_channels(input_channels=list(inputs.values()), output_channels=list(voltages))
        io.set_output_mode(SamplingOutputMode.JUMP_LIST)
        io.set_frame_data({ch: np.full(k, v) for ch, v in voltages.items()})

        stack = ExitStack()
        try:
            stack.enter_context(self._z_lock)
            set_voltage = stack.enter_context(self._anc300().offset_session(self._Z))
            start_target = self._z_target
            positions = np.linspace(settings.range[0][0], settings.range[0][1], settings.resolution[0])
            self._z_scan = {'stack': stack, 'set_voltage': set_voltage, 'positions': positions, 'index': 0,
                            'samples': k, 'inputs': {ch: t.lower() for ch, t in inputs.items()},
                            'start_target': start_target, 'timeout': 2.0 * k / io.sample_rate + 2.0}
            self._ramp_z(positions[0], set_voltage, self._z_max_move_velocity)
        except Exception:
            stack.close()
            self._z_scan = None
            raise

    @QtCore.Slot()
    def _z_scan_step(self):
        scan = self._z_scan
        if scan is None:
            return
        io = self._scan_hardware()
        i = scan['index']
        k = scan['samples']
        try:
            self._set_z(scan['positions'][i], scan['set_voltage'])
            io.start_buffered_frame()
            deadline = time.perf_counter() + scan['timeout']
            while io.samples_in_buffer < k:
                if time.perf_counter() > deadline:
                    raise TimeoutError(f'NI frame of {k} samples not complete within {scan["timeout"]:.1f} s.')
                time.sleep(0.001)
            samples = io.get_buffered_samples(k)
            io.stop_buffered_frame()
            samples = {str(key).lower(): value for key, value in samples.items()}
            with self._data_lock:
                values = self._z_scan_data.data
                for ch, terminal in scan['inputs'].items():
                    values[ch][i] = float(np.mean(samples[terminal][1:]))
                self._z_scan_data.data = values
        except Exception:
            self.log.exception(f'z scan failed at point {i}.')
            self._finish_z_scan()
            return
        scan['index'] = i + 1
        if scan['index'] >= len(scan['positions']):
            self._finish_z_scan()
        else:
            self._z_step_timer.start(0)

    def _finish_z_scan(self):
        self._z_step_timer.stop()
        scan, self._z_scan = self._z_scan, None
        io = self._scan_hardware()
        try:
            if io.is_running:
                io.stop_buffered_frame()
        except Exception:
            self.log.exception('Could not stop the NI frame.')
        if scan is not None:
            try:
                if self._return_after_scan:
                    self._ramp_z(scan['start_target'], scan['set_voltage'], self._z_max_move_velocity)
            except Exception:
                self.log.exception('Could not move z back to its position before the scan.')
            finally:
                scan['stack'].close()
                self._save_z_position('after z scan')
        if self.module_state() == 'locked':
            self.module_state.unlock()

    # ---------------------------------------------------------------- xz / yz scans (module thread)
    def _prepare_line_scan(self):
        """ Data arrays, fast axis to the line start, z to the first line (z lock and offset session kept open). """
        settings = self._line_settings
        fast = settings.axes[0]
        xy = self._xy_scanner()
        line = ScanSettings(channels=settings.channels, axes=(fast,), range=(settings.range[0],),
                            resolution=(settings.resolution[0],), frequency=settings.frequency)
        xy.configure_scan(line)
        line = xy.scan_settings  # as clipped by the interfuse
        back_line = None
        if self._line_back_settings is not None:
            back = self._line_back_settings
            back_line = ScanSettings(channels=settings.channels, axes=(fast,), range=line.range,
                                     resolution=(back.resolution[0],), frequency=back.frequency)
            xy.configure_back_scan(back_line)
        back_resolution = xy.back_scan_settings.resolution[0]
        back_settings = ScanSettings(channels=settings.channels, axes=settings.axes, range=settings.range,
                                     resolution=(back_resolution, settings.resolution[1]),
                                     frequency=xy.back_scan_settings.frequency)
        start_target = self.get_target()
        with self._data_lock:
            data = self._z_scan_data
            data.new_scan()
            data.scanner_target_at_start = dict(start_target)
            data.data = {ch: np.full(settings.resolution, np.nan) for ch in settings.channels}
            back_data = ScanData.from_constraints(back_settings, self._constraints)
            back_data.new_scan()
            back_data.scanner_target_at_start = dict(start_target)
            back_data.data = {ch: np.full(back_settings.resolution, np.nan) for ch in settings.channels}
            self._line_back_data = back_data

        stack = ExitStack()
        self._line_scan = {'stack': stack, 'set_voltage': None, 'index': 0, 'line': line, 'back_line': back_line,
                           'z_positions': np.linspace(settings.range[1][0], settings.range[1][1],
                                                      settings.resolution[1]),
                           'start_target': start_target}
        xy.move_absolute({fast: float(line.range[0][0])}, blocking=True)
        stack.enter_context(self._z_lock)
        self._line_scan['set_voltage'] = stack.enter_context(self._anc300().offset_session(self._Z))
        self._ramp_z(self._line_scan['z_positions'][0], self._line_scan['set_voltage'], self._z_max_move_velocity)

    @QtCore.Slot()
    def _line_scan_step(self):
        """ Set z of the next line and start the 1D scan of the fast axis on the xy interfuse. """
        scan = self._line_scan
        if scan is None:
            return
        xy = self._xy_scanner()
        i = scan['index']
        try:
            self._ramp_z(scan['z_positions'][i], scan['set_voltage'], self._z_max_move_velocity)
            if i > 0:  # the first line was configured in _prepare_line_scan
                xy.configure_scan(scan['line'])
                if scan['back_line'] is not None:
                    xy.configure_back_scan(scan['back_line'])
            xy.start_scan()
            if xy.module_state() != 'locked':
                raise RuntimeError('The xy scanner did not start the line scan (see its log entry).')
        except Exception:
            self.log.exception(f'xz / yz scan failed at line {i}.')
            self._finish_line_scan()
            return
        self._line_poll_timer.start()

    @QtCore.Slot()
    def _line_scan_poll(self):
        scan = self._line_scan
        if scan is None:
            self._line_poll_timer.stop()
            return
        xy = self._xy_scanner()
        if xy.module_state() != 'idle':
            return
        self._line_poll_timer.stop()
        i = scan['index']
        try:
            forward = xy.get_scan_data().data
            backward = xy.get_back_scan_data()
            backward = None if backward is None else backward.data
            with self._data_lock:
                values = self._z_scan_data.data
                for ch in values:
                    values[ch][:, i] = forward[ch]
                self._z_scan_data.data = values
                if backward is not None and self._line_back_data is not None:
                    back_values = self._line_back_data.data
                    for ch in back_values:
                        back_values[ch][:, i] = backward[ch]
                    self._line_back_data.data = back_values
            if any(np.isnan(forward[ch]).any() for ch in forward):
                raise RuntimeError('The line scan stopped before its end.')
        except Exception:
            self.log.exception(f'xz / yz scan failed at line {i}.')
            self._finish_line_scan()
            return
        scan['index'] = i + 1
        if scan['index'] >= len(scan['z_positions']):
            self._finish_line_scan()
        else:
            self._line_timer.start(0)

    def _finish_line_scan(self):
        self._line_timer.stop()
        self._line_poll_timer.stop()
        scan, self._line_scan = self._line_scan, None
        xy = self._xy_scanner()
        try:
            if xy.module_state() != 'idle':
                xy.stop_scan()
        except Exception:
            self.log.exception('Could not stop the line scan of the xy scanner.')
        if scan is not None:
            start = scan['start_target']
            try:
                if scan['set_voltage'] is not None and self._return_after_scan:
                    self._ramp_z(start[self._Z], scan['set_voltage'], self._z_max_move_velocity)
            except Exception:
                self.log.exception('Could not move z back to its position before the scan.')
            finally:
                scan['stack'].close()
                self._save_z_position('after xz / yz scan')
            try:
                if self._return_after_scan:
                    fast = scan['line'].axes[0]
                    xy.move_absolute({fast: start[fast]}, blocking=True)
            except Exception:
                self.log.exception('Could not move the fast axis back to its position before the scan.')
        if self.module_state() == 'locked':
            self.module_state.unlock()

    # ---------------------------------------------------------------- z helpers
    def _build_constraints(self) -> ScanConstraints:
        xy = self._xy_scanner().constraints
        p0, p1 = self._p_range
        f_range = tuple(sorted(float(f) for f in self._z_frequency_range))
        r_range = tuple(sorted(int(r) for r in self._z_resolution_range))
        z_axis = ScannerAxis(name=self._Z, unit='m',
                             position=ScalarConstraint(default=p0, bounds=(p0, p1)),
                             step=ScalarConstraint(default=0, bounds=(0, p1 - p0)),
                             resolution=ScalarConstraint(default=min(max(20, r_range[0]), r_range[1]),
                                                         bounds=r_range, enforce_int=True),
                             frequency=ScalarConstraint(default=min(max(20.0, f_range[0]), f_range[1]),
                                                        bounds=f_range))
        return ScanConstraints(axis_objects=tuple(xy.axis_objects) + (z_axis,),
                               channel_objects=tuple(xy.channel_objects),
                               back_scan_capability=xy.back_scan_capability,
                               has_position_feedback=False,
                               square_px_only=False)

    def _position_to_voltage(self, position: float) -> float:
        (p0, p1), (v0, v1) = self._p_range, self._v_range
        return v0 + (float(position) - p0) * (v1 - v0) / (p1 - p0)

    def _voltage_to_position(self, voltage: float) -> float:
        (p0, p1), (v0, v1) = self._p_range, self._v_range
        return p0 + (float(voltage) - v0) * (p1 - p0) / (v1 - v0)

    def _set_z(self, position, set_voltage):
        voltage = self._position_to_voltage(position)
        set_voltage(voltage)
        self._z_voltage = voltage
        self._z_target = float(position)

    def _ramp_z(self, position, set_voltage, velocity):
        """ Ramp to a position inside z_position_range (caller holds the z lock and an offset session). """
        self._ramp_z_voltage(self._position_to_voltage(position), set_voltage, velocity)
        self._z_target = float(position)

    def _ramp_z_voltage(self, voltage, set_voltage, velocity):
        (p0, p1), (v0, v1) = self._p_range, self._v_range
        max_step = abs(velocity) * self._RAMP_STEP_TIME * (v1 - v0) / (p1 - p0)
        start = self._z_voltage
        steps = max(1, int(np.ceil(abs(voltage - start) / max_step)))
        for i in range(1, steps + 1):
            v = start + (voltage - start) * i / steps
            set_voltage(v)
            self._z_voltage = v
            if i < steps:
                time.sleep(self._RAMP_STEP_TIME)
        self._z_target = self._voltage_to_position(self._z_voltage)

    def _ground_z(self):
        try:
            self._anc300().ground([self._Z])
        except Exception:
            self.log.exception('Could not put the z axis in GND. Check the ANC300 front panel.')
        self._z_voltage = 0.0

    # ---------------------------------------------------------------- z position file
    @property
    def _position_file(self):
        return os.path.join(get_appdata_dir(create_missing=True), f'{self.module_name}_position.json')

    def _save_z_position(self, reason):
        try:
            data = {'position': {self._Z: float(self._z_target)}, 'saved': time.strftime('%Y-%m-%d %H:%M:%S'),
                    'reason': reason}
            tmp = self._position_file + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as file:
                json.dump(data, file, indent=1)
            os.replace(tmp, self._position_file)
            self.log.debug(f'z position saved ({reason}): {self._z_target}')
        except Exception:
            self.log.exception('Could not save the z position.')

    def _position_to_restore(self) -> float:
        start = self._p_range[0]
        if not self._restore_z_position:
            return start
        try:
            with open(self._position_file, encoding='utf-8') as file:
                data = json.load(file)
            z = float(data['position'][self._Z])
        except FileNotFoundError:
            return start
        except Exception:
            self.log.exception(f'Could not read the saved z position {self._position_file}.')
            return start
        z = min(max(z, self._p_range[0]), self._p_range[1])
        self.log.info(f'Saved z position {z} from {data.get("saved")} ({data.get("reason")}).')
        return z
