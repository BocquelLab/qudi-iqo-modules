# -*- coding: utf-8 -*-
"""
qudi's laser logic plus the run mode of lasers with a digital power modulation input (Cobolt 06-01:
constant power / digital power modulation).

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

__all__ = ['BocquelLabLaserLogic']

from PySide6 import QtCore

from qudi.logic.laser_logic import LaserLogic
from qudi.util.network import netobtain


class BocquelLabLaserLogic(LaserLogic):
    """ qudi's LaserLogic, plus:
    - run mode switch for lasers whose hardware module has set_digital_power_modulation(power),
      set_constant_power_mode() and get_modulation_settings() (laser.cobolt_06_laser.Cobolt06Laser).
      Other lasers work as with qudi's LaserLogic (has_modulation is False).
    - control-mode changes found by the polling loop reach the GUI (qudi's loop emits the signal with a
      wrong number of arguments, the error is swallowed).

    Example config for copy-paste:

    laser_logic:
        module.Class: 'bocquellab.laser_logic.BocquelLabLaserLogic'
        options:
            query_interval: 1.0
        connect:
            laser: 'cobolt_laser'
    """

    # dict from the hardware's get_modulation_settings() (run_mode, digital, analog, modulation_power,
    # constant_power), or None if it could not be read
    sigModulationChanged = QtCore.Signal(object)

    _MODULATION_METHODS = ('get_modulation_settings', 'set_digital_power_modulation', 'set_constant_power_mode')

    @property
    def has_modulation(self):
        """ True if the laser hardware module can switch to digital power modulation. """
        laser = self._laser()
        return all(callable(getattr(laser, name, None)) for name in self._MODULATION_METHODS)

    @property
    def modulation_settings(self):
        """ dict (see sigModulationChanged) or None (no modulation support, or read error, logged). """
        if not self.has_modulation:
            return None
        with self._thread_lock:
            try:
                return dict(netobtain(self._laser().get_modulation_settings()))
            except Exception:
                self.log.exception('Could not read the modulation settings of the laser:')
                return None

    @staticmethod
    def is_digital_modulation(settings):
        """ True if ``settings`` (modulation_settings) describe digital power modulation. """
        return bool(settings) and str(settings.get('run_mode', '')).lower() == 'powermodulation' and \
            bool(settings.get('digital'))

    @QtCore.Slot(object)
    def set_digital_modulation(self, power=None):
        """ Digital power modulation: the laser emits ``power`` (W; None keeps the present ON level) while
        its digital modulation input is high, nothing while it is low.
        """
        with self._thread_lock:
            try:
                self._laser().set_digital_power_modulation(None if power is None else float(power))
            except Exception:
                self.log.exception('Could not switch the laser to digital power modulation:')
            self._emit_mode_update()

    @QtCore.Slot()
    def set_constant_power_mode(self):
        """ Back to the constant power run mode at its own power setpoint. """
        with self._thread_lock:
            try:
                self._laser().set_constant_power_mode()
            except Exception:
                self.log.exception('Could not switch the laser to constant power:')
            self._emit_mode_update()

    def _emit_mode_update(self):
        self.sigModulationChanged.emit(self.modulation_settings)
        self.sigControlModeChanged.emit(self.control_mode)
        self.sigPowerSetpointChanged.emit(self.power_setpoint, None)

    @QtCore.Slot()
    def _query_loop_body(self):
        with self._thread_lock:
            previous_mode = self._last_control_mode
            super()._query_loop_body()
            if self._last_control_mode != previous_mode:  # changed outside this logic (console, front panel)
                self.sigControlModeChanged.emit(self._last_control_mode)
                if self.has_modulation:
                    self.sigModulationChanged.emit(self.modulation_settings)
