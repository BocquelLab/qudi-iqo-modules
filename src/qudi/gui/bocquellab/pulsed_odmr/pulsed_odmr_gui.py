# -*- coding: utf-8 -*-
"""
Window of the pulsed ODMR logic (pi pulse ODMR through the pulsed measurement chain).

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

__all__ = ['BocquelLabPulsedOdmrGui']

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from qudi.core.connector import Connector
from qudi.core.module import GuiBase
from qudi.gui.bocquellab.shared_save_tag import link_save_tag
from qudi.util.colordefs import QudiPalettePale as palette


class PulsedOdmrMainWindow(QtWidgets.QMainWindow):
    def __init__(self, power_unit, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('qudi: pulsed ODMR (pi pulse)')
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main = QtWidgets.QHBoxLayout(central)

        left_widget = QtWidgets.QWidget()
        left_widget.setMaximumWidth(400)
        left = QtWidgets.QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        main.addWidget(left_widget, 0)

        box = QtWidgets.QGroupBox('Frequencies')
        form = QtWidgets.QFormLayout(box)
        self.start_spin = self._double(1, 1e5, 4, ' MHz')
        self.stop_spin = self._double(1, 1e5, 4, ' MHz')
        self.points_spin = QtWidgets.QSpinBox()
        self.points_spin.setRange(2, 2000)
        self.points_spin.setKeyboardTracking(False)
        self.step_label = QtWidgets.QLabel('-')
        form.addRow('Start:', self.start_spin)
        form.addRow('Stop:', self.stop_spin)
        form.addRow('Points:', self.points_spin)
        form.addRow('Step:', self.step_label)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Microwave pulse')
        form = QtWidgets.QFormLayout(box)
        self.pi_spin = self._double(2, 1e5, 1, ' ns')
        self.pi_spin.setToolTip('Length of the pi pulse at this microwave power (half the Rabi period).\n'
                                'Measure a Rabi at the same power first.')
        self.pi_button = QtWidgets.QPushButton('from Rabi fit')
        self.pi_button.setToolTip('pi = 1 / (2 f_Rabi) from the last fit in the pulsed GUI (Rabi with a sine fit).\n'
                                  'Use the same microwave power here as for that Rabi.')
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.pi_spin, 1)
        row.addWidget(self.pi_button)
        form.addRow('Pi pulse:', row)
        if power_unit == 'gain':
            self.power_spin = QtWidgets.QSpinBox()
            self.power_spin.setRange(0, 32766)
            self.power_spin.setSingleStep(100)
            self.power_spin.setPrefix('gain ')
        else:
            self.power_spin = self._double(-200, 100, 2, f' {power_unit}')
        self.power_spin.setKeyboardTracking(False)
        self.power_spin.setToolTip('External microwave power of the pulses (the pi pulse length depends on it).\n'
                                   'Lower power = longer pi pulse = narrower lines (Fourier limit ~ 1 / pi pulse).')
        form.addRow('Power:', self.power_spin)
        self.fourier_label = QtWidgets.QLabel('-')
        self.fourier_label.setToolTip('Expected linewidth limit set by the pulse length (FWHM ~ 0.8 / pi pulse).\n'
                                      'The NV linewidth (T2*) and hyperfine lines can be wider.')
        form.addRow('Pulse-limited FWHM:', self.fourier_label)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Measurement')
        form = QtWidgets.QFormLayout(box)
        self.dwell_spin = self._double(0.2, 3600, 1, ' s')
        self.dwell_spin.setToolTip('Pulsed measurement time per frequency (plus about 0.3-0.5 s to start and stop it).')
        form.addRow('Time per point:', self.dwell_spin)
        self.sweeps_spin = QtWidgets.QSpinBox()
        self.sweeps_spin.setRange(0, 100000)
        self.sweeps_spin.setSpecialValueText('until Stop')
        self.sweeps_spin.setKeyboardTracking(False)
        self.sweeps_spin.setToolTip('Number of sweeps averaged; 0 = until Stop. Can change during a run.')
        form.addRow('Sweeps:', self.sweeps_spin)
        self.refocus_spin = QtWidgets.QSpinBox()
        self.refocus_spin.setRange(0, 1000)
        self.refocus_spin.setSpecialValueText('never')
        self.refocus_spin.setPrefix('every ')
        self.refocus_spin.setSuffix(' sweeps')
        self.refocus_spin.setKeyboardTracking(False)
        self.refocus_spin.setToolTip('Optimizer (confocal refocus) before every n-th sweep; the laser is put in '
                                     'constant power for it and back to digital modulation.')
        form.addRow('Refocus:', self.refocus_spin)
        self.duration_label = QtWidgets.QLabel('-')
        form.addRow('Per sweep:', self.duration_label)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Run')
        grid = QtWidgets.QGridLayout(box)
        self.start_button = QtWidgets.QPushButton('Start')
        self.stop_button = QtWidgets.QPushButton('Stop')
        grid.addWidget(self.start_button, 0, 0)
        grid.addWidget(self.stop_button, 0, 1)
        self.status_label = QtWidgets.QLabel('Idle')
        self.status_label.setWordWrap(True)
        grid.addWidget(self.status_label, 1, 0, 1, 2)
        self.progress = QtWidgets.QProgressBar()
        grid.addWidget(self.progress, 2, 0, 1, 2)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Fit and save')
        grid = QtWidgets.QGridLayout(box)
        self.fit_combo = QtWidgets.QComboBox()
        self.fit_button = QtWidgets.QPushButton('Fit')
        self.fit_button.setToolTip('Fits the mean contrast now (also done after every sweep and at the end).')
        grid.addWidget(QtWidgets.QLabel('Fit:'), 0, 0)
        grid.addWidget(self.fit_combo, 0, 1)
        grid.addWidget(self.fit_button, 0, 2)
        self.tag_edit = QtWidgets.QLineEdit()
        self.tag_edit.setPlaceholderText('name tag (optional)')
        self.save_button = QtWidgets.QPushButton('Save')
        self.save_button.setToolTip('Saves now (also during a run): mean contrast, every sweep, figure, settings.')
        self.auto_save_checkbox = QtWidgets.QCheckBox('auto-save')
        self.auto_save_checkbox.setToolTip('Save automatically when the run ends (sweeps done or Stop).')
        grid.addWidget(self.tag_edit, 1, 0, 1, 2)
        grid.addWidget(self.save_button, 1, 2)
        grid.addWidget(self.auto_save_checkbox, 2, 0, 1, 3)
        self.saved_label = QtWidgets.QLabel('')
        self.saved_label.setWordWrap(True)
        self.saved_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(self.saved_label, 3, 0, 1, 3)
        left.addWidget(box)

        help_label = QtWidgets.QLabel(
            'Uses the pulsed chain: set laser / gate channels, laser length and wait time in the pulsed GUI '
            '(Generation tab), the extraction and analysis there too. The laser must be in digital modulation. '
            'At the start "pulsed_odmr" is generated and loaded; at the end the sequence loaded before is loaded '
            'again.')
        help_label.setWordWrap(True)
        left.addWidget(help_label)
        left.addStretch(1)

        right = QtWidgets.QVBoxLayout()
        main.addLayout(right, 1)
        self.plot = pg.PlotWidget(title='Mean contrast')
        self.plot.setLabel('bottom', 'Frequency', units='MHz')
        self.plot.setLabel('left', 'Contrast', units='%')
        self.last_curve = self.plot.plot(pen=pg.mkPen(palette.c3, width=1, style=QtCore.Qt.PenStyle.DotLine))
        self.error_bars = pg.ErrorBarItem(pen=pg.mkPen(palette.c1))
        self.plot.addItem(self.error_bars)
        self.mean_curve = self.plot.plot(pen=pg.mkPen(palette.c1, width=1), symbol='o', symbolSize=5,
                                         symbolBrush=palette.c1, symbolPen=None)
        self.fit_curve = self.plot.plot(pen=pg.mkPen(palette.c2, width=2))
        self.point_line = pg.InfiniteLine(angle=90, pen=pg.mkPen(palette.c4, width=1,
                                                                 style=QtCore.Qt.PenStyle.DashLine))
        self.plot.addItem(self.point_line)
        self.plot.addLegend(offset=(-10, 10))
        self.plot.getPlotItem().legend.addItem(self.mean_curve, 'mean')
        self.plot.getPlotItem().legend.addItem(self.last_curve, 'current sweep')
        self.plot.getPlotItem().legend.addItem(self.fit_curve, 'fit')
        right.addWidget(self.plot, 3)

        lower = QtWidgets.QHBoxLayout()
        self.map_plot = pg.PlotWidget(title='Contrast of every sweep')
        self.map_plot.setLabel('bottom', 'Frequency', units='MHz')
        self.map_plot.setLabel('left', 'Sweep')
        self.map_image = pg.ImageItem()
        self.map_plot.addItem(self.map_image)
        self.colorbar = pg.ColorBarItem(colorMap=pg.colormap.get('viridis'), interactive=False, label='%')
        self.colorbar.setImageItem(self.map_image, insert_in=self.map_plot.getPlotItem())
        lower.addWidget(self.map_plot, 3)
        self.fit_label = QtWidgets.QLabel('No fit')
        self.fit_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.fit_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.fit_label.setMinimumWidth(280)
        fit_box = QtWidgets.QGroupBox('Fit result')
        QtWidgets.QVBoxLayout(fit_box).addWidget(self.fit_label)
        lower.addWidget(fit_box, 1)
        right.addLayout(lower, 2)
        for plot in (self.plot, self.map_plot):
            plot.showGrid(x=True, y=True, alpha=0.3)
            plot.getAxis('bottom').enableAutoSIPrefix(False)
            plot.getAxis('left').enableAutoSIPrefix(False)
        self.resize(1400, 900)

    @staticmethod
    def _double(low, high, decimals, suffix):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setDecimals(decimals)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        spin.setMinimumWidth(130)
        return spin


class BocquelLabPulsedOdmrGui(GuiBase):
    """ Window of BocquelLabPulsedOdmrLogic: frequencies, pi pulse (typed or from the Rabi fit of the pulsed GUI),
    power, time per point, sweeps, refocus; mean contrast with error bars, current sweep and fit; contrast of every
    sweep (drift check); fit result; save (with the shared save name) and auto-save.

    Example config for copy-paste:

    pulsed_odmr_gui:
        module.Class: 'bocquellab.pulsed_odmr.pulsed_odmr_gui.BocquelLabPulsedOdmrGui'
        connect:
            pulsed_odmr_logic: 'pulsed_odmr_logic'
    """

    _logic_con = Connector(name='pulsed_odmr_logic', interface='BocquelLabPulsedOdmrLogic')

    sigSettings = QtCore.Signal(dict)
    sigStart = QtCore.Signal()
    sigStop = QtCore.Signal()
    sigSave = QtCore.Signal(str)
    sigFit = QtCore.Signal()
    sigPiFromRabi = QtCore.Signal()
    sigSaveTag = QtCore.Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._mw = None
        self._running = False
        self._unlink_save_tag = None
        self._power_unit = 'dBm'

    def on_activate(self):
        logic = self._logic_con()
        self._power_unit = logic.power_unit
        self._mw = mw = PulsedOdmrMainWindow(self._power_unit)
        for key, text in logic.fit_models.items():
            mw.fit_combo.addItem(text, key)
        limits = logic.power_limits
        if limits is not None:
            mw.power_spin.setRange(int(limits[0]) if self._power_unit == 'gain' else limits[0],
                                   int(limits[1]) if self._power_unit == 'gain' else limits[1])
        mw.refocus_spin.setEnabled(logic.refocus_available)
        if not logic.refocus_available:
            mw.refocus_spin.setToolTip('No optimize_logic connected to the pulsed ODMR logic.')
        self._apply_settings(logic.settings)

        for widget in (mw.start_spin, mw.stop_spin, mw.points_spin, mw.pi_spin, mw.power_spin, mw.dwell_spin,
                       mw.sweeps_spin, mw.refocus_spin):
            widget.editingFinished.connect(self._settings_edited)
        mw.fit_combo.currentIndexChanged.connect(self._fit_model_changed)
        mw.auto_save_checkbox.toggled.connect(lambda checked: self.sigSettings.emit({'auto_save': bool(checked)}))
        mw.start_button.clicked.connect(self._start_clicked)
        mw.stop_button.clicked.connect(self.sigStop.emit)
        mw.save_button.clicked.connect(lambda: self.sigSave.emit(mw.tag_edit.text()))
        mw.fit_button.clicked.connect(self.sigFit.emit)
        mw.pi_button.clicked.connect(self.sigPiFromRabi.emit)
        self._unlink_save_tag = link_save_tag(mw.tag_edit)

        queued = QtCore.Qt.ConnectionType.QueuedConnection
        self.sigSettings.connect(logic.set_settings, queued)
        self.sigStart.connect(logic.start_measurement, queued)
        self.sigStop.connect(logic.stop_measurement, queued)
        self.sigSave.connect(logic.save_data, queued)
        self.sigFit.connect(logic.do_fit, queued)
        self.sigPiFromRabi.connect(logic.pi_pulse_from_rabi_fit, queued)
        self.sigSaveTag.connect(logic.set_save_tag, queued)
        mw.tag_edit.textChanged.connect(self.sigSaveTag.emit)  # also when another lab GUI changes the tag
        self.sigSaveTag.emit(mw.tag_edit.text())
        logic.sigSettingsUpdated.connect(self._apply_settings, queued)
        logic.sigStateUpdated.connect(self._state_updated, queued)
        logic.sigStatusUpdated.connect(self._status_updated, queued)
        logic.sigDataUpdated.connect(self._data_updated, queued)
        logic.sigFitUpdated.connect(self._fit_updated, queued)
        self._state_updated(logic.running)
        self._data_updated()
        self._fit_updated()
        self.show()

    def on_deactivate(self):
        logic = self._logic_con()
        for signal, slot in ((logic.sigSettingsUpdated, self._apply_settings),
                             (logic.sigStateUpdated, self._state_updated),
                             (logic.sigStatusUpdated, self._status_updated),
                             (logic.sigDataUpdated, self._data_updated),
                             (logic.sigFitUpdated, self._fit_updated)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        for signal in (self.sigSettings, self.sigStart, self.sigStop, self.sigSave, self.sigFit, self.sigPiFromRabi,
                       self.sigSaveTag):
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
    def _gui_settings(self):
        mw = self._mw
        return {'start': mw.start_spin.value() * 1e6, 'stop': mw.stop_spin.value() * 1e6,
                'points': mw.points_spin.value(), 'pi_pulse': mw.pi_spin.value() * 1e-9,
                'power': float(mw.power_spin.value()), 'dwell': mw.dwell_spin.value(),
                'sweeps': mw.sweeps_spin.value(), 'refocus_every': mw.refocus_spin.value()}

    @QtCore.Slot()
    def _settings_edited(self):
        settings = self._gui_settings()
        if self._running:
            settings = {k: settings[k] for k in ('sweeps', 'refocus_every')}
        self.sigSettings.emit(settings)
        self._update_derived()

    @QtCore.Slot()
    def _fit_model_changed(self):
        self.sigSettings.emit({'fit_model': self._mw.fit_combo.currentData()})
        if not self._running:
            self.sigFit.emit()

    @QtCore.Slot()
    def _start_clicked(self):
        self.sigSettings.emit(self._gui_settings())  # values typed but not confirmed yet
        self.sigStart.emit()

    @QtCore.Slot(dict)
    def _apply_settings(self, settings):
        mw = self._mw
        if mw is None:
            return
        widgets = (mw.start_spin, mw.stop_spin, mw.points_spin, mw.pi_spin, mw.power_spin, mw.dwell_spin,
                   mw.sweeps_spin, mw.refocus_spin, mw.fit_combo, mw.auto_save_checkbox)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            mw.start_spin.setValue(settings['start'] / 1e6)
            mw.stop_spin.setValue(settings['stop'] / 1e6)
            mw.points_spin.setValue(int(settings['points']))
            mw.pi_spin.setValue(settings['pi_pulse'] * 1e9)
            power = settings['power']
            mw.power_spin.setValue(int(round(power)) if self._power_unit == 'gain' else power)
            mw.dwell_spin.setValue(settings['dwell'])
            mw.sweeps_spin.setValue(int(settings['sweeps']))
            mw.refocus_spin.setValue(int(settings['refocus_every']))
            mw.fit_combo.setCurrentIndex(max(0, mw.fit_combo.findData(settings['fit_model'])))
            mw.auto_save_checkbox.setChecked(bool(settings['auto_save']))
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self._update_derived()

    def _update_derived(self):
        mw = self._mw
        points = mw.points_spin.value()
        step = (mw.stop_spin.value() - mw.start_spin.value()) / max(1, points - 1)
        mw.step_label.setText(f'{step * 1e3:.1f} kHz')
        pi = mw.pi_spin.value() * 1e-9
        mw.fourier_label.setText(f'~{0.8 / pi / 1e6:.2f} MHz' if pi > 0 else '-')
        seconds = points * (mw.dwell_spin.value() + 0.4)
        mw.duration_label.setText(f'~{seconds / 60:.1f} min ({points} points)')

    # ---------------------------------------------------------------- state
    @QtCore.Slot(bool)
    def _state_updated(self, running):
        mw = self._mw
        if mw is None:
            return
        self._running = bool(running)
        for widget in (mw.start_spin, mw.stop_spin, mw.points_spin, mw.pi_spin, mw.pi_button, mw.power_spin,
                       mw.dwell_spin, mw.start_button):
            widget.setEnabled(not running)
        mw.stop_button.setEnabled(running)
        if not running:
            path = self._logic_con().last_save_path
            mw.saved_label.setText(f'Saved: {path}' if path else '')
            mw.status_label.setText('Idle')

    @QtCore.Slot(dict)
    def _status_updated(self, status):
        mw = self._mw
        if mw is None or not self._running:
            return
        sweeps = status['sweeps']
        text = (f'{status["phase"]}: sweep {status["sweep"]}' + (f' of {sweeps}' if sweeps else '') +
                f', point {status["point"]} / {status["points"]} ({status["frequency"] / 1e6:.4f} MHz)')
        if status.get('started'):
            text += f'\nstarted {status["started"].replace("T", " ")}'
        mw.status_label.setText(text)
        mw.progress.setRange(0, max(1, status['points']))
        mw.progress.setValue(status['point'] if status['phase'] == 'measuring' else 0)
        mw.point_line.setValue(status['frequency'] / 1e6)

    @QtCore.Slot()
    def _data_updated(self):
        mw = self._mw
        if mw is None:
            return
        data = self._logic_con().data
        f = np.asarray(data['frequency']) / 1e6
        contrast = np.asarray(data['contrast'])
        error = np.asarray(data['error'])
        mask = np.isfinite(contrast)
        if f.size and mask.any():
            mw.mean_curve.setData(f[mask], contrast[mask])
            err = np.where(np.isfinite(error), error, 0)[mask]
            mw.error_bars.setData(x=f[mask], y=contrast[mask], height=2 * err)
        else:
            mw.mean_curve.setData([], [])
            mw.error_bars.setData(x=np.zeros(0), y=np.zeros(0), height=np.zeros(0))
        sweeps = np.asarray(data['sweeps'])
        if sweeps.ndim == 2 and sweeps.shape[0] > 0 and f.size > 1:
            last = sweeps[-1]
            ok = np.isfinite(last)
            if ok.any() and sweeps.shape[0] > 1:  # with one sweep the mean is the current sweep
                mw.last_curve.setData(f[ok], last[ok])
            else:
                mw.last_curve.setData([], [])
            finite = sweeps[np.isfinite(sweeps)]
            if finite.size:
                image = np.where(np.isfinite(sweeps), sweeps, np.nanmin(finite))
                low, high = float(np.min(finite)), float(np.max(finite))
                if high <= low:
                    high = low + 1e-9
                mw.map_image.setImage(image.T, autoLevels=False, levels=(low, high))
                mw.colorbar.setLevels((low, high))
                df = (f[-1] - f[0]) / (f.size - 1)
                mw.map_image.setRect(QtCore.QRectF(f[0] - df / 2, 0.5, f[-1] - f[0] + df, sweeps.shape[0]))
        else:
            mw.last_curve.setData([], [])
            mw.map_image.clear()

    @QtCore.Slot()
    def _fit_updated(self):
        mw = self._mw
        if mw is None:
            return
        fit = self._logic_con().fit
        if fit is None:
            mw.fit_curve.setData([], [])
            mw.fit_label.setText('No fit')
            return
        x, y = fit['curve']
        mw.fit_curve.setData(np.asarray(x) / 1e6, np.asarray(y))
        lines = [f'{mw.fit_combo.itemText(max(0, mw.fit_combo.findData(fit["model"])))}, '
                 f'{fit["sweeps"]} full sweep(s)']
        for name, (value, error) in fit['values'].items():
            label, _, unit = name.partition(' (')
            unit = unit.rstrip(')')
            if unit == 'Hz':
                scale, shown = (1e-6, 'MHz') if 'resonance' in label else (1e-3, 'kHz')
            else:
                scale, shown = 1.0, '%'
            text = f'{label}: {value * scale:.6g} {shown}' if 'resonance' in label else \
                f'{label}: {value * scale:.4g} {shown}'
            if error is not None and np.isfinite(error):
                text += f'  (+- {error * scale:.2g})'
            lines.append(text)
        mw.fit_label.setText('\n'.join(lines))
