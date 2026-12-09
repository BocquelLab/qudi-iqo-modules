# -*- coding: utf-8 -*-
"""
Qudi interfuse for the confocal scan with attocube scanners driven by the NI card through the DC-IN inputs of an
ANC300: the NI scanning probe interfuse, plus switching the ANC300 axes between GND and DC-IN automatically.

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

__all__ = ['AttocubeNiScanningProbeInterfuse']

import json
import os
import time

import numpy as np
from PySide6 import QtCore

from qudi.core.configoption import ConfigOption
from qudi.core.connector import Connector
from qudi.hardware.interfuse.ni_scanning_probe_interfuse import NiScanningProbeInterfuse
from qudi.util.paths import get_appdata_dir


class AttocubeNiScanningProbeInterfuse(NiScanningProbeInterfuse):
    """ NI scanning probe interfuse that also switches the ANC300 scanner axes.

    Activation: the upstream activation (the NI outputs return to their last setpoint while the ANC300 axes are
    still in GND), then the NI outputs of all scanner axes are set to the start of their range (0 V), and only
    then the ANC300 axes are switched to DC-IN; nothing jumps on the piezo. With restore_position (default) the
    outputs then ramp at maximum_move_velocity to the position saved at the last deactivation (clipped to the
    position ranges). Without a position sensor the piezo comes back only approximately (hysteresis, creep: a few %
    of the distance); refocus with the optimizer. If the ANC300 cannot be switched or the ramp fails, the axes are
    put back in GND and the activation fails.

    Deactivation (also when qudi closes): any scan or cursor move is stopped, the position is saved, the NI
    outputs ramp to the range start at maximum_move_velocity, then the ANC300 axes go to GND (the ANC300 module
    grounds them again when it is deactivated itself).

    The position is written to %APPDATA%\qudi\<module name>_position.json at every cursor move (target of
    move_absolute), after every scan and on deactivation, so it survives a qudi crash.

    End of a scan: the scanner stays where the scan frame ended (return_after_scan: False, default); the target
    becomes that position. Upstream moves back to the target before the scan, and first switches the plain NI
    outputs back on at their old setpoint, which made the outputs jump to the old position in one step. Here the
    outputs are switched back on at the voltage the frame ended on (no jump), also with return_after_scan: True
    (then followed by a ramp at maximum_move_velocity back to the target before the scan).

    Without the optional anc300 connector it behaves like the upstream interfuse (blind scan: NI outputs only).
    If qudi crashes, nothing grounds the axes: the ANC300 stays in DC-IN at the last NI voltage.

    Options are those of interfuse.ni_scanning_probe_interfuse.NiScanningProbeInterfuse.

    Example config for copy-paste:

    ni_scanner:
        module.Class: 'bocquellab.attocube_ni_scanning_probe_interfuse.AttocubeNiScanningProbeInterfuse'
        connect:
            scan_hardware: ni_scanner_io
            analog_output: ni_scanner_ao
            anc300: anc300  # optional; leave out for a blind scan with the ANC300 untouched
        options:
            ni_channel_mapping: {x: 'ao0', y: 'ao1', APD1: 'PFI0'}
            position_ranges: {x: [0, 50e-6], y: [0, 50e-6]}
            frequency_ranges: {x: [1, 1000], y: [1, 1000]}
            resolution_ranges: {x: [2, 1000], y: [2, 1000]}
            input_channel_units: {APD1: 'c/s'}
            maximum_move_velocity: 100e-6
            default_backward_resolution: 50
            restore_position: True  # optional: ramp back to the last saved position after switching DC-IN on
            return_after_scan: False  # optional: stay where the scan ended (False) or ramp back to the old target
    """

    _anc300 = Connector(name='anc300', interface='AttocubeANC300', optional=True)
    _restore_position = ConfigOption(name='restore_position', default=True)
    _return_after_scan = ConfigOption(name='return_after_scan', default=False)

    _RAMP_STEP_TIME = 0.01  # s between two NI output steps of the ramp on deactivation

    def on_activate(self):
        super().on_activate()
        anc = self._anc300()
        if anc is None:
            self.log.warning('No ANC300 connected: blind scan, the scanner axes are not switched.')
            return
        missing = [ax for ax in self.constraints.axes if ax not in anc.axes]
        if missing:
            super().on_deactivate()
            raise RuntimeError(f'Scanner axes {missing} have no ANC300 axis (anc300 option "axes": {anc.axes}).')
        try:
            anc.ground(self._own_axes())  # in case it was switched on the front panel since its activation
            start = self._range_start()
            self._write_ao_positions(start)
            self._target_pos = dict(start)
            anc.enable_dc_in(list(self.constraints.axes))
            restored = self._position_to_restore()
            if restored:
                self._ramp_ao_to(restored)
        except Exception:
            try:
                anc.ground(self._own_axes())
            except Exception:
                self.log.exception('Could not put the ANC300 axes back in GND. Check the front panel.')
            super().on_deactivate()
            raise
        self.log.info(f'ANC300 axes {list(self.constraints.axes)} in DC-IN, scanner at '
                      f'{self._target_pos}' + (' (restored)' if restored else ' (range start)'))

    def on_deactivate(self):
        anc = self._anc300()
        try:
            super().on_deactivate()  # stops the cursor move and a running scan frame
        finally:
            if anc is not None:
                self._save_position(self._target_pos, 'deactivation')
                try:
                    self._ramp_ao_to(self._range_start())
                except Exception:
                    self.log.exception('Ramp of the NI outputs to the range start failed; grounding anyway.')
                finally:
                    try:
                        anc.ground(self._own_axes())
                    except Exception:
                        self.log.exception('Could not put the ANC300 axes in GND. Check the front panel.')

    def move_absolute(self, position, velocity=None, blocking=False):
        target = super().move_absolute(position, velocity=velocity, blocking=blocking)
        if self._anc300() is not None and not self.is_scan_running:
            self._save_position(target, 'move')
        return target

    # ---------------------------------------------------------------- for bocquellab/attocube_xyz_scanner.py
    @property
    def input_channel_mapping(self):
        """ Scanner input channel name -> NI terminal, e.g. {'APD1': 'PFI0'}. """
        return {ch: self._ni_channel_mapping[ch] for ch in self._input_channel_units}

    def target_voltages(self):
        """ NI output channel -> voltage of the current target, e.g. {'ao0': 1.2, 'ao1': 0.4}. """
        return self._voltages(self._target_pos)

    def _own_axes(self):
        return list(self.constraints.axes)

    # start and stop scan are invoked by name (QMetaObject.invokeMethod): keep them as slots of this class
    @QtCore.Slot()
    def _start_scan(self):
        super()._start_scan()

    @QtCore.Slot()
    def _stop_scan(self):
        try:
            end = self._frame_end_voltages()
        except Exception:
            self.log.exception('Could not determine where the scan frame ended.')
            end = None
        if end is not None:
            # the plain NI outputs write their stored setpoint when they are switched on again (upstream: the target
            # before the scan, a jump): make it the voltage the frame ended on
            setpoints = getattr(self._ni_ao(), '_setpoints', None)
            if isinstance(setpoints, dict):
                setpoints.update(end)
            else:
                self.log.warning('Analog output module has no _setpoints: the outputs may jump at the end of the scan.')
            if not self._return_after_scan and self._stored_target_pos:
                self._stored_target_pos = self._voltage_dict_to_position_dict(end)
        super()._stop_scan()
        if self._anc300() is not None:
            self._save_position(self._target_pos, 'after scan')

    def _init_ni_scan_arrays(self, settings, back_settings):
        voltages = super()._init_ni_scan_arrays(settings, back_settings)
        self._frame_voltages = {ch: np.array(v, dtype=float) for ch, v in voltages.items()}
        return voltages

    def _frame_end_voltages(self):
        """ NI output channel -> voltage of the last frame sample output so far; None if no frame was started. """
        frame = getattr(self, '_frame_voltages', None)
        container = getattr(self, 'raw_data_container', None)
        if not frame or container is None:
            return None
        n = int(container.number_of_non_nan_values)
        io = self._ni_finite_sampling_io()
        if io.is_running:
            n += int(io.samples_in_buffer)
        if n <= 0:
            return None
        length = len(next(iter(frame.values())))
        index = min(n, length) - 1
        return {ch: float(v[index]) for ch, v in frame.items()}

    # ---------------------------------------------------------------- helpers
    def _position_to_restore(self):
        """ Saved position of every scanner axis, clipped to the position ranges; None if nothing to restore. """
        if not self._restore_position:
            return None
        saved = self._load_position()
        if saved is None:
            return None
        axes = self.constraints.axes
        if set(saved) != set(axes):
            self.log.warning(f'Saved position {saved} does not match the scanner axes {list(axes)}; not restored.')
            return None
        position = {ax: float(np.clip(float(saved[ax]), *axes[ax].position.bounds)) for ax in axes}
        if position == self._range_start():
            return None
        return position

    @property
    def _position_file(self):
        return os.path.join(get_appdata_dir(create_missing=True), f'{self.module_name}_position.json')

    def _save_position(self, position, reason):
        """ Write the position (m per axis) at once, atomically; never raises. """
        try:
            data = {'position': {ax: float(np.squeeze(pos)) for ax, pos in dict(position).items()},
                    'saved': time.strftime('%Y-%m-%d %H:%M:%S'), 'reason': reason}
            tmp = self._position_file + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as file:
                json.dump(data, file, indent=1)
            os.replace(tmp, self._position_file)
            self.log.debug(f'Scanner position saved ({reason}): {data["position"]}')
        except Exception:
            self.log.exception('Could not save the scanner position.')

    def _load_position(self):
        try:
            with open(self._position_file, encoding='utf-8') as file:
                data = json.load(file)
            position = {str(ax): float(pos) for ax, pos in data['position'].items()}
        except FileNotFoundError:
            return None
        except Exception:
            self.log.exception(f'Could not read the saved scanner position {self._position_file}.')
            return None
        self.log.info(f'Saved scanner position {position} from {data.get("saved")} ({data.get("reason")}).')
        return position

    def _range_start(self):
        return {ax: float(self.constraints.axes[ax].position.minimum) for ax in self.constraints.axes}

    def _voltages(self, positions):
        return {self._ni_channel_mapping[ax]: float(np.squeeze(self._position_to_voltage(ax, pos)))
                for ax, pos in positions.items()}

    def _write_ao_positions(self, positions):
        """ Write the NI outputs once, then release them (they keep their value). """
        ao = self._ni_ao()
        try:
            self._toggle_ao_setpoint_channels(True)
            for channel, voltage in self._voltages(positions).items():
                ao.set_setpoint(channel, voltage)
        finally:
            self._toggle_ao_setpoint_channels(False)

    def _ramp_ao_to(self, positions):
        """ Move the NI outputs in small steps at maximum_move_velocity (blocking), then release them. """
        ao = self._ni_ao()
        try:
            self._toggle_ao_setpoint_channels(True)
            current = self._voltage_dict_to_position_dict(ao.setpoints)
            axes = list(positions)
            start = np.array([current[ax] for ax in axes], dtype=float)
            end = np.array([positions[ax] for ax in axes], dtype=float)
            distance = float(np.max(np.abs(end - start))) if axes else 0.0
            velocity = float(self._NiScanningProbeInterfuseBare__max_move_velocity)
            steps = max(1, int(np.ceil(distance / (velocity * self._RAMP_STEP_TIME))))
            for i in range(1, steps + 1):
                point = start + (end - start) * i / steps
                for channel, voltage in self._voltages(dict(zip(axes, point))).items():
                    ao.set_setpoint(channel, voltage)
                time.sleep(self._RAMP_STEP_TIME)
            self._target_pos = dict(positions)
        finally:
            self._toggle_ao_setpoint_channels(False)
