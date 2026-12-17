# -*- coding: utf-8 -*-
"""
qudi's pulsed measurement GUI with the external microwave power as an integer DAC gain (RFSoC pulser with
power_unit 'gain').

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

__all__ = ['BocquelLabPulsedMeasurementGui']

from PySide6 import QtCore, QtWidgets

from qudi.core.configoption import ConfigOption
from qudi.core.statusvariable import StatusVar
from qudi.gui.pulsed.pulsed_maingui import PulsedMeasurementGui
from qudi.gui.bocquellab.shared_save_tag import link_save_tag


class _GainSpinBox(QtWidgets.QSpinBox):
    """ Integer power field in DAC gain units, a drop-in for the ScienDSpinBox power field of the pulsed GUI
    (takes floats in setValue / setRange; the GUI reacts to editingFinished: Enter or leaving the field).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setKeyboardTracking(False)
        self.setPrefix('gain ')
        self.setSingleStep(100)
        self.setToolTip('Generator gain of the microwave pulses in DAC units (full scale 32766), limited by '
                        'max_gain of rfsoc_pulser / rfsoc_microwave. Applied when the measurement starts.')

    def setValue(self, value):
        super().setValue(int(round(float(value))))

    def setRange(self, minimum, maximum):
        super().setRange(int(round(float(minimum))), int(round(float(maximum))))


class BocquelLabPulsedMeasurementGui(PulsedMeasurementGui):
    """ qudi's PulsedMeasurementGui with:

    - "Stop after" (Analysis tab, next to the elapsed time): a measurement started with this GUI's Start button stops
      itself after the given time and / or number of sweeps (whichever comes first; 0 = no limit).
    - "auto-save" (next to it): a measurement started with this GUI's Start button is saved like the Save button
      (save name of the toolbar) when it ends, by a limit or by Stop. Measurements started by other modules (e.g.
      the parameter sweep, the pulsed ODMR) are neither stopped nor saved by this GUI.
    - The save name field linked to the other BocquelLab GUIs (qudi.gui.bocquellab.shared_save_tag).
    - With ext_microwave_power_unit: 'gain' the "MW Power" field of the external microwave (Analysis tab) is an
      integer DAC gain field instead of dBm. Use 'gain' together with rfsoc_pulsed_microwave whose calibration
      module (rfsoc_microwave) has power_unit: 'gain': that module then takes every "power" as the gain itself.

    Example config for copy-paste:

    pulsed_gui_rfsoc:
        module.Class: 'bocquellab.pulsed.pulsed_maingui.BocquelLabPulsedMeasurementGui'
        options:
            ext_microwave_power_unit: 'gain'  # 'dBm' (default, as qudi's GUI) or 'gain'
        connect:
            pulsedmasterlogic: 'pulsed_master_logic_rfsoc'
    """

    _ext_mw_power_unit = ConfigOption(name='ext_microwave_power_unit', default='dBm',
                                      constructor=lambda x: str(x))
    _stop_after_minutes = StatusVar(name='stop_after_minutes', default=0.0)
    _stop_after_sweeps = StatusVar(name='stop_after_sweeps', default=0)
    _save_when_done = StatusVar(name='save_when_done', default=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._unlink_save_tag = None
        self._stop_minutes_spin = None
        self._stop_sweeps_spin = None
        self._save_when_done_checkbox = None
        self._limit_armed = False  # True while a measurement started here runs with a limit
        self._save_after_stop = False  # True while a measurement started here runs with auto-save
        self._seen_running = False

    def on_activate(self):
        super().on_activate()
        self._unlink_save_tag = link_save_tag(self._mw.save_tag_LineEdit)  # same tag as the other lab GUIs
        self._add_stop_after_widgets()

    def on_deactivate(self):
        if self._unlink_save_tag is not None:
            self._unlink_save_tag()
            self._unlink_save_tag = None
        if self._stop_minutes_spin is not None:
            self._stop_after_minutes = float(self._stop_minutes_spin.value())
            self._stop_after_sweeps = int(self._stop_sweeps_spin.value())
            self._save_when_done = bool(self._save_when_done_checkbox.isChecked())
        self._limit_armed = False
        self._save_after_stop = False
        super().on_deactivate()

    # ---------------------------------------------------------------- stop after time / sweeps
    def _add_stop_after_widgets(self):
        row = self._pa.findChild(QtWidgets.QHBoxLayout, 'horizontalLayout_2')  # elapsed time / sweeps row
        self._stop_minutes_spin = minutes = QtWidgets.QDoubleSpinBox()
        minutes.setRange(0, 100000)
        minutes.setDecimals(1)
        minutes.setSuffix(' min')
        minutes.setSpecialValueText('no time limit')
        minutes.setValue(float(self._stop_after_minutes))
        minutes.setToolTip('Stop a measurement started with Start after this time (0 = no time limit).')
        self._stop_sweeps_spin = sweeps = QtWidgets.QSpinBox()
        sweeps.setRange(0, 2_000_000_000)
        sweeps.setGroupSeparatorShown(True)
        sweeps.setSuffix(' sweeps')
        sweeps.setSpecialValueText('no sweep limit')
        sweeps.setValue(int(self._stop_after_sweeps))
        sweeps.setToolTip('Stop a measurement started with Start after this many sweeps (0 = no sweep limit). '
                          'With both limits set, the first one reached stops it.')
        self._save_when_done_checkbox = save = QtWidgets.QCheckBox('auto-save')
        save.setChecked(bool(self._save_when_done))
        save.setToolTip('Save the data (as the Save button, with the save name of the toolbar) when a measurement '
                        'started with Start ends: limit reached or Stop pressed.')
        widgets = (QtWidgets.QLabel('Stop after:'), minutes, QtWidgets.QLabel('or'), sweeps, save)
        if row is None:  # layout not found: put the fields in the toolbar instead
            for widget in widgets:
                self._mw.save_ToolBar.addWidget(widget)
            return
        for index, widget in enumerate(widgets):
            row.insertWidget(1 + index, widget)
        row.insertSpacing(1 + len(widgets), 20)

    def _limits(self):
        if self._stop_minutes_spin is None:
            return 0.0, 0
        return 60.0 * self._stop_minutes_spin.value(), int(self._stop_sweeps_spin.value())

    def measurement_run_stop_clicked(self, isChecked):
        if isChecked:
            seconds, sweeps = self._limits()
            self._limit_armed = seconds > 0 or sweeps > 0
            self._save_after_stop = self._save_when_done_checkbox is not None and \
                self._save_when_done_checkbox.isChecked()
            self._seen_running = False
        else:
            self._limit_armed = False
        super().measurement_run_stop_clicked(isChecked)

    def measurement_timer_updated(self, elapsed_time, elapsed_sweeps, timer_interval):
        super().measurement_timer_updated(elapsed_time, elapsed_sweeps, timer_interval)
        if not self._limit_armed or elapsed_time <= 0:
            return  # at elapsed time 0 the logic still reports the sweeps of the previous run
        seconds, sweeps = self._limits()
        reached = []
        if seconds > 0 and elapsed_time >= seconds:
            reached.append(f'{elapsed_time / 60:.1f} min')
        if sweeps > 0 and elapsed_sweeps >= sweeps:
            reached.append(f'{int(elapsed_sweeps)} sweeps')
        if not reached:
            return
        self._limit_armed = False
        self.log.info(f'Pulsed measurement: stop after limit reached ({", ".join(reached)})'
                      + ('; auto-save when stopped.' if self._save_after_stop else '.'))
        self.pulsedmasterlogic().toggle_pulsed_measurement(False)

    @QtCore.Slot(bool, bool)
    def measurement_status_updated(self, is_running, is_paused):
        super().measurement_status_updated(is_running, is_paused)
        if is_running:
            self._seen_running = True
            return
        self._limit_armed = False
        if self._save_after_stop:
            self._save_after_stop = False
            if self._seen_running:  # the logic has done its final analysis before reporting the stop
                self.log.info('Pulsed measurement ended: auto-save.')
                self.save_clicked()

    def _activate_analysis_ui(self):
        # Swap the field before qudi's code sets its range / value and connects its signals.
        if self._ext_mw_power_unit not in ('dBm', 'gain'):
            raise ValueError(f"ext_microwave_power_unit must be 'dBm' or 'gain', got {self._ext_mw_power_unit!r}.")
        if self._ext_mw_power_unit == 'gain':
            self._use_gain_spinbox()
        super()._activate_analysis_ui()

    def _use_gain_spinbox(self):
        old = self._pa.ext_control_mw_power_DoubleSpinBox
        new = _GainSpinBox()
        new.setRange(1, 32766)
        new.setValue(1)
        new.setMinimumSize(old.minimumSize())
        new.setMaximumSize(old.maximumSize())
        new.setSizePolicy(old.sizePolicy())
        layout = old.parentWidget().layout() if old.parentWidget() is not None else None
        if layout is not None:
            layout.replaceWidget(old, new)
        old.blockSignals(True)
        old.hide()
        old.deleteLater()
        self._pa.ext_control_mw_power_DoubleSpinBox = new
        self._pa.ext_control_mw_power_Label.setText('MW gain:')
