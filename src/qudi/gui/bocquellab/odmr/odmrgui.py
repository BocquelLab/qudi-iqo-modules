# -*- coding: utf-8 -*-
"""
BocquelLab extension of qudi's ODMR GUI (qudi.gui.odmr.odmrgui): the CW control dock also shows the
frequency, power and RF output state read back from the microwave source after each change made by
qudi (BocquelLabOdmrLogic.sigMicrowaveReadback). Each read-back value sits directly below its
setting; the RF output state is to the right of the four fields. A "Settle time" field in the
scan control dock (BocquelLabOdmrLogic.set_settle_time). With a microwave source in DAC units
(RFSoC with power_unit: 'gain') the two power fields are integer "gain" fields. A "Plot" choice in
the scan control dock shows the averaged signal as measured or as contrast, 100 * (signal / reference
- 1) %, with the reference = offset of the fit of that channel and range, or without a fit the median of
the highest 20 % of the points (the matrix plot keeps the raw signal). The fit dock lists the contrast
of each fitted line (amplitude / offset, BocquelLabOdmrLogic). Default view: control docks stacked on the
left, plots on the right. An "auto-save" box next to the save name saves the data (as the Save button)
whenever a scan started with this GUI ends (runtime reached or Stop). Everything else is inherited unchanged.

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

__all__ = ['BocquelLabOdmrGui']

import numpy as np
from PySide6 import QtCore, QtWidgets

from qudi.core.statusvariable import StatusVar
from qudi.util.units import ScaledFloat
from qudi.util.widgets.scientific_spinbox import ScienDSpinBox
import qudi.gui.odmr.odmrgui as _qudi_odmrgui
from qudi.gui.bocquellab.shared_save_tag import link_save_tag
from qudi.gui.odmr.odmrgui import OdmrGui
from qudi.gui.odmr.odmr_control_dockwidget import OdmrCwControlDockWidget

# Tooltips of qudi's ODMR fields, keyed by the text of their label (label and field get the tooltip)
_PARAMETER_TOOLTIPS = {
    'Power:': 'Microwave power during the frequency scan (dBm, or DAC gain for the RFSoC with\n'
              'power_unit: gain). Applied when the scan starts.',
    'Start': 'First frequency of this range.',
    'Stop': 'Last frequency of this range (included).',
    'Points': 'Number of frequencies in this range, evenly spaced from Start to Stop.\n'
              'Step = (Stop - Start) / (Points - 1). Several ranges (Add Range) are scanned one\n'
              'after the other in each sweep and shown separately (Range Index).',
    'Runtime:': 'Total measurement time. The scan stops by itself after the sweep that passes\n'
                'this time (a sweep in progress is finished). Resume continues the same data.',
    'Scans to Average:': 'Sweeps averaged into the signal plot and the fit:\n'
                         '0 = all sweeps since the start (normal use);\n'
                         'N > 0 = only the N most recent sweeps (moving average, to follow drifts).\n'
                         'Every sweep is still recorded in the matrix and saved.',
    'Data Channel:': 'Counter channel shown in the plots and used by the fit (e.g. pfi0 = APD 1).',
    'Range Index:': 'Frequency range shown in the plots and used by the fit (0 = first range).',
    'Data Rate:': 'Frequency points per second of measuring time: the counting time per point is\n'
                  '1 / data rate (e.g. 200 Hz = 5 ms per point). Each point also costs the settle time\n'
                  'and the frequency step (RFSoC about 1 ms, SG384 a few ms), which are not included.',
    'Oversampling Factor:': 'Each frequency is measured N times in a row and the N values are averaged\n'
                            '(same total counting time per point, split into N gates of 1 / (rate x N)).\n'
                            'With the stepped NI counter every gate also costs a settle time: keep 1.',
    'Resulting Sample Rate:': 'Data rate x oversampling factor: gates per second of the counter.',
    'Max. Displayed Number of Scans:': 'Number of most recent sweeps shown in the matrix plot (display only).',
    'Settle time:': None,  # has its own tooltip
}

_READBACK_TOOLTIP = ('Read back from the microwave source after the last change made by qudi.\n'
                     'Changes made on the generator front panel appear at the next read-back.')


class _CwControlDockWidget(OdmrCwControlDockWidget):
    """ qudi's CW control dock without an error at start-up: the original emits its "parameters
    changed" signal while it is still being built when 0 dBm is outside the power range of the
    microwave source (e.g. the RFSoC with a low gain limit), before the frequency field exists.
    """

    @QtCore.Slot()
    def _cw_parameters_changed_cb(self):
        if hasattr(self, 'cw_frequency_spinbox'):
            super()._cw_parameters_changed_cb()


class _GainSpinBox(QtWidgets.QSpinBox):
    """ Integer power field in DAC gain units, a drop-in for qudi's ScienDSpinBox power fields (takes
    floats in setValue / setRange; valueChanged only on Enter, arrows or leaving the field).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setKeyboardTracking(False)
        self.setPrefix('gain ')
        self.setSingleStep(100)
        self.setToolTip('Generator gain in DAC units (full scale 32766), limited by max_gain.')

    def setValue(self, value):
        super().setValue(int(round(float(value))))

    def setRange(self, minimum, maximum):
        super().setRange(int(round(float(minimum))), int(round(float(maximum))))


class BocquelLabOdmrGui(OdmrGui):
    """ qudi's OdmrGui with the microwave read-back in the CW control dock (needs
    BocquelLabOdmrLogic; with qudi's original OdmrLogic the read-back fields stay empty).

    Example config for copy-paste:

    odmr_gui:
        module.Class: 'bocquellab.odmr.odmrgui.BocquelLabOdmrGui'
        connect:
            odmr_logic: 'odmr_logic'
    """

    # Bump when the default layout changes: a window layout saved by an older version is then
    # replaced once by the new default view (afterwards qudi keeps restoring the user's layout).
    _DEFAULT_LAYOUT_VERSION = 1
    _layout_version = StatusVar(name='default_layout_version', default=0)
    _plot_mode = StatusVar(name='plot_mode', default='signal')  # 'signal' or 'contrast'
    _auto_save = StatusVar(name='auto_save', default=False)

    sigSettleTimeChanged = QtCore.Signal(float)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._readback_power_label = None
        self._readback_frequency_label = None
        self._readback_rf_label = None
        self._settle_time_spinbox = None
        self._applied_settle_time = None  # last value confirmed by the logic
        self._power_unit = 'dBm'
        self._plot_mode_combobox = None
        self._unlink_save_tag = None
        self._auto_save_checkbox = None
        self._auto_save_armed = False  # a scan started with this GUI is starting / running
        self._auto_save_seen_running = False

    def on_activate(self):
        # qudi's OdmrGui builds its docks in on_activate: let it take the corrected CW dock (see above)
        original = _qudi_odmrgui.OdmrCwControlDockWidget
        _qudi_odmrgui.OdmrCwControlDockWidget = _CwControlDockWidget
        try:
            super().on_activate()  # ends with show(), which restores the saved window layout
        finally:
            _qudi_odmrgui.OdmrCwControlDockWidget = original
        self._power_unit = str(getattr(self._odmr_logic(), 'power_unit', 'dBm'))
        if self._power_unit == 'gain':
            self._use_gain_spinboxes()
        self._add_readback_to_cw_dock()
        self._add_settle_time_to_scan_dock()
        self._add_plot_mode_to_scan_dock()
        self._add_parameter_tooltips()
        self._unlink_save_tag = link_save_tag(self._mw.save_nametag_lineedit)  # same tag as the other lab GUIs
        self._add_auto_save_checkbox()
        if self._layout_version != self._DEFAULT_LAYOUT_VERSION:
            self.restore_default_view()
            self._layout_version = self._DEFAULT_LAYOUT_VERSION
        logic = self._odmr_logic()
        if hasattr(logic, 'sigMicrowaveReadback'):
            logic.sigMicrowaveReadback.connect(self._update_microwave_readback,
                                               QtCore.Qt.ConnectionType.QueuedConnection)
            readback = logic.last_microwave_readback
            if readback is not None:
                self._update_microwave_readback(readback)
        else:
            self.log.warning('Connected ODMR logic has no microwave read-back '
                             '(use bocquellab.odmr_logic.BocquelLabOdmrLogic).')

    def on_deactivate(self):
        logic = self._odmr_logic()
        for signal, slot in (('sigMicrowaveReadback', self._update_microwave_readback),
                             ('sigSettleTimeUpdated', self._update_settle_time),
                             ('sigScanStateUpdated', self._settle_time_scan_state)):
            if hasattr(logic, signal):
                try:
                    getattr(logic, signal).disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        try:
            self.sigSettleTimeChanged.disconnect()
        except (RuntimeError, TypeError):
            pass
        if self._unlink_save_tag is not None:
            self._unlink_save_tag()
            self._unlink_save_tag = None
        if self._auto_save_checkbox is not None:
            self._auto_save = bool(self._auto_save_checkbox.isChecked())
        self._auto_save_armed = False
        super().on_deactivate()

    # ---------------------------------------------------------------- auto-save
    def _add_auto_save_checkbox(self) -> None:
        checkbox = QtWidgets.QCheckBox('auto-save')
        checkbox.setChecked(bool(self._auto_save))
        checkbox.setToolTip('Save the data (as the Save button, with this save name) whenever a scan started\n'
                            'with this GUI ends: runtime reached or Stop pressed. Scans started by other\n'
                            'modules (e.g. the parameter sweep) are not saved by this GUI.')
        toolbar = self._mw.save_nametag_lineedit.parentWidget()
        if isinstance(toolbar, QtWidgets.QToolBar):
            actions = toolbar.actions()
            line_edit_action = next((a for a in actions if toolbar.widgetForAction(a) is self._mw.save_nametag_lineedit),
                                    None)
            index = actions.index(line_edit_action) if line_edit_action in actions else -1
            before = actions[index + 1] if 0 <= index < len(actions) - 1 else None
            if before is not None:
                toolbar.insertWidget(before, checkbox)
            else:
                toolbar.addWidget(checkbox)
        else:
            self._scan_control_dockwidget.runtime_spinbox.parentWidget().layout().addWidget(checkbox)
        self._auto_save_checkbox = checkbox

    def _arm_auto_save(self) -> None:
        self._auto_save_armed = self._auto_save_checkbox is not None and self._auto_save_checkbox.isChecked()
        self._auto_save_seen_running = False

    @QtCore.Slot(bool)
    def _update_scan_state(self, running=None):
        super()._update_scan_state(running)
        if not self._auto_save_armed or running is None:
            return
        if running:
            self._auto_save_seen_running = True
        elif self._auto_save_seen_running:  # the scan ended: the logic holds its final data
            self._auto_save_armed = False
            self._auto_save_seen_running = False
            self.log.info('ODMR scan ended: auto-save.')
            self.save_data()
        else:
            self._auto_save_armed = False  # the scan did not start: nothing to save

    def _add_parameter_tooltips(self) -> None:
        """ Tooltips explaining every scan parameter, on the label and on the field next to it. """
        for root in (self._scan_control_dockwidget, self._odmr_settings_dialog):
            for label in root.findChildren(QtWidgets.QLabel):
                tooltip = _PARAMETER_TOOLTIPS.get(label.text())
                if not tooltip:
                    continue
                label.setToolTip(tooltip)
                parent = label.parentWidget()
                layout = parent.layout() if parent is not None else None
                index = layout.indexOf(label) if layout is not None else -1
                if isinstance(layout, QtWidgets.QGridLayout) and index >= 0:
                    row, column, _, _ = layout.getItemPosition(index)
                    item = layout.itemAtPosition(row, column + 1)
                    if item is not None and item.widget() is not None:
                        item.widget().setToolTip(tooltip)
        dock = self._scan_control_dockwidget
        for widget, key in ((dock.runtime_spinbox, 'Runtime:'), (dock.average_scans_spinbox, 'Scans to Average:'),
                            (dock.scan_power_spinbox, 'Power:')):
            widget.setToolTip(_PARAMETER_TOOLTIPS[key])
        dialog = self._odmr_settings_dialog
        for widget, key in ((dialog.data_rate_spinbox, 'Data Rate:'),
                            (dialog.oversampling_spinbox, 'Oversampling Factor:'),
                            (dialog.max_scans_shown_spinbox, 'Max. Displayed Number of Scans:')):
            widget.setToolTip(_PARAMETER_TOOLTIPS[key])

    # ---------------------------------------------------------------- signal / contrast plot
    def _add_plot_mode_to_scan_dock(self) -> None:
        grid = self._scan_control_dockwidget.runtime_spinbox.parentWidget().layout()
        label = QtWidgets.QLabel('Plot:')
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        combobox = QtWidgets.QComboBox()
        combobox.addItem('Signal', 'signal')
        combobox.addItem('Contrast (%)', 'contrast')
        tooltip = ('Signal: averaged signal as measured.\n'
                   'Contrast: 100 * (signal / reference - 1) %. Reference = offset of the fit of this channel\n'
                   'and range, without a fit the median of the highest 20 % of the points.\n'
                   'The matrix plot always shows the raw signal.')
        for widget in (label, combobox):
            widget.setToolTip(tooltip)
        index = combobox.findData(self._plot_mode)
        combobox.setCurrentIndex(max(0, index))
        self._plot_mode = combobox.currentData()
        row = grid.rowCount()
        grid.addWidget(label, row, 0)
        grid.addWidget(combobox, row, 1)
        self._plot_mode_combobox = combobox
        combobox.currentIndexChanged.connect(self._plot_mode_changed)
        self._plot_mode_changed()

    @QtCore.Slot()
    def _plot_mode_changed(self) -> None:
        self._plot_mode = self._plot_mode_combobox.currentData()
        self._data_selection_changed()

    def _contrast_reference(self, channel, range_index, signal):
        """ Fit offset of this channel / range if there is a fit with an offset, else the median of the
        highest 20 % of the finite points; None if there is nothing usable.
        """
        try:
            fit = self._odmr_logic().fit_results[channel][range_index]
        except (KeyError, IndexError, TypeError):
            fit = None
        if fit is not None and 'offset' in fit[1].params:
            offset = float(fit[1].params['offset'].value)
            if np.isfinite(offset) and offset != 0:
                return offset
        values = np.asarray(signal, dtype=float)
        values = values[np.isfinite(values)]
        if values.size == 0:
            return None
        top = values[values >= np.percentile(values, 80)]
        reference = float(np.median(top))
        return reference if reference != 0 else None

    def _show_contrast(self) -> bool:
        return self._plot_mode_combobox is not None and self._plot_mode == 'contrast'

    def _set_signal_axis_label(self, channel) -> None:
        plot = self._plot_widget._plot_widget
        if self._show_contrast():
            plot.setLabel('left', text=f'{channel} contrast', units='%')
        else:
            unit = self._odmr_logic().data_constraints.channel_units[channel]
            plot.setLabel('left', text=channel, units=unit)

    def _data_selection_changed(self, channel=None, range_index=None):
        super()._data_selection_changed(channel, range_index)
        self._set_signal_axis_label(self._scan_control_dockwidget.selected_channel)

    def _update_scan_data(self):
        try:
            super()._update_scan_data()
            if not self._show_contrast():
                return
            range_index = self._scan_control_dockwidget.selected_range
            channel = self._scan_control_dockwidget.selected_channel
            logic = self._odmr_logic()
            frequency = logic.frequency_data[range_index]
            signal = logic.signal_data[channel][range_index]
        except (KeyError, IndexError, TypeError):
            return  # the logic is rebuilding its data (scan start): the next update draws it
        reference = self._contrast_reference(channel, range_index, signal)
        if reference is None:
            self._plot_widget.set_signal_data(None, None)
        else:
            self._plot_widget.set_signal_data(frequency, 100 * (np.asarray(signal) / reference - 1))

    def _update_fit_result(self, fit_cfg_result, channel, range_index):
        super()._update_fit_result(fit_cfg_result, channel, range_index)
        if not self._show_contrast() or channel != self._scan_control_dockwidget.selected_channel \
                or range_index != self._scan_control_dockwidget.selected_range:
            return
        self._update_scan_data()  # the reference changes with the fit
        if fit_cfg_result is not None:
            try:
                signal = self._odmr_logic().signal_data[channel][range_index]
            except (KeyError, IndexError, TypeError):
                return
            reference = self._contrast_reference(channel, range_index, signal)
            x, y = fit_cfg_result[1].high_res_best_fit
            if reference is not None:
                self._plot_widget.set_fit_data(x, 100 * (np.asarray(y) / reference - 1))

    def _use_gain_spinboxes(self) -> None:
        """ Replace the CW and scan power fields (dBm, ScienDSpinBox) by integer gain fields. The CW field
        is placed in the grid by _add_readback_to_cw_dock afterwards.
        """
        cw_dock = self._cw_control_dockwidget
        scan_dock = self._scan_control_dockwidget
        constraints = self._odmr_logic().microwave_constraints
        for dock, name, callback in ((cw_dock, 'cw_power_spinbox', cw_dock._cw_parameters_changed_cb),
                                     (scan_dock, 'scan_power_spinbox', scan_dock._scan_power_cb)):
            old = getattr(dock, name)
            new = _GainSpinBox()
            new.setRange(*constraints.power_limits)
            new.setValue(old.value())
            new.setMinimumWidth(old.minimumWidth())
            new.setSizePolicy(old.sizePolicy())
            new.setEnabled(old.isEnabled())
            parent_layout = old.parentWidget().layout() if old.parentWidget() is not None else None
            if parent_layout is not None:
                parent_layout.replaceWidget(old, new)
            old.blockSignals(True)
            old.hide()
            old.deleteLater()
            setattr(dock, name, new)
            new.valueChanged.connect(callback)

    def _add_settle_time_to_scan_dock(self) -> None:
        """ "Settle time" row in the Runtime Parameters box of the scan control dock. Hidden if the
        logic or its data scanner has no settle time.
        """
        logic = self._odmr_logic()
        settle_time = getattr(logic, 'settle_time', None)
        if settle_time is None:
            return
        grid = self._scan_control_dockwidget.runtime_spinbox.parentWidget().layout()
        label = QtWidgets.QLabel('Settle time:')
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        spinbox = ScienDSpinBox()
        spinbox.setSuffix('s')
        spinbox.setRange(0.0, 1.0)
        spinbox.setDecimals(3)
        spinbox.setMinimumWidth(self._scan_control_dockwidget.runtime_spinbox.minimumWidth())
        tooltip = ('Wait after each frequency step before counting.\n'
                   'SG384 spec: frequency settles to within 1 ppm in < 8 ms.\n'
                   'Shorter = faster sweeps; too short may broaden or shift the ODMR lines.')
        for widget in (label, spinbox):
            widget.setToolTip(tooltip)
        spinbox.setValue(settle_time)
        self._applied_settle_time = float(settle_time)
        row = grid.rowCount()
        grid.addWidget(label, row, 0)
        grid.addWidget(spinbox, row, 1)
        self._settle_time_spinbox = spinbox

        spinbox.editingFinished.connect(self._settle_time_edited)
        self.sigSettleTimeChanged.connect(logic.set_settle_time, QtCore.Qt.ConnectionType.QueuedConnection)
        logic.sigSettleTimeUpdated.connect(self._update_settle_time, QtCore.Qt.ConnectionType.QueuedConnection)
        logic.sigScanStateUpdated.connect(self._settle_time_scan_state, QtCore.Qt.ConnectionType.QueuedConnection)
        spinbox.setEnabled(logic.module_state() == 'idle')

    @QtCore.Slot(bool)
    def run_stop_odmr(self, is_checked):
        if is_checked:
            self._settle_time_edited()  # apply a typed but not yet confirmed value before the start
            self._arm_auto_save()
        super().run_stop_odmr(is_checked)

    @QtCore.Slot()
    def resume_odmr(self):
        self._settle_time_edited()
        self._arm_auto_save()
        super().resume_odmr()

    @QtCore.Slot()
    def _settle_time_edited(self) -> None:
        # editingFinished also fires when the field loses focus, e.g. when it is disabled at scan
        # start while the cursor is still in it: only send real changes, never from a locked field.
        spinbox = self._settle_time_spinbox
        if spinbox is None or not spinbox.isEnabled():
            return
        value = float(spinbox.value())
        if self._applied_settle_time is not None and abs(value - self._applied_settle_time) < 1e-9:
            return
        self.sigSettleTimeChanged.emit(value)

    @QtCore.Slot(object)
    def _update_settle_time(self, seconds) -> None:
        if self._settle_time_spinbox is not None and seconds is not None:
            self._applied_settle_time = float(seconds)
            self._settle_time_spinbox.blockSignals(True)
            self._settle_time_spinbox.setValue(seconds)
            self._settle_time_spinbox.blockSignals(False)

    @QtCore.Slot(bool)
    def _settle_time_scan_state(self, running: bool) -> None:
        spinbox = self._settle_time_spinbox
        if spinbox is not None:
            spinbox.setEnabled(not running)
            if running and self._applied_settle_time is not None:
                self._update_settle_time(self._applied_settle_time)  # always show the value in use

    def _add_readback_to_cw_dock(self) -> None:
        """ Rebuild the CW dock as a grid, re-using qudi's two spinboxes:

            CW Power:      [spinbox]   CW Frequency:      [spinbox]  | RF output
            Current power:  value      Current frequency:  value     |    ON
        """
        dock = self._cw_control_dockwidget
        power_spinbox = dock.cw_power_spinbox
        frequency_spinbox = dock.cw_frequency_spinbox

        def caption(text: str) -> QtWidgets.QLabel:
            label = QtWidgets.QLabel(text)
            label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            return label

        def value_label() -> QtWidgets.QLabel:
            label = QtWidgets.QLabel('-')
            label.setToolTip(_READBACK_TOOLTIP)
            label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            font = label.font()
            font.setBold(True)
            label.setFont(font)
            return label

        self._readback_power_label = value_label()
        self._readback_frequency_label = value_label()
        self._readback_rf_label = value_label()
        self._readback_rf_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        font = self._readback_rf_label.font()
        font.setPointSize(font.pointSize() + 4)
        self._readback_rf_label.setFont(font)
        rf_caption = QtWidgets.QLabel('RF output')
        rf_caption.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        rf_caption.setToolTip(_READBACK_TOOLTIP)

        widget = QtWidgets.QWidget()
        layout = QtWidgets.QGridLayout()
        layout.setContentsMargins(1, 1, 1, 1)
        widget.setLayout(layout)
        layout.addWidget(caption('CW Power:'), 0, 0)
        layout.addWidget(power_spinbox, 0, 1)  # re-parented from qudi's dock widget
        layout.addWidget(caption('CW Frequency:'), 0, 2)
        layout.addWidget(frequency_spinbox, 0, 3)
        layout.addWidget(caption('Current power:'), 1, 0)
        layout.addWidget(self._readback_power_label, 1, 1)
        layout.addWidget(caption('Current frequency:'), 1, 2)
        layout.addWidget(self._readback_frequency_label, 1, 3)
        separator = QtWidgets.QFrame()
        separator.setFrameShape(QtWidgets.QFrame.Shape.VLine)
        separator.setFrameShadow(QtWidgets.QFrame.Shadow.Sunken)
        layout.addWidget(separator, 0, 4, 2, 1)
        layout.addWidget(rf_caption, 0, 5)
        layout.addWidget(self._readback_rf_label, 1, 5)
        layout.setColumnStretch(1, 1)
        layout.setColumnStretch(3, 1)
        widget.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        old_widget = dock.widget()
        dock.setWidget(widget)
        if old_widget is not None:
            old_widget.deleteLater()  # empty now: its two spinboxes moved to the new grid

    @QtCore.Slot()
    def restore_default_view(self):
        """ Default layout: CW control, scan control and fit stacked top to bottom on the left,
        the plots fill the right side (central widget).
        """
        super().restore_default_view()  # floating state, CW dock visibility and menu check state
        docks = (self._cw_control_dockwidget, self._scan_control_dockwidget, self._fit_dockwidget)
        for dock in docks:
            dock.setFloating(False)
            self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.LeftDockWidgetArea, dock)
        self._mw.splitDockWidget(docks[0], docks[1], QtCore.Qt.Orientation.Vertical)
        self._mw.splitDockWidget(docks[1], docks[2], QtCore.Qt.Orientation.Vertical)

    @QtCore.Slot(dict)
    def _update_microwave_readback(self, readback: dict) -> None:
        frequency = readback.get('frequency')
        power = readback.get('power')
        rf_on = readback.get('rf_on')
        if power is None:
            self._readback_power_label.setText('?')
        elif self._power_unit == 'gain':
            self._readback_power_label.setText(f'gain {power:.0f}')
        else:
            self._readback_power_label.setText(f'{power:.2f} {self._power_unit}')
        self._readback_frequency_label.setText(
            '?' if frequency is None else f'{ScaledFloat(frequency):.6r}Hz'
        )
        if rf_on is None:
            self._readback_rf_label.setText('?')
            self._readback_rf_label.setStyleSheet('')
        else:
            text = 'ON' if rf_on else 'OFF'
            if not readback.get('rf_state_from_device', False):
                text += '*'
                self._readback_rf_label.setToolTip(_READBACK_TOOLTIP + '\n* qudi state, not read from the device.')
            self._readback_rf_label.setText(text)
            self._readback_rf_label.setStyleSheet('color: #ff5555;' if rf_on else '')
