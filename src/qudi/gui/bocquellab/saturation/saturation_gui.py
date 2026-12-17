# -*- coding: utf-8 -*-
"""
Window of the saturation logic: NV count rate vs laser power at the objective (calibration, NV, background, fit).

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

__all__ = ['BocquelLabSaturationGui']

import os

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from qudi.core.connector import Connector
from qudi.core.module import GuiBase
from qudi.gui.bocquellab.shared_save_tag import link_save_tag
from qudi.logic.bocquellab.saturation_logic import split_filters, describe_filters, same_filters
from qudi.util.colordefs import QudiPalettePale as palette

_PROMPTS = {
    'calibration': ('Calibration', 'Put the PM100D2 sensor at the objective (520 nm set on the meter).\n\n'
                                   'The laser will step through all powers.'),
    'nv': ('NV sweep', 'Remove the power meter sensor, put the cursor on the NV and press Optimize.\n\n'
                       'The laser will step through all powers.'),
    'background': ('Background sweep', 'Move the cursor about 1-2 um off the NV (bare sample).\n\n'
                                       'The laser will step through all powers.'),
}


class SaturationMainWindow(QtWidgets.QMainWindow):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('qudi: NV saturation curve')
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main = QtWidgets.QHBoxLayout(central)
        left_widget = QtWidgets.QWidget()
        left_widget.setMaximumWidth(420)
        left = QtWidgets.QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        main.addWidget(left_widget, 0)

        box = QtWidgets.QGroupBox('Settings')
        form = QtWidgets.QFormLayout(box)
        self.powers_edit = QtWidgets.QLineEdit()
        self.powers_edit.setToolTip('Laser set powers in mW, separated by commas or spaces (max: laser limit).')
        form.addRow('Powers (mW):', self.powers_edit)
        self.settle_spin = self._double(0, 60, 1, ' s')
        self.settle_spin.setToolTip('Wait after each power change.')
        form.addRow('Settle time:', self.settle_spin)
        self.average_spin = self._double(0.1, 60, 1, ' s')
        self.average_spin.setToolTip('Time averaged per point (power meter readings or APD counts).')
        form.addRow('Average time:', self.average_spin)
        self.channel_combo = QtWidgets.QComboBox()
        self.channel_combo.setToolTip('APD channel of the time series.')
        form.addRow('APD channel:', self.channel_combo)
        self.refocus_spin = QtWidgets.QSpinBox()
        self.refocus_spin.setRange(0, 100)
        self.refocus_spin.setSpecialValueText('never')
        self.refocus_spin.setPrefix('every ')
        self.refocus_spin.setSuffix(' points')
        self.refocus_spin.setToolTip('NV sweep only: optimizer (refocus) before every n-th point.')
        form.addRow('Refocus:', self.refocus_spin)
        self.duration_label = QtWidgets.QLabel('-')
        form.addRow('Per sweep:', self.duration_label)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('ND filters')
        form = QtWidgets.QFormLayout(box)
        self.excitation_edit = QtWidgets.QLineEdit()
        self.excitation_edit.setPlaceholderText('e.g. ND1, ND0.5 (or none)')
        self.excitation_edit.setToolTip('Filters in the excitation path, several allowed. They decide the power at '
                                        'the objective: a calibration is only valid for the same filters.')
        form.addRow('Excitation:', self.excitation_edit)
        self.detection_edit = QtWidgets.QLineEdit()
        self.detection_edit.setPlaceholderText('e.g. ND1 (or none)')
        self.detection_edit.setToolTip('One filter in the detection path (or none).')
        form.addRow('Detection:', self.detection_edit)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('1. Calibration: power at the objective')
        grid = QtWidgets.QGridLayout(box)
        self.calibrate_button = QtWidgets.QPushButton('Measure (sensor at objective)')
        self.load_button = QtWidgets.QPushButton('Load file...')
        self.load_button.setToolTip('Use a saved *_calibration.dat (same excitation filters).')
        grid.addWidget(self.calibrate_button, 0, 0)
        grid.addWidget(self.load_button, 0, 1)
        self.calibration_label = QtWidgets.QLabel('No calibration')
        self.calibration_label.setWordWrap(True)
        self.calibration_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self.calibration_label, 1, 0, 1, 2)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('2. NV and 3. background')
        grid = QtWidgets.QGridLayout(box)
        self.nv_button = QtWidgets.QPushButton('Measure NV')
        self.background_button = QtWidgets.QPushButton('Measure background')
        self.background_checkbox = QtWidgets.QCheckBox('measure background (subtracted before the fit)')
        grid.addWidget(self.nv_button, 0, 0)
        grid.addWidget(self.background_button, 0, 1)
        grid.addWidget(self.background_checkbox, 1, 0, 1, 2)
        self.stop_button = QtWidgets.QPushButton('Stop')
        grid.addWidget(self.stop_button, 2, 0, 1, 2)
        self.status_label = QtWidgets.QLabel('Idle')
        self.status_label.setWordWrap(True)
        grid.addWidget(self.status_label, 3, 0, 1, 2)
        self.progress = QtWidgets.QProgressBar()
        grid.addWidget(self.progress, 4, 0, 1, 2)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Fit and save')
        grid = QtWidgets.QGridLayout(box)
        self.fit_label = QtWidgets.QLabel('No fit')
        self.fit_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self.fit_label, 0, 0, 1, 2)
        self.tag_edit = QtWidgets.QLineEdit()
        self.tag_edit.setPlaceholderText('name tag (optional)')
        self.save_button = QtWidgets.QPushButton('Save')
        self.save_button.setToolTip('Saves the NV (and background) sweep with the fit: .dat and .png in '
                                    '<daily data folder>/saturation_curve. A measured calibration is saved at once.')
        grid.addWidget(self.tag_edit, 1, 0)
        grid.addWidget(self.save_button, 1, 1)
        self.auto_save_checkbox = QtWidgets.QCheckBox('auto-save')
        self.auto_save_checkbox.setToolTip('Save when the last sweep ends: the background sweep if "measure '
                                           'background" is ticked, else the NV sweep.')
        grid.addWidget(self.auto_save_checkbox, 2, 0, 1, 2)
        self.saved_label = QtWidgets.QLabel('')
        self.saved_label.setWordWrap(True)
        self.saved_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self.saved_label, 3, 0, 1, 2)
        left.addWidget(box)

        help_label = QtWidgets.QLabel('Laser emitting in constant power. The time series and the power monitor '
                                      'are started if needed. The laser power goes back to its value before each '
                                      'sweep, also on Stop.')
        help_label.setWordWrap(True)
        left.addWidget(help_label)
        left.addStretch(1)

        right = QtWidgets.QVBoxLayout()
        main.addLayout(right, 1)
        self.sat_plot = pg.PlotWidget(title='Saturation')
        self.sat_plot.setLabel('bottom', 'Power at the objective', units='mW')
        self.sat_plot.setLabel('left', 'Count rate', units='kcps')
        self.sat_plot.addLegend(offset=(-10, 10))
        self.nv_curve = self.sat_plot.plot(pen=None, symbol='o', symbolSize=6, symbolBrush=palette.c1,
                                           symbolPen=None, name='NV')
        self.bg_curve = self.sat_plot.plot(pen=None, symbol='s', symbolSize=5, symbolBrush=palette.c3,
                                           symbolPen=None, name='background')
        self.net_curve = self.sat_plot.plot(pen=None, symbol='d', symbolSize=6, symbolBrush=palette.c4,
                                            symbolPen=None, name='NV - background')
        self.fit_curve = self.sat_plot.plot(pen=pg.mkPen(palette.c2, width=2), name='fit')
        self.live_curve = self.sat_plot.plot(pen=pg.mkPen(palette.c5, width=1, style=QtCore.Qt.PenStyle.DotLine),
                                             symbol='+', symbolSize=8, symbolPen=palette.c5, name='running sweep')
        right.addWidget(self.sat_plot, 3)
        self.cal_plot = pg.PlotWidget(title='Calibration')
        self.cal_plot.setLabel('bottom', 'Laser set power', units='mW')
        self.cal_plot.setLabel('left', 'Power at the objective', units='mW')
        self.cal_curve = self.cal_plot.plot(pen=pg.mkPen(palette.c1, width=1), symbol='o', symbolSize=5,
                                            symbolBrush=palette.c1, symbolPen=None)
        self.cal_live_curve = self.cal_plot.plot(pen=None, symbol='+', symbolSize=8, symbolPen=palette.c5)
        right.addWidget(self.cal_plot, 2)
        for plot in (self.sat_plot, self.cal_plot):
            plot.showGrid(x=True, y=True, alpha=0.3)
            plot.getAxis('bottom').enableAutoSIPrefix(False)
            plot.getAxis('left').enableAutoSIPrefix(False)
        self.resize(1300, 880)

    @staticmethod
    def _double(low, high, decimals, suffix):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setDecimals(decimals)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        return spin


class BocquelLabSaturationGui(GuiBase):
    """ Window of BocquelLabSaturationLogic (qudi version of qudi-config/scripts/saturation_curve.py): settings,
    ND filters, calibration (measure or load), NV and background sweeps, fit, save (shared save name) and auto-save.
    Each sweep asks first for the physical step (sensor at the objective, cursor on / off the NV).

    Example config for copy-paste:

    saturation_gui:
        module.Class: 'bocquellab.saturation.saturation_gui.BocquelLabSaturationGui'
        connect:
            saturation_logic: 'saturation_logic'
    """

    _logic_con = Connector(name='saturation_logic', interface='BocquelLabSaturationLogic')

    sigSettings = QtCore.Signal(dict)
    sigStart = QtCore.Signal(str)
    sigStop = QtCore.Signal()
    sigSave = QtCore.Signal(str)
    sigLoad = QtCore.Signal(str)
    sigSaveTag = QtCore.Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._mw = None
        self._running = False
        self._unlink_save_tag = None

    def on_activate(self):
        logic = self._logic_con()
        self._mw = mw = SaturationMainWindow()
        mw.channel_combo.addItems(logic.available_channels)
        mw.refocus_spin.setEnabled(logic.refocus_available)
        if not logic.calibration_available:
            mw.calibrate_button.setEnabled(False)
            mw.calibrate_button.setToolTip('No power_monitor_logic connected: load a saved calibration.')
        self._apply_settings(logic.settings)

        mw.powers_edit.editingFinished.connect(self._settings_edited)
        mw.excitation_edit.editingFinished.connect(self._settings_edited)
        mw.detection_edit.editingFinished.connect(self._settings_edited)
        for widget in (mw.settle_spin, mw.average_spin, mw.refocus_spin):
            widget.editingFinished.connect(self._settings_edited)
        mw.channel_combo.currentIndexChanged.connect(self._settings_edited)
        mw.background_checkbox.toggled.connect(lambda c: self.sigSettings.emit({'measure_background': bool(c)}))
        mw.auto_save_checkbox.toggled.connect(lambda c: self.sigSettings.emit({'auto_save': bool(c)}))
        mw.calibrate_button.clicked.connect(lambda: self._start_clicked('calibration'))
        mw.nv_button.clicked.connect(lambda: self._start_clicked('nv'))
        mw.background_button.clicked.connect(lambda: self._start_clicked('background'))
        mw.stop_button.clicked.connect(self.sigStop.emit)
        mw.load_button.clicked.connect(self._load_clicked)
        mw.save_button.clicked.connect(lambda: self.sigSave.emit(mw.tag_edit.text()))
        self._unlink_save_tag = link_save_tag(mw.tag_edit)

        queued = QtCore.Qt.ConnectionType.QueuedConnection
        self.sigSettings.connect(logic.set_settings, queued)
        self.sigStart.connect(logic.start_sweep, queued)
        self.sigStop.connect(logic.stop_sweep, queued)
        self.sigSave.connect(logic.save_data, queued)
        self.sigLoad.connect(logic.load_calibration, queued)
        self.sigSaveTag.connect(logic.set_save_tag, queued)
        mw.tag_edit.textChanged.connect(self.sigSaveTag.emit)  # also when another lab GUI changes the tag
        self.sigSaveTag.emit(mw.tag_edit.text())
        logic.sigSettingsUpdated.connect(self._apply_settings, queued)
        logic.sigStateUpdated.connect(self._state_updated, queued)
        logic.sigStatusUpdated.connect(self._status_updated, queued)
        logic.sigDataUpdated.connect(self._data_updated, queued)
        self._state_updated(logic.running, '')
        self._data_updated()
        self.show()

    def on_deactivate(self):
        logic = self._logic_con()
        for signal, slot in ((logic.sigSettingsUpdated, self._apply_settings),
                             (logic.sigStateUpdated, self._state_updated),
                             (logic.sigStatusUpdated, self._status_updated),
                             (logic.sigDataUpdated, self._data_updated)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        for signal in (self.sigSettings, self.sigStart, self.sigStop, self.sigSave, self.sigLoad, self.sigSaveTag):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        if self._unlink_save_tag is not None:
            self._unlink_save_tag()
            self._unlink_save_tag = None
        self._mw.close()
        self._mw = None

    def show(self):
        self._mw.show()
        self._mw.raise_()
        self._mw.activateWindow()

    # ---------------------------------------------------------------- settings
    def _parse_powers(self):
        text = self._mw.powers_edit.text().replace(';', ',')
        return [float(p) for p in text.replace(',', ' ').split()]

    def _gui_settings(self):
        mw = self._mw
        settings = {'settle_time': mw.settle_spin.value(), 'average_time': mw.average_spin.value(),
                    'excitation_filters': mw.excitation_edit.text(), 'detection_filter': mw.detection_edit.text(),
                    'refocus_every': mw.refocus_spin.value()}
        if mw.channel_combo.currentText():
            settings['channel'] = mw.channel_combo.currentText()
        try:
            settings['powers_mw'] = self._parse_powers()
        except ValueError:
            mw.powers_edit.setStyleSheet('color: #ff5555;')
        else:
            mw.powers_edit.setStyleSheet('')
        return settings

    @QtCore.Slot()
    def _settings_edited(self):
        if not self._running:
            self.sigSettings.emit(self._gui_settings())

    @QtCore.Slot(dict)
    def _apply_settings(self, settings):
        mw = self._mw
        if mw is None:
            return
        widgets = (mw.powers_edit, mw.settle_spin, mw.average_spin, mw.channel_combo, mw.refocus_spin,
                   mw.excitation_edit, mw.detection_edit, mw.background_checkbox, mw.auto_save_checkbox)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            mw.powers_edit.setText(', '.join(f'{p:g}' for p in settings['powers_mw']))
            mw.settle_spin.setValue(settings['settle_time'])
            mw.average_spin.setValue(settings['average_time'])
            index = mw.channel_combo.findText(settings['channel'])
            if index >= 0:
                mw.channel_combo.setCurrentIndex(index)
            mw.refocus_spin.setValue(settings['refocus_every'])
            mw.excitation_edit.setText(settings['excitation_filters'])
            mw.detection_edit.setText(settings['detection_filter'])
            mw.background_checkbox.setChecked(settings['measure_background'])
            mw.auto_save_checkbox.setChecked(settings['auto_save'])
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        n = len(settings['powers_mw'])
        seconds = n * (settings['settle_time'] + settings['average_time'])
        mw.duration_label.setText(f'~{seconds / 60:.1f} min ({n} powers)')
        mw.background_button.setEnabled(settings['measure_background'] and not self._running)
        self._update_calibration_label()

    # ---------------------------------------------------------------- actions
    def _start_clicked(self, kind):
        mw = self._mw
        if not mw.excitation_edit.text().strip() or not mw.detection_edit.text().strip():
            QtWidgets.QMessageBox.warning(mw, 'ND filters', 'Type the ND filters first (excitation: several allowed; '
                                                            'detection: one; "none" if there is none). They go into '
                                                            'the file names and headers.')
            return
        if len(split_filters(mw.detection_edit.text())) > 1:
            QtWidgets.QMessageBox.warning(mw, 'ND filters', 'One detection filter only (or none).')
            return
        self.sigSettings.emit(self._gui_settings())  # values typed but not confirmed yet
        logic = self._logic_con()
        if kind != 'calibration':
            mismatch = self._mismatch(mw.excitation_edit.text())
            if mismatch:
                answer = QtWidgets.QMessageBox.question(
                    mw, 'Calibration filters', f'{mismatch}: its powers at the objective would be wrong.\n\n'
                                               f'Measure anyway?')
                if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                    return
            if kind == 'background' and logic.data['nv'] is None:
                QtWidgets.QMessageBox.warning(mw, 'Background', 'Measure the NV first.')
                return
        title, text = _PROMPTS[kind]
        text += f'\n\nExcitation ND: {describe_filters(split_filters(mw.excitation_edit.text()))}\n' \
                f'Detection ND: {describe_filters(split_filters(mw.detection_edit.text()))}\n' \
                f'Do not change the filters during the sweep.'
        answer = QtWidgets.QMessageBox.question(mw, title, text, QtWidgets.QMessageBox.StandardButton.Ok |
                                                QtWidgets.QMessageBox.StandardButton.Cancel)
        if answer == QtWidgets.QMessageBox.StandardButton.Ok:
            self.sigStart.emit(kind)

    def _mismatch(self, excitation_text):
        info = self._logic_con().calibration_info
        if not info:
            return None
        cal = info.get('excitation')
        now = split_filters(excitation_text)
        if cal is None:
            return f'The calibration does not record its excitation ND filters (you have {describe_filters(now)})'
        if not same_filters(cal, now):
            return (f'The calibration was taken with excitation ND filters {describe_filters(cal)}, you have '
                    f'{describe_filters(now)}')
        return None

    @QtCore.Slot()
    def _load_clicked(self):
        info = self._logic_con().calibration_info
        start = os.path.dirname(info.get('source', '')) if info.get('source', '') not in ('', 'measured') else ''
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self._mw, 'Load a saturation calibration', start,
                                                        'Calibration (*_calibration.dat);;Data (*.dat);;All (*)')
        if path:
            self.sigLoad.emit(path)

    # ---------------------------------------------------------------- display
    def _update_calibration_label(self):
        mw = self._mw
        info = self._logic_con().calibration_info
        if not info:
            mw.calibration_label.setText('No calibration: measure one or load a saved file.')
            mw.calibration_label.setStyleSheet('')
            return
        excitation = info.get('excitation')
        text = (f'{os.path.basename(str(info.get("source", "")))} ({info.get("time", "")})\n'
                f'excitation ND: {"not recorded" if excitation is None else describe_filters(excitation)}')
        mismatch = self._mismatch(mw.excitation_edit.text())
        if mismatch:
            text += f'\n{mismatch}.'
        mw.calibration_label.setText(text)
        mw.calibration_label.setStyleSheet('color: #ff5555;' if mismatch else '')

    @QtCore.Slot(bool, str)
    def _state_updated(self, running, kind):
        mw = self._mw
        if mw is None:
            return
        self._running = bool(running)
        logic = self._logic_con()
        for widget in (mw.powers_edit, mw.settle_spin, mw.average_spin, mw.channel_combo, mw.refocus_spin,
                       mw.excitation_edit, mw.detection_edit, mw.load_button, mw.nv_button):
            widget.setEnabled(not running)
        mw.calibrate_button.setEnabled(not running and logic.calibration_available)
        mw.background_button.setEnabled(not running and mw.background_checkbox.isChecked())
        mw.stop_button.setEnabled(running)
        if not running:
            mw.status_label.setText('Idle')
            mw.progress.setValue(0)
            stem = logic.last_save_stem
            mw.saved_label.setText(f'Saved: {stem}.dat' if stem else '')

    @QtCore.Slot(dict)
    def _status_updated(self, status):
        mw = self._mw
        if mw is None or not self._running or not status.get('kind'):
            return
        phase = 'refocus' if status['phase'] == 'refocus' else f'{status["power"]:g} mW'
        mw.status_label.setText(f'{status["kind"]} sweep: point {status["index"]} / {status["points"]} ({phase})')
        mw.progress.setRange(0, max(1, status['points']))
        mw.progress.setValue(status['index'] - 1)

    @QtCore.Slot()
    def _data_updated(self):
        mw = self._mw
        if mw is None:
            return
        logic = self._logic_con()
        data = logic.data
        cal = data['calibration']
        if cal is not None:
            mw.cal_curve.setData(cal[:, 0], cal[:, 2])
        else:
            mw.cal_curve.setData([], [])
        objective = data['objective']
        nv, bg, net = data['nv'], data['background'], data['net']
        if nv is not None and objective is not None:
            mw.nv_curve.setData(objective, nv[:, 2] / 1e3)
        else:
            mw.nv_curve.setData([], [])
        if bg is not None and objective is not None and len(bg) == len(objective):
            mw.bg_curve.setData(objective, bg[:, 2] / 1e3)
        else:
            mw.bg_curve.setData([], [])
        if net is not None and objective is not None:
            mw.net_curve.setData(objective, net / 1e3)
        else:
            mw.net_curve.setData([], [])
        fit = data['fit']
        if fit is not None and objective is not None:
            x = np.linspace(0, float(np.max(objective)) * 1.05, 300)
            mw.fit_curve.setData(x, logic.fit_curve(x) / 1e3)
            lines = [('background subtracted' if fit['background_subtracted'] else 'no background: with c P + d')]
            for name, value, error in zip(fit['names'], fit['values'], fit['errors']):
                if name.startswith('I_sat'):
                    lines.append(f'I_sat = {value / 1e3:.1f} +- {error / 1e3:.1f} kcps')
                elif name.startswith('P_sat'):
                    lines.append(f'P_sat = {value:.3g} +- {error:.2g} mW (at the objective)')
                else:
                    lines.append(f'{name} = {value:.3g} +- {error:.2g}')
            mw.fit_label.setText('\n'.join(lines))
        else:
            mw.fit_curve.setData([], [])
            mw.fit_label.setText('No fit')
        current = data['current']
        mw.live_curve.setData([], [])
        mw.cal_live_curve.setData([], [])
        if current is not None and len(current):
            if data['kind'] == 'calibration':
                mw.cal_live_curve.setData(current[:, 0], current[:, 2])
            elif cal is not None:
                order = np.argsort(cal[:, 0])
                x = np.interp(current[:, 0], cal[order, 0], cal[order, 2])
                mw.live_curve.setData(x, current[:, 2] / 1e3)
        self._update_calibration_label()
