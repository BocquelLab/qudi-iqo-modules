# -*- coding: utf-8 -*-
"""
Window of the parameter sweep logic: ODMR vs microwave power, pulsed (Rabi) vs power or frequency.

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

__all__ = ['BocquelLabParameterSweepGui']

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from qudi.core.connector import Connector
from qudi.core.module import GuiBase
from qudi.core.statusvariable import StatusVar
from qudi.gui.bocquellab.shared_save_tag import link_save_tag
from qudi.logic.pulsed.alt_plot_methods.bocquellab_contrast_alt_plot import bright_level, contrast_percent
from qudi.util.colordefs import QudiPalettePale as palette

MEASUREMENT_ITEMS = (('odmr', 'CW ODMR (ODMR GUI settings)'), ('pulsed', 'Pulsed (loaded sequence, e.g. Rabi)'))
DISPLAY_ITEMS = (('contrast', 'Contrast (%, to the bright level of each value)'),
                 ('normalized', 'Normalized (each value / its mean)'),
                 ('signal', 'Signal (as measured)'))
PARAMETER_ITEMS = (('power', 'Microwave power'), ('frequency', 'Microwave frequency'), ('laser_power', 'Laser power'))


def _display(unit):
    """ (scale, display unit) for a physical unit. """
    if unit == 'Hz':
        return 1e-6, 'MHz'
    if unit == 's':
        return 1e9, 'ns'
    if unit == 'W':
        return 1e3, 'mW'
    return 1.0, unit


class ParameterSweepMainWindow(QtWidgets.QMainWindow):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('qudi: parameter sweep (ODMR / pulsed vs microwave power, frequency or laser power)')
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main = QtWidgets.QHBoxLayout(central)

        # ------------------------------------------------ settings
        left_widget = QtWidgets.QWidget()
        left_widget.setMaximumWidth(420)
        left = QtWidgets.QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        main.addWidget(left_widget, 0)

        box = QtWidgets.QGroupBox('Sweep')
        form = QtWidgets.QFormLayout(box)
        self.measurement_combo = QtWidgets.QComboBox()
        form.addRow('Measurement:', self.measurement_combo)
        self.parameter_combo = QtWidgets.QComboBox()
        for key, text in PARAMETER_ITEMS:
            self.parameter_combo.addItem(text, key)
        form.addRow('Swept:', self.parameter_combo)
        self.start_spin = self._spin()
        self.stop_spin = self._spin()
        self.points_spin = QtWidgets.QSpinBox()
        self.points_spin.setRange(1, 1000)
        form.addRow('Start:', self.start_spin)
        form.addRow('Stop:', self.stop_spin)
        form.addRow('Number of values:', self.points_spin)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Each step')
        form = QtWidgets.QFormLayout(box)
        self.step_time_spin = QtWidgets.QDoubleSpinBox()
        self.step_time_spin.setRange(1, 1e6)
        self.step_time_spin.setDecimals(0)
        self.step_time_spin.setSuffix(' s')
        self.step_time_spin.setToolTip('ODMR: run time of each scan. Pulsed: counting time of each step (checked at '
                                       'every analysis of the pulsed logic, see its analysis interval).')
        form.addRow('Time per step:', self.step_time_spin)
        self.step_sweeps_spin = QtWidgets.QSpinBox()
        self.step_sweeps_spin.setRange(0, 2_000_000_000)
        self.step_sweeps_spin.setSpecialValueText('no limit')
        self.step_sweeps_spin.setToolTip('Pulsed only: the step also ends after this many sweeps (0 = no limit).')
        form.addRow('Sweeps per step (pulsed):', self.step_sweeps_spin)
        self.refocus_spin = QtWidgets.QSpinBox()
        self.refocus_spin.setRange(0, 1000)
        self.refocus_spin.setSpecialValueText('never')
        self.refocus_spin.setPrefix('every ')
        self.refocus_spin.setSuffix(' steps')
        self.refocus_spin.setToolTip('Runs the optimizer (confocal refocus) before every n-th step. A laser in '
                                     'digital modulation is put in constant power for it, then back.')
        form.addRow('Refocus:', self.refocus_spin)
        self.duration_label = QtWidgets.QLabel('-')
        form.addRow('Duration:', self.duration_label)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Run')
        grid = QtWidgets.QGridLayout(box)
        self.start_button = QtWidgets.QPushButton('Start sweep')
        self.stop_button = QtWidgets.QPushButton('Stop')
        grid.addWidget(self.start_button, 0, 0)
        grid.addWidget(self.stop_button, 0, 1)
        self.status_label = QtWidgets.QLabel('Idle')
        self.status_label.setWordWrap(True)
        grid.addWidget(self.status_label, 1, 0, 1, 2)
        self.progress = QtWidgets.QProgressBar()
        grid.addWidget(self.progress, 2, 0, 1, 2)
        self.saved_label = QtWidgets.QLabel('')
        self.saved_label.setWordWrap(True)
        self.saved_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self.saved_label, 3, 0, 1, 2)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Save')
        grid = QtWidgets.QGridLayout(box)
        self.tag_edit = QtWidgets.QLineEdit()
        self.tag_edit.setPlaceholderText('name tag (optional, in the file names)')
        self.save_button = QtWidgets.QPushButton('Save data')
        self.save_button.setToolTip('Saves now (also during a sweep: the values measured so far): 2D matrix, '
                                    'fit results, figure, every setting in the file headers. A finished or '
                                    'stopped sweep is also saved automatically.')
        grid.addWidget(self.tag_edit, 0, 0)
        grid.addWidget(self.save_button, 0, 1)
        left.addWidget(box)

        help_label = QtWidgets.QLabel(
            'Set up the measurement in its own GUI first (ODMR: frequency range; pulsed: Sample & Load the sequence, '
            'tick "use ext. microwave", set the fixed frequency or power). The sweep changes only the swept '
            'parameter and sets it back at the end.')
        help_label.setWordWrap(True)
        left.addWidget(help_label)
        left.addStretch(1)

        # ------------------------------------------------ plots
        right = QtWidgets.QGridLayout()
        main.addLayout(right, 1)
        map_box = QtWidgets.QWidget()
        map_layout = QtWidgets.QVBoxLayout(map_box)
        map_layout.setContentsMargins(0, 0, 0, 0)
        display_row = QtWidgets.QHBoxLayout()
        display_row.addWidget(QtWidgets.QLabel('Display:'))
        self.display_combo = QtWidgets.QComboBox()
        for key, text in DISPLAY_ITEMS:
            self.display_combo.addItem(text, key)
        self.display_combo.setToolTip(
            'Map and single-value plot (display only: the saved matrix is the signal as measured).\n'
            'Contrast = (S / S_bright - 1) x 100 %, S_bright = mean of the highest 10 % of the points of that value\n'
            '(m_s = 0 level of a Rabi, off-resonance level of an ODMR); same definition as the "Contrast" second\n'
            'plot of the pulsed GUI. Contrast and Normalized remove count-level changes between values (focus\n'
            'drift, laser power).')
        display_row.addWidget(self.display_combo)
        display_row.addStretch(1)
        map_layout.addLayout(display_row)
        self.map_plot = pg.PlotWidget(title='Signal map')
        map_layout.addWidget(self.map_plot)
        self.map_image = pg.ImageItem()
        self.map_plot.addItem(self.map_image)
        self.colorbar = pg.ColorBarItem(colorMap=pg.colormap.get('viridis'), interactive=False)
        self.colorbar.setImageItem(self.map_image, insert_in=self.map_plot.getPlotItem())
        self.step_line = pg.InfiniteLine(angle=0, pen=pg.mkPen(palette.c2, width=1, style=QtCore.Qt.PenStyle.DashLine))
        self.map_plot.addItem(self.step_line)
        right.addWidget(map_box, 0, 0, 1, 2)

        self.trace_plot = pg.PlotWidget(title='')
        self.trace_curve = self.trace_plot.plot(pen=pg.mkPen(palette.c1, width=1), symbol='o', symbolSize=4,
                                                symbolBrush=palette.c1, symbolPen=None)
        self.fit_curve = self.trace_plot.plot(pen=pg.mkPen(palette.c2, width=2))
        trace_box = QtWidgets.QWidget()
        trace_layout = QtWidgets.QVBoxLayout(trace_box)
        trace_layout.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel('Show:'))
        self.show_value_combo = QtWidgets.QComboBox()
        self.show_value_combo.setMinimumWidth(140)
        self.show_value_combo.addItem('current', -1)
        row.addWidget(self.show_value_combo)
        row.addStretch(1)
        trace_layout.addLayout(row)
        trace_layout.addWidget(self.trace_plot)
        right.addWidget(trace_box, 1, 0)

        self.result_plot = pg.PlotWidget(title='Fit result')
        self.result_curve = pg.ErrorBarItem(pen=pg.mkPen(palette.c1))
        self.result_plot.addItem(self.result_curve)
        self.result_points = self.result_plot.plot(pen=pg.mkPen(palette.c1, width=1), symbol='o', symbolSize=6,
                                                   symbolBrush=palette.c1, symbolPen=None)
        result_box = QtWidgets.QWidget()
        result_layout = QtWidgets.QVBoxLayout(result_box)
        result_layout.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel('Fit result:'))
        self.quantity_combo = QtWidgets.QComboBox()
        row.addWidget(self.quantity_combo)
        row.addStretch(1)
        result_layout.addLayout(row)
        result_layout.addWidget(self.result_plot)
        right.addWidget(result_box, 1, 1)
        right.setRowStretch(0, 3)
        right.setRowStretch(1, 2)
        for plot in (self.map_plot, self.trace_plot, self.result_plot):
            plot.showGrid(x=True, y=True, alpha=0.3)
            plot.getAxis('left').enableAutoSIPrefix(False)
            plot.getAxis('bottom').enableAutoSIPrefix(False)
        self.resize(1500, 950)

    @staticmethod
    def _spin():
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(-1e12, 1e12)
        spin.setMinimumWidth(140)
        spin.setKeyboardTracking(False)
        return spin



class BocquelLabParameterSweepGui(GuiBase):
    """ Window of BocquelLabParameterSweepLogic: settings, 2D map of all values (live), trace and fit at one
    value, fit result vs the swept parameter, saving (2D matrix + fit results + figure, all settings in the headers).

    Example config for copy-paste:

    parameter_sweep_gui:
        module.Class: 'bocquellab.parameter_sweep.parameter_sweep_gui.BocquelLabParameterSweepGui'
        connect:
            sweep_logic: 'parameter_sweep_logic'
    """

    _logic_con = Connector(name='sweep_logic', interface='BocquelLabParameterSweepLogic')
    _display_mode = StatusVar(name='display_mode', default='contrast')

    sigSettings = QtCore.Signal(dict)
    sigStart = QtCore.Signal()
    sigStop = QtCore.Signal()
    sigSave = QtCore.Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._mw = None
        self._running = False
        self._updating = False
        self._last_data = None
        self._quantities = dict()
        self._power_unit = 'dBm'
        self._laser_range = None
        self._value_keys = ()

    def on_activate(self):
        logic = self._logic_con()
        self._mw = mw = ParameterSweepMainWindow()
        for key, text in MEASUREMENT_ITEMS:
            if key in logic.available_measurements:
                mw.measurement_combo.addItem(text, key)
        mw.refocus_spin.setEnabled(logic.refocus_available)
        if not logic.refocus_available:
            mw.refocus_spin.setToolTip('No optimize_logic connected to the sweep logic.')
        self._power_unit = logic.power_unit
        try:
            self._laser_range = logic.laser_power_range
        except Exception:
            self._laser_range = None
        self._apply_settings(logic.settings)

        for widget in (mw.start_spin, mw.stop_spin, mw.step_time_spin, mw.points_spin, mw.step_sweeps_spin,
                       mw.refocus_spin):
            widget.editingFinished.connect(self._settings_edited)
        mw.measurement_combo.currentIndexChanged.connect(self._settings_edited)
        mw.parameter_combo.currentIndexChanged.connect(self._settings_edited)
        mw.start_button.clicked.connect(self._start_clicked)
        mw.stop_button.clicked.connect(self.sigStop.emit)
        self._unlink_save_tag = link_save_tag(mw.tag_edit)  # same tag as the other lab GUIs
        mw.save_button.clicked.connect(lambda: self.sigSave.emit(mw.tag_edit.text()))
        mw.show_value_combo.currentIndexChanged.connect(lambda *_: self._redraw())
        mw.quantity_combo.currentIndexChanged.connect(lambda *_: self._redraw())
        mw.display_combo.setCurrentIndex(max(0, mw.display_combo.findData(self._display_mode)))
        mw.display_combo.currentIndexChanged.connect(self._display_changed)

        queued = QtCore.Qt.ConnectionType.QueuedConnection
        self.sigSettings.connect(logic.set_settings, queued)
        self.sigStart.connect(logic.start_sweep, queued)
        self.sigStop.connect(logic.stop_sweep, queued)
        self.sigSave.connect(logic.save_data, queued)
        logic.sigSettingsUpdated.connect(self._apply_settings, queued)
        logic.sigStateUpdated.connect(self._state_updated, queued)
        logic.sigStatusUpdated.connect(self._status_updated, queued)
        logic.sigDataUpdated.connect(self._data_updated, queued)
        self._state_updated(logic.running)
        self._data_updated()
        self.show()

    def on_deactivate(self):
        logic = self._logic_con()
        for signal, slot in ((logic.sigSettingsUpdated, self._apply_settings),
                             (logic.sigStateUpdated, self._state_updated),
                             (logic.sigStatusUpdated, self._status_updated),
                             (logic.sigDataUpdated, self._data_updated)):
            signal.disconnect(slot)
        for signal in (self.sigSettings, self.sigStart, self.sigStop, self.sigSave):
            signal.disconnect()
        self._unlink_save_tag()
        self._display_mode = self._mw.display_combo.currentData()
        self._mw.close()
        self._mw = None

    def show(self):
        self._mw.show()
        self._mw.raise_()
        self._mw.activateWindow()

    # ---------------------------------------------------------------- units
    def _value_unit(self, parameter):
        return {'frequency': 'Hz', 'laser_power': 'W'}.get(parameter, self._power_unit)

    @staticmethod
    def _value_text(value, unit):
        if unit == 'gain':
            return f'gain {value:.0f}'
        scale, shown = _display(unit)
        return f'{value * scale:.6g} {shown}'

    def _configure_value_spins(self, parameter):
        unit = self._value_unit(parameter)
        for spin in (self._mw.start_spin, self._mw.stop_spin):
            spin.blockSignals(True)
            spin.setPrefix('')
            if unit == 'gain':
                spin.setDecimals(0)
                spin.setRange(1, 32766)
                spin.setSuffix('')
                spin.setPrefix('gain ')
                spin.setSingleStep(500)
            elif unit == 'Hz':
                spin.setDecimals(3)
                spin.setRange(1, 1e6)
                spin.setSuffix(' MHz')
                spin.setSingleStep(1)
            elif unit == 'W':
                low, high = self._laser_range or (0.0, 1.0)
                spin.setDecimals(1)
                spin.setRange(low * 1e3, high * 1e3)
                spin.setSuffix(' mW')
                spin.setSingleStep(1)
            else:
                spin.setDecimals(2)
                spin.setRange(-150, 40)
                spin.setSuffix(f' {unit}')
                spin.setSingleStep(1)
            spin.blockSignals(False)

    # ---------------------------------------------------------------- settings
    def _apply_settings(self, s):
        mw = self._mw
        logic = self._logic_con()
        self._updating = True
        try:
            mw.measurement_combo.setCurrentIndex(max(0, mw.measurement_combo.findData(s['measurement'])))
            allowed = logic.available_parameters(s['measurement'])
            for row, (key, _) in enumerate(PARAMETER_ITEMS):
                mw.parameter_combo.model().item(row).setEnabled(key in allowed)
            mw.parameter_combo.setCurrentIndex(max(0, mw.parameter_combo.findData(s['parameter'])))
            self._configure_value_spins(s['parameter'])
            scale, _ = _display(self._value_unit(s['parameter']))
            for spin, key in ((mw.start_spin, 'start'), (mw.stop_spin, 'stop')):
                spin.blockSignals(True)
                spin.setValue(s[key] * scale)
                spin.blockSignals(False)
            for spin, key in ((mw.points_spin, 'points'), (mw.step_time_spin, 'step_time'),
                              (mw.step_sweeps_spin, 'step_sweeps'), (mw.refocus_spin, 'refocus_every')):
                spin.blockSignals(True)
                spin.setValue(s[key])
                spin.blockSignals(False)
            mw.step_sweeps_spin.setEnabled(s['measurement'] == 'pulsed' and not self._running)
        finally:
            self._updating = False
        minutes = s['points'] * s['step_time'] / 60
        mw.duration_label.setText(f'about {minutes:.0f} min (+ refocus)' if minutes >= 1 else
                                  f'about {s["points"] * s["step_time"]:.0f} s')

    def _default_range(self, parameter):
        if parameter == 'frequency':
            return 2.82e9, 2.92e9
        if parameter == 'laser_power':
            low, high = self._laser_range or (0.0, 0.04)
            return max(low, min(high, 0.010)), max(low, min(high, 0.040))
        return (4000, 16000) if self._power_unit == 'gain' else (-20, 0)

    def _settings_edited(self, *_):
        if self._updating:
            return
        mw = self._mw
        measurement = mw.measurement_combo.currentData()
        parameter = mw.parameter_combo.currentData()
        if parameter not in self._logic_con().available_parameters(measurement):
            parameter = 'power'
        scale, _ = _display(self._value_unit(parameter))
        settings = {'measurement': measurement, 'parameter': parameter,
                    'points': mw.points_spin.value(), 'step_time': mw.step_time_spin.value(),
                    'step_sweeps': mw.step_sweeps_spin.value(), 'refocus_every': mw.refocus_spin.value()}
        unit_changed = self._value_unit(parameter) != self._value_unit(self._logic_con().settings['parameter'])
        if unit_changed:
            settings['start'], settings['stop'] = self._default_range(parameter)
        else:
            settings['start'] = mw.start_spin.value() / scale
            settings['stop'] = mw.stop_spin.value() / scale
        self.sigSettings.emit(settings)

    def _start_clicked(self):
        self._settings_edited()
        self.sigStart.emit()

    # ---------------------------------------------------------------- state
    @QtCore.Slot(bool)
    def _state_updated(self, running):
        self._running = running
        mw = self._mw
        for widget in (mw.measurement_combo, mw.parameter_combo, mw.start_spin, mw.stop_spin, mw.points_spin,
                       mw.step_time_spin, mw.start_button):
            widget.setEnabled(not running)
        mw.refocus_spin.setEnabled(not running and self._logic_con().refocus_available)
        mw.step_sweeps_spin.setEnabled(not running and mw.measurement_combo.currentData() == 'pulsed')
        mw.stop_button.setEnabled(running)
        path = self._logic_con().last_save_path
        mw.saved_label.setText(f'Saved: {path}' if path else '')
        if not running:
            mw.status_label.setText('Idle')

    @QtCore.Slot(dict)
    def _status_updated(self, status):
        mw = self._mw
        mw.progress.setRange(0, max(1, status['steps']))
        if not self._running:
            mw.progress.setValue(0)
            return
        value = self._value_text(status['value'], status['value_unit'])
        if status['phase'] == 'refocus':
            text = f'{value}: refocusing ...'
        else:
            text = f'{value}: {status["step_elapsed"]:.0f} s'
            if status.get('count_time'):
                text += f', counted {status["count_time"]:.0f} / {status["step_time"]:.0f} s'
            if status.get('sweeps'):
                text += f', {status["sweeps"]} sweeps'
        mw.status_label.setText(text)
        mw.progress.setValue(status['step'] - 1)
        mw.progress.setFormat(f'{status["step"] - 1} of {status["steps"]} values done')

    # ---------------------------------------------------------------- data
    @QtCore.Slot()
    def _data_updated(self):
        logic = self._logic_con()
        self._last_data = data = logic.data
        self._quantities = quantities = logic.fit_quantities
        combo = self._mw.quantity_combo
        keys = [combo.itemData(i) for i in range(combo.count())]
        if keys != list(quantities):
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for key, (label, unit) in quantities.items():
                combo.addItem(label, key)
            index = combo.findData(current) if current else 0
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(False)
        # value chooser: "current" + one entry per swept value
        keys = (data['parameter'],) + tuple(float(v) for v in data['values'])
        if keys != self._value_keys:
            self._value_keys = keys
            chooser = self._mw.show_value_combo
            previous = chooser.currentData()
            chooser.blockSignals(True)
            chooser.clear()
            chooser.addItem('current', -1)
            for index, value in enumerate(data['values']):
                chooser.addItem(self._value_text(value, data['value_unit']), index)
            chooser.setCurrentIndex(max(0, chooser.findData(previous)) if previous is not None else 0)
            chooser.blockSignals(False)
        self._redraw()

    def _display_changed(self, *_):
        self._display_mode = self._mw.display_combo.currentData()
        self._redraw()

    @staticmethod
    def _row_reference(row, mode):
        """ Divisor of one value's trace for the display mode (None: show as measured). """
        if mode == 'contrast':
            return bright_level(row)
        if mode == 'normalized':
            finite = np.asarray(row, dtype=float)
            finite = finite[np.isfinite(finite)]
            return float(np.mean(finite)) if finite.size else np.nan
        return None

    @staticmethod
    def _transform(y, reference, mode):
        y = np.asarray(y, dtype=float)
        if mode == 'contrast':
            return contrast_percent(y, reference)
        if mode == 'normalized':
            if not np.isfinite(reference) or reference == 0:
                return np.full(y.shape, np.nan)
            return y / reference
        return y

    def _redraw(self):
        data = self._last_data
        mw = self._mw
        if data is None or data['values'].size == 0:
            return
        values = data['values']
        v_scale, v_unit = _display(data['value_unit'])
        x_scale, x_unit = _display(data['x_unit'])
        v = values * v_scale
        parameter_label = dict(PARAMETER_ITEMS).get(data['parameter'], data['parameter'])
        x_label = 'Frequency' if data['measurement'] == 'odmr' else ('Tau' if data['x_unit'] == 's' else 'x')
        mode = mw.display_combo.currentData()
        y_label, y_unit = {'contrast': ('Contrast', '%'), 'normalized': ('Normalized signal', '')}.get(
            mode, ('Signal', ''))
        mw.map_plot.setTitle(f'{y_label} map' + (f' ({y_unit})' if y_unit else ''))

        # map
        mw.map_plot.setLabel('left', parameter_label, units=v_unit)
        mw.map_plot.setLabel('bottom', x_label, units=x_unit)
        if data['x'] is not None and data['map'].size:
            x = data['x'] * x_scale
            image = np.asarray(data['map'], dtype=float)
            if mode != 'signal':
                image = np.array([self._transform(row, self._row_reference(row, mode), mode) for row in image])
            dx = (x[-1] - x[0]) / max(1, x.size - 1) if x.size > 1 else 1.0
            dv = (v[-1] - v[0]) / max(1, v.size - 1) if v.size > 1 else 1.0
            finite = image[np.isfinite(image)]
            if finite.size:
                levels = (float(np.min(finite)), float(np.max(finite)))
                if levels[0] == levels[1]:
                    levels = (levels[0] - 1, levels[1] + 1)
                mw.map_image.setImage(np.nan_to_num(image.T, nan=levels[0]), autoLevels=False)
                mw.colorbar.setLevels(levels)
                mw.map_image.setRect(QtCore.QRectF(x[0] - dx / 2, v[0] - dv / 2, x[-1] - x[0] + dx,
                                                   v[-1] - v[0] + dv))
        step = data['step']
        if 0 <= step < len(values):
            mw.step_line.setValue(v[step])

        # one value
        chosen = mw.show_value_combo.currentData()
        shown = step if chosen is None or chosen < 0 else chosen
        mw.trace_plot.setLabel('bottom', x_label, units=x_unit)
        mw.trace_plot.setLabel('left', y_label, units=y_unit)
        if data['x'] is not None and 0 <= shown < data['map'].shape[0]:
            mw.trace_plot.setTitle(self._value_text(values[shown], data['value_unit']))
            row = data['map'][shown]
            reference = self._row_reference(row, mode)
            mw.trace_curve.setData(data['x'] * x_scale, self._transform(row, reference, mode))
            curve = data['fit_curves'].get(shown)
            if curve is not None:
                mw.fit_curve.setData(np.asarray(curve[0]) * x_scale, self._transform(curve[1], reference, mode))
            else:
                mw.fit_curve.setData([], [])
        else:
            mw.trace_plot.setTitle('')
            mw.trace_curve.setData([], [])
            mw.fit_curve.setData([], [])

        # fit result
        key = mw.quantity_combo.currentData()
        if key is None or key not in self._quantities:
            return
        unit = self._quantities[key][1]
        q_scale, q_unit = _display(unit)
        y = data['fits'].get(key, np.full(values.size, np.nan)) * q_scale
        err = data['fit_errors'].get(key, np.full(values.size, np.nan)) * q_scale
        mask = np.isfinite(y)
        mw.result_plot.setLabel('bottom', parameter_label, units=v_unit)
        mw.result_plot.setLabel('left', mw.quantity_combo.currentText(), units=q_unit)
        mw.result_points.setData(v[mask], y[mask])
        err_masked = np.where(np.isfinite(err[mask]), err[mask], 0.0)
        mw.result_curve.setData(x=v[mask], y=y[mask], height=2 * err_masked)