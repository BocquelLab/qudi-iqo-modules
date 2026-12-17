# -*- coding: utf-8 -*-

"""
BocquelLab copy of qudi's laser GUI (qudi.gui.laser.laser_gui): no power / current sliders, measured power
and current shown as labelled text, setpoint boxes refreshed after a control-mode change, and with
bocquellab.laser_logic.BocquelLabLaserLogic a "Run Mode" box (constant / digital modulation, ON power).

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

import os
from PySide6 import QtCore, QtWidgets, QtGui
from importlib import resources
import qudi.artwork.icons

from qudi.core.connector import Connector
from qudi.util.colordefs import QudiPalettePale as palette
from qudi.core.module import GuiBase
from qudi.interface.simple_laser_interface import ControlMode, ShutterState, LaserState
from qudi.util.paths import get_artwork_dir

from qudi.logic.laser_logic import LaserLogic

from qudi.gui.laser.laser_plot_dockwidgets import LaserOutputDockWidget, LaserTemperatureDockWidget
from .laser_control_dockwidget import BocquelLabLaserControlDockWidget


class LaserMainWindow(QtWidgets.QMainWindow):
    """ The main window for the LaserGui """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('qudi: Laser (BocquelLab)')

        # Create extra info dialog
        self.extra_info_dialog = QtWidgets.QDialog(self, QtCore.Qt.WindowType.Dialog)
        self.extra_info_dialog.setWindowTitle('Laser Info')
        self.extra_info_label = QtWidgets.QLabel()
        self.extra_info_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        extra_info_button_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        extra_info_button_box.setCenterButtons(True)
        extra_info_button_box.accepted.connect(self.extra_info_dialog.accept)
        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(self.extra_info_label)
        layout.addWidget(extra_info_button_box)
        self.extra_info_dialog.setLayout(layout)
        layout.setSizeConstraint(layout.SizeConstraint.SetFixedSize)

        # create menu bar and actions
        menu_bar = QtWidgets.QMenuBar(self)
        self.setMenuBar(menu_bar)

        menu = menu_bar.addMenu('File')
        self.action_close = QtGui.QAction('Close')
        path = os.path.join(get_artwork_dir(), 'icons', 'application-exit')
        self.action_close.setIcon(QtGui.QIcon(path))
        self.action_close.triggered.connect(self.close)
        menu.addAction(self.action_close)

        menu = menu_bar.addMenu('View')
        self.action_view_controls = QtGui.QAction('Show Controls')
        self.action_view_controls.setCheckable(True)
        self.action_view_controls.setChecked(True)
        menu.addAction(self.action_view_controls)
        self.action_view_output_graph = QtGui.QAction('Show Output Graph')
        self.action_view_output_graph.setCheckable(True)
        self.action_view_output_graph.setChecked(True)
        menu.addAction(self.action_view_output_graph)
        self.action_view_temperature_graph = QtGui.QAction('Show Temperature Graph')
        self.action_view_temperature_graph.setCheckable(True)
        self.action_view_temperature_graph.setChecked(True)
        menu.addAction(self.action_view_temperature_graph)
        menu.addSeparator()
        self.action_view_default = QtGui.QAction('Restore Default')
        menu.addAction(self.action_view_default)

        # Create status bar
        status_bar = QtWidgets.QStatusBar(self)
        status_bar.setStyleSheet('QStatusBar::item { border: 0px}')
        self.setStatusBar(status_bar)
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QGridLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setColumnStretch(1, 1)
        widget.setLayout(layout)
        font = QtGui.QFont()
        font.setBold(True)
        font.setPointSize(12)
        label = QtWidgets.QLabel('Laser:')
        label.setFont(font)
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(label, 0, 0)
        self.shutter_label = QtWidgets.QLabel('Shutter:')
        self.shutter_label.setFont(font)
        self.shutter_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.shutter_label, 1, 0)
        self.laser_status_label = QtWidgets.QLabel('???')
        self.laser_status_label.setFont(font)
        layout.addWidget(self.laser_status_label, 0, 1)
        self.shutter_status_label = QtWidgets.QLabel('???')
        self.shutter_status_label.setFont(font)
        layout.addWidget(self.shutter_status_label, 1, 1)
        status_bar.addPermanentWidget(widget, 1)

    def set_laser_state(self, state):
        if state == LaserState.ON:
            text = 'RUNNING'
        elif state == LaserState.OFF:
            text = 'OFF'
        elif state == LaserState.LOCKED:
            text = 'INTERLOCKED'
        else:
            text = '???'
        self.laser_status_label.setText(text)

    def set_shutter_state(self, state):
        if state == ShutterState.OPEN:
            text = 'OPEN'
        elif state == ShutterState.CLOSED:
            text = 'CLOSED'
        elif state == ShutterState.NO_SHUTTER:
            text = 'no shutter'
        else:
            text = '???'
        self.shutter_status_label.setText(text)
        if state == ShutterState.NO_SHUTTER:
            if self.shutter_label.isVisible():
                self.shutter_label.hide()
                self.shutter_status_label.hide()
        elif not self.shutter_label.isVisible():
            self.shutter_label.show()
            self.shutter_status_label.show()


class BocquelLabLaserGui(GuiBase):
    """ BocquelLab laser GUI: qudi's LaserGui without sliders, with visible measured power and current.

    Example config for copy-paste:

    laser_gui:
        module.Class: 'bocquellab.laser.laser_gui.BocquelLabLaserGui'
        connect:
            laser_logic: laser_logic
    """

    # declare connectors
    _laser_logic = Connector(name='laser_logic', interface=LaserLogic)

    sigLaserToggled = QtCore.Signal(bool)
    sigShutterToggled = QtCore.Signal(bool)
    sigControlModeChanged = QtCore.Signal(object)
    sigPowerChanged = QtCore.Signal(float, object)
    sigCurrentChanged = QtCore.Signal(float, object)
    sigDigitalModulation = QtCore.Signal(object)  # ON power in W
    sigConstantMode = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._has_modulation = False
        self._mw = None
        self.control_dock_widget = None
        self.output_graph_dock_widget = None
        self.temperature_graph_dock_widget = None

    def on_activate(self):
        """ Definition and initialisation of the GUI plus staring the measurement.
        """
        logic = self._laser_logic()

        # create main window
        self._mw = LaserMainWindow()
        self._mw.setDockNestingEnabled(True)
        # set up dock widgets
        self.control_dock_widget = BocquelLabLaserControlDockWidget()
        self.control_dock_widget.setFeatures(
            QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.control_dock_widget.setAllowedAreas(QtCore.Qt.DockWidgetArea.AllDockWidgetAreas)
        self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.LeftDockWidgetArea, self.control_dock_widget)
        self.control_dock_widget.visibilityChanged.connect(self._mw.action_view_controls.setChecked)
        self._mw.action_view_controls.triggered[bool].connect(self.control_dock_widget.setVisible)
        self.control_dock_widget.power_setpoint_spinbox.setRange(*logic.power_range)
        self.control_dock_widget.current_setpoint_spinbox.setRange(*logic.current_range)
        self.control_dock_widget.set_current_unit(logic.current_unit)
        self.control_dock_widget.polling_button.toggled.connect(self.polling_button_toggled)

        self.output_graph_dock_widget = LaserOutputDockWidget()
        self.output_graph_dock_widget.setAllowedAreas(QtCore.Qt.DockWidgetArea.AllDockWidgetAreas)
        self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea, self.output_graph_dock_widget)
        self.output_graph_dock_widget.visibilityChanged.connect(
            self._mw.action_view_output_graph.setChecked
        )
        self._mw.action_view_output_graph.triggered[bool].connect(
            self.output_graph_dock_widget.setVisible
        )
        self.output_graph_dock_widget.plot_widget.setLabel('right',
                                                           'Current',
                                                           units=logic.current_unit,
                                                           color=palette.c3.name())

        self.temperature_graph_dock_widget = LaserTemperatureDockWidget(
            curve_names=tuple(logic.temperatures)
        )
        self.temperature_graph_dock_widget.setAllowedAreas(QtCore.Qt.DockWidgetArea.AllDockWidgetAreas)
        self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea, self.temperature_graph_dock_widget)
        self.temperature_graph_dock_widget.visibilityChanged.connect(
            self._mw.action_view_temperature_graph.setChecked
        )
        self._mw.action_view_temperature_graph.triggered[bool].connect(
            self.temperature_graph_dock_widget.setVisible
        )

        self.restore_default_view()

        # Initialize data from logic
        self._mw.extra_info_label.setText(logic.extra_info)
        self._shutter_state_updated(logic.shutter_state)
        self._laser_state_updated(logic.laser_state)
        self._control_mode_updated(logic.control_mode)
        self._current_setpoint_updated(logic.current_setpoint, None)
        self._power_setpoint_updated(logic.power_setpoint, None)
        self._data_updated(logic.data)

        # connect control dockwidget signals
        self.control_dock_widget.laser_button.clicked[bool].connect(self._laser_clicked)
        self.control_dock_widget.shutter_button.clicked[bool].connect(self._shutter_clicked)
        self.control_dock_widget.sigControlModeChanged.connect(self._control_mode_clicked)
        self.control_dock_widget.power_setpoint_spinbox.editingFinished.connect(
            self._power_setpoint_edited
        )
        self.control_dock_widget.current_setpoint_spinbox.editingFinished.connect(
            self._current_setpoint_edited
        )

        # connect remaining main window actions
        self._mw.action_view_default.triggered.connect(self.restore_default_view)

        # connect external signals to logic
        self.sigLaserToggled.connect(logic.set_laser_state)
        self.sigShutterToggled.connect(logic.set_shutter_state)
        self.sigCurrentChanged.connect(logic.set_current)
        self.sigPowerChanged.connect(logic.set_power)
        self.sigControlModeChanged.connect(logic.set_control_mode)

        # connect update signals from logic
        logic.sigPowerSetpointChanged.connect(
            self._power_setpoint_updated, QtCore.Qt.ConnectionType.QueuedConnection
        )
        logic.sigCurrentSetpointChanged.connect(
            self._current_setpoint_updated, QtCore.Qt.ConnectionType.QueuedConnection
        )
        logic.sigControlModeChanged.connect(self._control_mode_updated, QtCore.Qt.ConnectionType.QueuedConnection)
        logic.sigLaserStateChanged.connect(self._laser_state_updated, QtCore.Qt.ConnectionType.QueuedConnection)
        logic.sigShutterStateChanged.connect(
            self._shutter_state_updated, QtCore.Qt.ConnectionType.QueuedConnection
        )
        logic.sigDataChanged.connect(self._data_updated, QtCore.Qt.ConnectionType.QueuedConnection)
        logic.sigPollingStatusChanged.connect(self.polling_toggled, QtCore.Qt.ConnectionType.QueuedConnection)

        # Run mode (BocquelLabLaserLogic with a laser that has a digital modulation input)
        self._has_modulation = bool(getattr(logic, 'has_modulation', False))
        if self._has_modulation:
            dock = self.control_dock_widget
            dock.modulation_power_spinbox.setRange(*logic.power_range)
            dock.run_mode_group_box.setVisible(True)
            self._modulation_updated(logic.modulation_settings)
            dock.sigRunModeChanged.connect(self._run_mode_clicked)
            dock.modulation_power_spinbox.editingFinished.connect(self._modulation_power_edited)
            self.sigDigitalModulation.connect(logic.set_digital_modulation)
            self.sigConstantMode.connect(logic.set_constant_power_mode)
            logic.sigModulationChanged.connect(self._modulation_updated, QtCore.Qt.ConnectionType.QueuedConnection)

        logic._initialize_data()
        logic.start_query_loop()

        self.show()

    def on_deactivate(self):
        """ Deactivate the module properly.
        """
        self._mw.close()
        self.output_graph_dock_widget.visibilityChanged.disconnect()
        self._mw.action_view_output_graph.triggered[bool].disconnect()
        self.temperature_graph_dock_widget.visibilityChanged.disconnect()
        self._mw.action_view_temperature_graph.triggered[bool].disconnect()

        # disconnect all signals
        logic = self._laser_logic()
        logic.sigPowerSetpointChanged.disconnect(self._power_setpoint_updated)
        logic.sigCurrentSetpointChanged.disconnect(self._current_setpoint_updated)
        logic.sigControlModeChanged.disconnect(self._control_mode_updated)
        logic.sigLaserStateChanged.disconnect(self._laser_state_updated)
        logic.sigShutterStateChanged.disconnect(self._shutter_state_updated)
        logic.sigDataChanged.disconnect(self._data_updated)
        logic.sigPollingStatusChanged.disconnect(self.polling_toggled)

        self.control_dock_widget.visibilityChanged.disconnect()
        self._mw.action_view_controls.triggered.disconnect()
        self.control_dock_widget.laser_button.clicked[bool].disconnect()
        self.control_dock_widget.shutter_button.clicked[bool].disconnect()
        self.control_dock_widget.sigControlModeChanged.disconnect()
        self.control_dock_widget.power_setpoint_spinbox.editingFinished.disconnect()
        self.control_dock_widget.current_setpoint_spinbox.editingFinished.disconnect()
        self._mw.action_view_default.triggered.disconnect()
        self.sigLaserToggled.disconnect()
        self.sigShutterToggled.disconnect()
        self.sigCurrentChanged.disconnect()
        self.sigPowerChanged.disconnect()
        self.sigControlModeChanged.disconnect()
        if self._has_modulation:
            logic.sigModulationChanged.disconnect(self._modulation_updated)
            self.control_dock_widget.sigRunModeChanged.disconnect()
            self.control_dock_widget.modulation_power_spinbox.editingFinished.disconnect()
            self.sigDigitalModulation.disconnect()
            self.sigConstantMode.disconnect()
            self._has_modulation = False

    def show(self):
        """Make window visible and put it above all other windows.
        """
        self._mw.show()
        self._mw.raise_()
        self._mw.activateWindow()

    def restore_default_view(self):
        """ Restore the arrangement of DockWidgets to the default
        """
        # Show any hidden dock widgets
        self.control_dock_widget.show()
        self.output_graph_dock_widget.show()
        self.temperature_graph_dock_widget.show()

        # re-dock any floating dock widgets
        self.output_graph_dock_widget.setFloating(False)
        self.temperature_graph_dock_widget.setFloating(False)

        # Arrange docks widgets
        self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.LeftDockWidgetArea, self.control_dock_widget)
        self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea, self.output_graph_dock_widget)
        self._mw.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea, self.temperature_graph_dock_widget)

    @QtCore.Slot(bool)
    def _laser_clicked(self, checked):
        """ Laser button callback. Disables button and sends a signal to the logic. Logic
        response will enable the button again.

        @param bool checked: Button check state after click
        """
        self.control_dock_widget.laser_button.setEnabled(False)
        self.sigLaserToggled.emit(checked)

    @QtCore.Slot(bool)
    def _shutter_clicked(self, checked):
        """ Shutter button callback. Disables button and sends a signal to the logic. Logic
        response will enable the button again.

        @param bool checked: Button check state after click
        """
        self.control_dock_widget.shutter_button.setEnabled(False)
        self.sigShutterToggled.emit(checked)

    @QtCore.Slot(object)
    def _control_mode_clicked(self, mode):
        """ Control mode button group callback. Disables control elements and sends a signal to the
        logic. Logic response will enable the control elements again.

        @param ControlMode mode: Selected ControlMode enum
        """
        self.control_dock_widget.control_current_radio_button.setEnabled(False)
        self.control_dock_widget.current_setpoint_spinbox.setEnabled(False)
        self.control_dock_widget.control_power_radio_button.setEnabled(False)
        self.control_dock_widget.power_setpoint_spinbox.setEnabled(False)
        self.sigControlModeChanged.emit(mode)

    @QtCore.Slot(bool)
    def _run_mode_clicked(self, digital):
        """ Run mode radio buttons: digital modulation at the ON power of the dock, or constant. The logic's
        answer (sigModulationChanged) enables the controls again.
        """
        self.control_dock_widget.set_run_mode_enabled(False)
        if digital:
            self.sigDigitalModulation.emit(self.control_dock_widget.modulation_power_spinbox.value())
        else:
            self.sigConstantMode.emit()

    @QtCore.Slot()
    def _modulation_power_edited(self):
        """ New ON power: applied at once in digital modulation, otherwise when modulation is selected. """
        if self.control_dock_widget.run_mode_modulation_radio_button.isChecked():
            self.control_dock_widget.set_run_mode_enabled(False)
            self.sigDigitalModulation.emit(self.control_dock_widget.modulation_power_spinbox.value())

    @QtCore.Slot(object)
    def _modulation_updated(self, settings):
        logic = self._laser_logic()
        self.control_dock_widget.set_run_mode(settings, logic.is_digital_modulation(settings))

    @QtCore.Slot()
    def _power_setpoint_edited(self):
        """ ToDo: Document
        """
        value = self.control_dock_widget.power_setpoint_spinbox.value()
        self.sigPowerChanged.emit(value, self.module_uuid)

    @QtCore.Slot()
    def _current_setpoint_edited(self):
        """ ToDo: Document
        """
        value = self.control_dock_widget.current_setpoint_spinbox.value()
        self.sigCurrentChanged.emit(value, self.module_uuid)

    @QtCore.Slot(float, object)
    def _power_setpoint_updated(self, value, caller_id):
        if caller_id != self.module_uuid:
            self.control_dock_widget.power_setpoint_spinbox.setValue(value)

    @QtCore.Slot(float, object)
    def _current_setpoint_updated(self, value, caller_id):
        if caller_id != self.module_uuid:
            self.control_dock_widget.current_setpoint_spinbox.setValue(value)

    @QtCore.Slot(object)
    def _control_mode_updated(self, mode):
        self._update_control_mode_widgets(mode)
        if mode in (ControlMode.POWER, ControlMode.CURRENT) and not self.control_dock_widget.polling_button.isChecked():
            logic = self._laser_logic()
            self._power_setpoint_updated(logic.power_setpoint, None)
            self._current_setpoint_updated(logic.current_setpoint, None)

    def _update_control_mode_widgets(self, mode):
        if mode == ControlMode.POWER:
            self.control_dock_widget.current_setpoint_spinbox.setEnabled(False)
            self.control_dock_widget.power_setpoint_spinbox.setEnabled(True)
            self.control_dock_widget.control_power_radio_button.setChecked(True)
            self.control_dock_widget.control_power_radio_button.setEnabled(True)
            self.control_dock_widget.control_current_radio_button.setEnabled(True)
        elif mode == ControlMode.CURRENT:
            self.control_dock_widget.power_setpoint_spinbox.setEnabled(False)
            self.control_dock_widget.current_setpoint_spinbox.setEnabled(True)
            self.control_dock_widget.control_current_radio_button.setChecked(True)
            self.control_dock_widget.control_power_radio_button.setEnabled(True)
            self.control_dock_widget.control_current_radio_button.setEnabled(True)
        else:
            self.control_dock_widget.current_setpoint_spinbox.setEnabled(False)
            self.control_dock_widget.power_setpoint_spinbox.setEnabled(False)
            self.control_dock_widget.control_power_radio_button.setEnabled(False)
            self.control_dock_widget.control_current_radio_button.setEnabled(False)

    @QtCore.Slot(object)
    def _laser_state_updated(self, state):
        self._mw.set_laser_state(state)
        if state == LaserState.ON:
            self.control_dock_widget.laser_button.setChecked(True)
            self.control_dock_widget.laser_button.setEnabled(True)
            if not self.control_dock_widget.laser_button.isVisible():
                self.control_dock_widget.laser_button.setVisible(True)
        elif state == LaserState.OFF:
            self.control_dock_widget.laser_button.setChecked(False)
            self.control_dock_widget.laser_button.setEnabled(True)
            if not self.control_dock_widget.laser_button.isVisible():
                self.control_dock_widget.laser_button.setVisible(True)
        elif state == LaserState.LOCKED:
            self.control_dock_widget.laser_button.setEnabled(False)
            self.control_dock_widget.laser_button.setChecked(False)
            if self.control_dock_widget.laser_button.isVisible():
                self.control_dock_widget.laser_button.setVisible(False)
        else:
            self.control_dock_widget.laser_button.setEnabled(False)
            if self.control_dock_widget.laser_button.isVisible():
                self.control_dock_widget.laser_button.setVisible(False)

    @QtCore.Slot(object)
    def _shutter_state_updated(self, state):
        self._mw.set_shutter_state(state)
        if state == ShutterState.OPEN:
            self.control_dock_widget.shutter_button.setChecked(True)
            self.control_dock_widget.shutter_button.setEnabled(True)
            if not self.control_dock_widget.shutter_button.isVisible():
                self.control_dock_widget.shutter_button.setVisible(True)
        elif state == ShutterState.CLOSED:
            self.control_dock_widget.shutter_button.setChecked(False)
            self.control_dock_widget.shutter_button.setEnabled(True)
            if not self.control_dock_widget.shutter_button.isVisible():
                self.control_dock_widget.shutter_button.setVisible(True)
        elif state == ShutterState.NO_SHUTTER:
            self.control_dock_widget.shutter_button.setEnabled(False)
            self.control_dock_widget.shutter_button.setChecked(False)
            if self.control_dock_widget.shutter_button.isVisible():
                self.control_dock_widget.shutter_button.setVisible(False)
        else:
            self.control_dock_widget.shutter_button.setEnabled(False)
            if self.control_dock_widget.shutter_button.isVisible():
                self.control_dock_widget.shutter_button.setVisible(False)

    @QtCore.Slot(dict)
    def _data_updated(self, data):
        try:
            x = data.pop('time')
        except KeyError:
            self.log.error('No time data given in data dict.')
            return

        y = data.pop('power', None)
        self.output_graph_dock_widget.set_power_data(y=y, x=x)
        self.control_dock_widget.set_measured_power(None if y is None else y[-1])

        y = data.pop('current', None)
        self.output_graph_dock_widget.set_current_data(y=y, x=x)
        self.control_dock_widget.set_measured_current(None if y is None else y[-1])

        self.temperature_graph_dock_widget.set_temperature_data(temp_dict=data, x=x)

    @QtCore.Slot(bool)
    def polling_button_toggled(self, toggle):
        if toggle:
            self._laser_logic().start_query_loop()
        else:
            self._laser_logic().stop_query_loop()

    @QtCore.Slot(bool)
    def polling_toggled(self, toggle):
        self.control_dock_widget.polling_button.blockSignals(True)
        if toggle:
            self.control_dock_widget.polling_button.setChecked(True)
            self.control_dock_widget.polling_button.setIcon(QtGui.QIcon(str(resources.files(qudi.artwork.icons) / "stop-counter.svg")))
            self.control_dock_widget.polling_button.setText("Stop Laser Polling")
        else:
            self.control_dock_widget.polling_button.setChecked(False)
            self.control_dock_widget.polling_button.setIcon(QtGui.QIcon(str(resources.files(qudi.artwork.icons) / "start-counter.svg")))
            self.control_dock_widget.polling_button.setText("Start Laser Polling")
        self.control_dock_widget.polling_button.blockSignals(False)

