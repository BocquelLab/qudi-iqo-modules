# -*- coding: utf-8 -*-
"""
Qudi GUI module for the RFSoC microwave power calibration (bocquellab.rfsoc_power_calibration_logic).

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

__all__ = ['RFSoCPowerCalibrationGui']

import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from qudi.core.connector import Connector
from qudi.core.module import GuiBase
from qudi.util.colordefs import QudiPalettePale as palette

SETUP_ITEMS = [('dac', 'DAC'),
               ('port2', 'Port 2: DAC + amplifier + circulator 1->2 + attenuator'),
               ('port3_open', 'Port 3, port 2 open: DAC + amplifier + circulator + attenuator'),
               ('port3_antenna', 'Port 3, antenna on port 2: DAC + amplifier + circulator + attenuator')]
SETUP_NAMES = dict(SETUP_ITEMS)
COLORS = [palette.c1, palette.c2, palette.c3, palette.c4, palette.c5, palette.c6]
# gain axis (log): plain labels at 1, 2, 5 per decade, unlabelled minor ticks (positions in log10, as pyqtgraph wants)
GAIN_TICKS = [
    [(math.log10(v), str(v)) for v in (10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 32766)],
    [(math.log10(m * 10 ** e), '') for e in range(1, 5) for m in (3, 4, 6, 7, 8, 9) if m * 10 ** e < 32766],
]


def _finite(x, y):
    """ Only the points where x and y are finite (pyqtgraph in log mode does not draw curves with NaN). """
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    return x[ok], y[ok]


class RFSoCPowerCalibrationMainWindow(QtWidgets.QMainWindow):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('qudi: RFSoC microwave power calibration')
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main = QtWidgets.QHBoxLayout(central)

        # ------------------------------------------------ settings
        left_widget = QtWidgets.QWidget()
        left_widget.setMaximumWidth(450)
        left = QtWidgets.QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        main.addWidget(left_widget, 0)
        box = QtWidgets.QGroupBox('Setup')
        form = QtWidgets.QFormLayout(box)
        self.setup_combo = QtWidgets.QComboBox()
        for key, text in SETUP_ITEMS:
            self.setup_combo.addItem(text, key)
        form.addRow(self.setup_combo)
        self.att_chain_spin = self._spin(0, 60, 1, ' dB')
        form.addRow('Attenuator (port 2 / port 3):', self.att_chain_spin)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Frequency')
        grid = QtWidgets.QGridLayout(box)
        self.single_radio = QtWidgets.QRadioButton('One frequency')
        self.sweep_radio = QtWidgets.QRadioButton('Frequency sweep')
        self.frequency_spin = self._spin(10, 4900, 3, ' MHz')
        self.start_spin = self._spin(10, 4900, 3, ' MHz')
        self.stop_spin = self._spin(10, 4900, 3, ' MHz')
        self.step_spin = self._spin(0.001, 4000, 3, ' MHz')
        grid.addWidget(self.single_radio, 0, 0)
        grid.addWidget(self.frequency_spin, 0, 1)
        grid.addWidget(self.sweep_radio, 1, 0)
        grid.addWidget(QtWidgets.QLabel('start'), 2, 0)
        grid.addWidget(self.start_spin, 2, 1)
        grid.addWidget(QtWidgets.QLabel('stop'), 3, 0)
        grid.addWidget(self.stop_spin, 3, 1)
        grid.addWidget(QtWidgets.QLabel('step'), 4, 0)
        grid.addWidget(self.step_spin, 4, 1)
        self.nqz_combo = QtWidgets.QComboBox()
        self.nqz_combo.addItem('automatic (1 below fs/2, 2 above)', 0)
        self.nqz_combo.addItem('1', 1)
        self.nqz_combo.addItem('2', 2)
        grid.addWidget(QtWidgets.QLabel('Nyquist zone'), 5, 0)
        grid.addWidget(self.nqz_combo, 5, 1)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Power (generator gain, DAC units, full scale 32766)')
        grid = QtWidgets.QGridLayout(box)
        self.gain_single_radio = QtWidgets.QRadioButton('One gain')
        self.gain_sweep_radio = QtWidgets.QRadioButton('Gain sweep')
        self.gain_single_spin = self._int_spin()
        self.gain_start_spin = self._int_spin()
        self.gain_stop_spin = self._int_spin()
        self.gain_step_spin = self._int_spin()
        grid.addWidget(self.gain_single_radio, 0, 0)
        grid.addWidget(self.gain_single_spin, 0, 1)
        grid.addWidget(self.gain_sweep_radio, 1, 0)
        grid.addWidget(QtWidgets.QLabel('start'), 2, 0)
        grid.addWidget(self.gain_start_spin, 2, 1)
        grid.addWidget(QtWidgets.QLabel('stop'), 3, 0)
        grid.addWidget(self.gain_stop_spin, 3, 1)
        grid.addWidget(QtWidgets.QLabel('step'), 4, 0)
        grid.addWidget(self.gain_step_spin, 4, 1)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Measurement')
        form = QtWidgets.QFormLayout(box)
        self.average_spin = self._spin(0.1, 60, 1, ' s')
        self.settle_spin = self._spin(0, 60, 1, ' s')
        form.addRow('Average per point:', self.average_spin)
        form.addRow('Settle time:', self.settle_spin)
        self.fit_min_spin = self._int_spin()
        self.fit_max_spin = self._int_spin()
        fit_row = QtWidgets.QHBoxLayout()
        fit_row.addWidget(self.fit_min_spin)
        fit_row.addWidget(QtWidgets.QLabel('to'))
        fit_row.addWidget(self.fit_max_spin)
        tip = ('Gains of the linear fit in the chain setup: below, the detector reads high at its low end; above, '
               'the amplifier compresses. The DAC setup uses all usable points.')
        for widget in (self.fit_min_spin, self.fit_max_spin):
            widget.setToolTip(tip)
            widget.setMinimumWidth(70)
        form.addRow('Chain fit, gains:', fit_row)
        self.note_edit = QtWidgets.QLineEdit()
        self.note_edit.setPlaceholderText('saved in the file header')
        form.addRow('Note:', self.note_edit)
        self.limit_label = QtWidgets.QLabel('-')
        form.addRow('Gain limit:', self.limit_label)
        left.addWidget(box)

        box = QtWidgets.QGroupBox('Run')
        grid = QtWidgets.QGridLayout(box)
        self.start_button = QtWidgets.QPushButton('Start')
        self.stop_button = QtWidgets.QPushButton('Stop')
        grid.addWidget(self.start_button, 0, 0)
        grid.addWidget(self.stop_button, 0, 1)
        self.hold_spin = QtWidgets.QSpinBox()
        self.hold_spin.setRange(1, 32766)
        self.hold_spin.setPrefix('gain ')
        self.hold_button = QtWidgets.QPushButton('Continuous tone (until Stop)')
        tip = ('Plays this gain at the "one frequency" value until Stop, detector read every second (e.g. to measure '
               'the amplifier supply under load). Nothing saved.')
        self.hold_button.setToolTip(tip)
        self.hold_spin.setToolTip(tip)
        grid.addWidget(self.hold_spin, 1, 0)
        grid.addWidget(self.hold_button, 1, 1)
        self.state_label = QtWidgets.QLabel('Idle')
        self.state_label.setWordWrap(True)
        grid.addWidget(self.state_label, 2, 0, 1, 2)
        self.reading_label = QtWidgets.QLabel('-')
        font = QtGui.QFont()
        font.setPointSize(13)
        font.setBold(True)
        self.reading_label.setFont(font)
        grid.addWidget(self.reading_label, 3, 0, 1, 2)
        self.antenna_label = QtWidgets.QLabel('Antenna: -')
        self.antenna_label.setFont(font)
        self.antenna_label.setToolTip('Power sent to circulator port 2 (antenna): port 2 = measured point; port 3 '
                                      'with port 2 open = measured point + circulator pass loss; antenna on port 2: '
                                      'from the last port 2 / port 3 (open) measurement, with the reflected power, '
                                      'return loss and absorbed power')
        grid.addWidget(self.antenna_label, 4, 0, 1, 2)
        self.reference_label = QtWidgets.QLabel('DAC reference: none')
        self.reference_label.setWordWrap(True)
        grid.addWidget(self.reference_label, 5, 0, 1, 2)
        left.addWidget(box)
        left.addStretch(1)

        # ------------------------------------------------ plots and results
        right = QtWidgets.QVBoxLayout()
        main.addLayout(right, 1)
        plots = QtWidgets.QGridLayout()
        right.addLayout(plots, 4)
        self.power_plot = pg.PlotWidget(title='Power')
        self.antenna_plot = pg.PlotWidget(title='Power at the antenna (chain)')
        self.compression_plot = pg.PlotWidget(title='Compression')
        self.path_plot = pg.PlotWidget(title='Amplifier path gain')
        for i, plot in enumerate((self.power_plot, self.antenna_plot, self.compression_plot, self.path_plot)):
            plot.showGrid(x=True, y=True, alpha=0.3)
            plot.getAxis('left').enableAutoSIPrefix(False)
            plot.getAxis('bottom').enableAutoSIPrefix(False)
            plots.addWidget(plot, i // 2, i % 2)
        self.power_plot.addLegend(offset=(5, 5))
        self.antenna_plot.addLegend(offset=(5, 5))
        self.antenna_plot.setLabel('left', 'antenna estimate (dBm)')
        self.compression_plot.setLabel('left', 'measured - linear fit (dB)')
        self.path_plot.setLabel('left', 'chain - DAC (dB)')
        self.summary_text = QtWidgets.QPlainTextEdit()
        self.summary_text.setReadOnly(True)
        self.summary_text.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        right.addWidget(self.summary_text, 2)
        self.resize(1500, 950)

    @staticmethod
    def _int_spin():
        spin = QtWidgets.QSpinBox()
        spin.setRange(1, 32766)
        spin.setMinimumWidth(110)
        return spin

    @staticmethod
    def _spin(low, high, decimals, suffix):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setDecimals(decimals)
        spin.setSuffix(suffix)
        spin.setMinimumWidth(110)
        return spin


class RFSoCPowerCalibrationGui(GuiBase):
    """ Window of the RFSoC power calibration: setup (DAC, port 2, port 3 with port 2 open, port 3 with the
    antenna), one frequency or a frequency sweep, gains, live plots, power sent to the antenna, reflected power and
    return loss. Asks for the cables before the measurement.

    Example config for copy-paste:

    rfsoc_power_calibration_gui:
        module.Class: 'bocquellab.rfsoc_power_calibration.rfsoc_power_calibration_gui.RFSoCPowerCalibrationGui'
        connect:
            calibration_logic: rfsoc_power_calibration_logic
    """

    _logic_con = Connector(name='calibration_logic', interface='RFSoCPowerCalibrationLogic')

    sigSettings = QtCore.Signal(dict)
    sigStart = QtCore.Signal()
    sigStop = QtCore.Signal()
    sigHold = QtCore.Signal()
    sigContinue = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._mw = None

    def on_activate(self):
        logic = self._logic_con()
        self._mw = mw = RFSoCPowerCalibrationMainWindow()
        self._apply_settings(logic.settings)
        mw.limit_label.setText(f'{logic.gain_limit} (max_gain of rfsoc_microwave / rfsoc_board)')
        self._show_reference(logic.dac_reference)
        self._update_state(logic.state, 'Idle')
        self._summary_done = logic.summary or ''
        result = logic.result
        if result is not None:
            self._update_result(result)
        self._show_summary(self._summary_done)

        for signal in (mw.single_radio.toggled, mw.gain_single_radio.toggled, mw.setup_combo.currentIndexChanged,
                       mw.gain_start_spin.valueChanged, mw.gain_stop_spin.valueChanged, mw.gain_step_spin.valueChanged,
                       mw.gain_single_spin.valueChanged,
                       mw.start_spin.valueChanged, mw.stop_spin.valueChanged, mw.step_spin.valueChanged):
            signal.connect(lambda *_: self._update_enabled())
        mw.start_button.clicked.connect(self._start_clicked)
        mw.stop_button.clicked.connect(self.sigStop.emit)
        mw.hold_button.clicked.connect(self._hold_clicked)
        queued = QtCore.Qt.ConnectionType.QueuedConnection
        self.sigSettings.connect(logic.set_settings, queued)
        self.sigStart.connect(logic.start_measurement, queued)
        self.sigStop.connect(logic.stop_measurement, queued)
        self.sigHold.connect(logic.start_hold, queued)
        self.sigContinue.connect(logic.continue_measurement, queued)
        logic.sigStateChanged.connect(self._update_state, queued)
        logic.sigCablingRequest.connect(self._cabling_request, queued)
        logic.sigResultUpdated.connect(self._update_result, queued)
        logic.sigReading.connect(self._update_reading, queued)
        logic.sigSummary.connect(self._update_summary, queued)
        self._update_enabled()
        self.show()

    def on_deactivate(self):
        logic = self._logic_con()
        for signal, slot in ((logic.sigStateChanged, self._update_state),
                             (logic.sigCablingRequest, self._cabling_request),
                             (logic.sigResultUpdated, self._update_result),
                             (logic.sigReading, self._update_reading),
                             (logic.sigSummary, self._update_summary)):
            signal.disconnect(slot)
        for signal in (self.sigSettings, self.sigStart, self.sigStop, self.sigHold, self.sigContinue):
            signal.disconnect()
        self._mw.close()
        self._mw = None

    def show(self):
        self._mw.show()
        self._mw.raise_()
        self._mw.activateWindow()

    # ---------------------------------------------------------------- settings
    def _apply_settings(self, s):
        mw = self._mw
        mw.setup_combo.setCurrentIndex(max(0, mw.setup_combo.findData(s['setup'])))
        mw.att_chain_spin.setValue(s['attenuation_chain'])
        (mw.sweep_radio if s['mode'] == 'sweep' else mw.single_radio).setChecked(True)
        mw.frequency_spin.setValue(s['frequency'] / 1e6)
        mw.start_spin.setValue(s['sweep_start'] / 1e6)
        mw.stop_spin.setValue(s['sweep_stop'] / 1e6)
        mw.step_spin.setValue(s['sweep_step'] / 1e6)
        mw.nqz_combo.setCurrentIndex(max(0, mw.nqz_combo.findData(int(s['nyquist_zone']))))
        (mw.gain_sweep_radio if s['gain_mode'] == 'sweep' else mw.gain_single_radio).setChecked(True)
        mw.gain_single_spin.setValue(int(s['gain_single']))
        mw.gain_start_spin.setValue(int(s['gain_start']))
        mw.gain_stop_spin.setValue(int(s['gain_stop']))
        mw.gain_step_spin.setValue(int(s['gain_step']))
        mw.average_spin.setValue(s['average'])
        mw.settle_spin.setValue(s['settle'])
        mw.hold_spin.setValue(int(s['hold_gain']))
        mw.fit_min_spin.setValue(int(s['fit_min_chain']))
        mw.fit_max_spin.setValue(int(s['fit_max_chain']))
        mw.note_edit.setText(s['note'])

    def _collect_settings(self):
        mw = self._mw
        return dict(setup=mw.setup_combo.currentData(),
                    attenuation_chain=mw.att_chain_spin.value(),
                    mode='single' if mw.single_radio.isChecked() else 'sweep',
                    frequency=mw.frequency_spin.value() * 1e6, sweep_start=mw.start_spin.value() * 1e6,
                    sweep_stop=mw.stop_spin.value() * 1e6, sweep_step=mw.step_spin.value() * 1e6,
                    gain_mode='single' if mw.gain_single_radio.isChecked() else 'sweep',
                    gain_single=mw.gain_single_spin.value(), gain_start=mw.gain_start_spin.value(),
                    gain_stop=mw.gain_stop_spin.value(), gain_step=mw.gain_step_spin.value(),
                    nyquist_zone=int(mw.nqz_combo.currentData()),
                    average=mw.average_spin.value(), settle=mw.settle_spin.value(), hold_gain=mw.hold_spin.value(),
                    fit_min_chain=mw.fit_min_spin.value(), fit_max_chain=mw.fit_max_spin.value(),
                    note=mw.note_edit.text())

    @QtCore.Slot()
    def _start_clicked(self):
        settings = self._collect_settings()
        if settings is not None:
            self._summary_done = ''
            self._mw.summary_text.clear()
            self.sigSettings.emit(settings)
            self.sigStart.emit()

    @QtCore.Slot()
    def _hold_clicked(self):
        settings = self._collect_settings()
        if settings is not None:
            self.sigSettings.emit(settings)
            self.sigHold.emit()

    # ---------------------------------------------------------------- updates from the logic
    @QtCore.Slot()
    def _update_enabled(self, *_):
        mw = self._mw
        idle = mw.start_button.isEnabled()
        single = mw.single_radio.isChecked()
        mw.frequency_spin.setEnabled(idle and single)
        for widget in (mw.start_spin, mw.stop_spin, mw.step_spin):
            widget.setEnabled(idle and not single)
        one_gain = mw.gain_single_radio.isChecked()
        mw.gain_single_spin.setEnabled(idle and one_gain)
        for widget in (mw.gain_start_spin, mw.gain_stop_spin, mw.gain_step_spin):
            widget.setEnabled(idle and not one_gain)

    @QtCore.Slot(str, str)
    def _update_state(self, state, message):
        mw = self._mw
        idle = state == 'idle'
        for widget in (mw.start_button, mw.hold_button, mw.setup_combo, mw.att_chain_spin,
                       mw.single_radio, mw.sweep_radio, mw.gain_single_radio, mw.gain_sweep_radio, mw.nqz_combo,
                       mw.average_spin, mw.settle_spin, mw.hold_spin, mw.note_edit, mw.fit_min_spin,
                       mw.fit_max_spin):
            widget.setEnabled(idle)
        mw.stop_button.setEnabled(not idle)
        mw.state_label.setText(f'{state}: {message}' if not idle else message)
        self._update_enabled()
        if idle:
            self._show_reference(self._logic_con().dac_reference)

    @QtCore.Slot(str, str)
    def _cabling_request(self, setup, text):
        box = QtWidgets.QMessageBox(self._mw)
        box.setWindowTitle('Cables - ' + SETUP_NAMES.get(setup, setup).split(':')[0])
        box.setIcon(QtWidgets.QMessageBox.Icon.Information)
        box.setText(text + '\n\nClick OK when the cables are connected.')
        box.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Ok |
                               QtWidgets.QMessageBox.StandardButton.Cancel)
        if box.exec() == QtWidgets.QMessageBox.StandardButton.Ok:
            self.sigContinue.emit()
        else:
            self.sigStop.emit()

    @QtCore.Slot(float, float, float, float, float)
    def _update_reading(self, volts, detector, point, sent, reflected):
        mw = self._mw
        low, high = self._logic_con().detector_range
        hint = '' if low <= detector <= high else ('\n(below the detector range)' if detector < low else
                                                    '\n(above the detector range)')
        mw.reading_label.setText(f'{volts:.3f} V   detector {detector:+.2f} dBm   point {point:+.2f} dBm{hint}')
        if math.isfinite(reflected):
            text = f'Reflected: {reflected:+.2f} dBm'
            if math.isfinite(sent):
                absorbed = 10 ** (sent / 10) - 10 ** (reflected / 10)
                text = (f'Sent {sent:+.2f} dBm, reflected {reflected:+.2f} dBm\nreturn loss {sent - reflected:.1f} dB, '
                        f'absorbed {absorbed:.1f} mW')
            mw.antenna_label.setText(text)
        elif math.isfinite(sent):
            mw.antenna_label.setText(f'To the antenna: {sent:+.2f} dBm = {10 ** (sent / 10):.1f} mW')
        else:
            mw.antenna_label.setText('Antenna: -')

    @QtCore.Slot(str)
    def _update_summary(self, text):
        mw = self._mw
        previous = getattr(self, '_summary_done', '')
        self._summary_done = (previous + '\n\n' if previous else '') + text
        self._show_summary(self._summary_done)

    def _show_summary(self, text):
        mw = self._mw
        mw.summary_text.setPlainText(text)
        mw.summary_text.verticalScrollBar().setValue(mw.summary_text.verticalScrollBar().maximum())

    def _show_reference(self, reference):
        def describe(ref):
            f = np.array(ref['freq_hz']) / 1e6
            return f'{ref["date"]}, ' + (f'{f.min():g} MHz' if np.ptp(f) == 0 else f'{f.min():g}-{f.max():g} MHz')

        text = ('DAC reference: ' + describe(reference) if reference else
                'DAC reference: none yet (measure "DAC" first)')
        forward = self._logic_con().forward_reference
        text += ('\nPower sent (for the antenna setup): ' + forward['setup'] + ', ' + describe(forward) if forward
                 else '\nPower sent: none yet (measure "Port 2" or "Port 3, port 2 open")')
        self._mw.reference_label.setText(text)

    @QtCore.Slot(dict)
    def _update_result(self, a):
        mw = self._mw
        done = getattr(self, '_summary_done', '')
        self._show_summary((done + '\n\n' if done else '') + '(live, updated after each point)\n'
                           + '\n'.join(a['summary']))
        sweep = a['mode'] == 'sweep'
        all_plots = (mw.power_plot, mw.antenna_plot, mw.compression_plot, mw.path_plot)
        for plot in all_plots:
            plot.clear()
            plot.setLogMode(x=not sweep, y=False)
            plot.getAxis('bottom').setTicks(None if sweep else GAIN_TICKS)
            plot.setLabel('bottom', 'frequency (MHz)' if sweep else 'generator gain (DAC units)')
            legend = plot.plotItem.legend
            if legend is not None:
                legend.clear()
        setup = a['setup']
        antenna_setup = setup == 'port3_antenna'
        mw.power_plot.setLabel('left', 'DAC_B output (dBm)' if setup == 'dac' else 'measured point (dBm)')
        mw.power_plot.setTitle('DAC_B power' if setup == 'dac' else 'Power at the detector side')
        sent = a.get('antenna') is not None
        mw.antenna_plot.setLabel('left', 'dBm')
        if antenna_setup:
            mw.antenna_plot.setTitle('Power absorbed by the antenna' if sweep else 'Antenna: sent, reflected, absorbed')
        else:
            mw.antenna_plot.setTitle('Power sent to the antenna (port 2)' if sent else
                                     'Power sent to the antenna (port 2 / port 3 setups)')
        mw.compression_plot.setLabel('left', 'return loss (dB)' if antenna_setup else 'measured - linear fit (dB)')
        mw.path_plot.setLabel('left', 'port 2 - DAC (dB)')

        def curve(plot, x, y, color, name=None, lines=True, symbol='o', size=5):
            plot.plot(*_finite(x, y), pen=pg.mkPen(color, width=2) if lines else None, symbol=symbol,
                      symbolSize=size, symbolBrush=color, name=name)

        if sweep:
            x = a['x'] / 1e6
            n_gains = len(a['gains'])
            cmap = pg.colormap.get('viridis')
            for j, g in enumerate(a['gains']):
                if n_gains <= len(COLORS):
                    color = COLORS[j % len(COLORS)]
                else:
                    color = cmap.map(j / max(1, n_gains - 1), mode='qcolor')
                name = f'gain {g}' if n_gains <= len(COLORS) or j in (0, n_gains - 1) else None
                curve(mw.power_plot, x, a['power'][:, j], color, name, size=4)
                if antenna_setup:
                    curve(mw.antenna_plot, x, a['absorbed'][:, j], color, name, size=4)
                    curve(mw.compression_plot, x, a['return_loss'][:, j], color, name, size=4)
                    curve(mw.compression_plot, x, a['rl_lower'][:, j], color, lines=False, symbol='t1', size=9)
                elif sent:
                    curve(mw.antenna_plot, x, a['antenna'][:, j], color, name, size=4)
            if antenna_setup:
                mw.compression_plot.setTitle('Return loss of the antenna (sent - reflected)')
            else:
                curve(mw.compression_plot, x, a['compression'], palette.c1)
                mw.compression_plot.setTitle(f'Compression at gain {a["top_gain"]}')
            curve(mw.path_plot, x, a['path_gain'], palette.c2)
            mw.path_plot.setTitle(f'Gain DAC -> port 2 (gain {a["path_gain_at"]})')
            for plot in all_plots:
                plot.addItem(pg.InfiniteLine(a['fs'] / 2e6, angle=90, pen=pg.mkPen('r', style=QtCore.Qt.PenStyle.DotLine)))
        else:
            x = a['x']
            if len(x):
                curve(mw.power_plot, x, a['point'], palette.c1, 'measured', lines=False, size=7)
                g = np.logspace(0, math.log10(32766), 60)
                g = g[g >= x.min() / 2]
                if math.isfinite(a['offset']):
                    mw.power_plot.plot(g, a['offset'] + 20 * np.log10(g), pen=pg.mkPen(palette.c2, width=1),
                                       name=f'fit: P (dBm) = {a["offset"]:.2f} + 20 log10(gain)')
                if antenna_setup:
                    curve(mw.antenna_plot, x, a['antenna'], palette.c2, 'sent (reference measurement)', symbol='s')
                    curve(mw.antenna_plot, x, a['reflected'], palette.c4, 'reflected', lines=False, symbol='t', size=8)
                    curve(mw.antenna_plot, x, a['absorbed'], palette.c3, 'absorbed', lines=False, size=7)
                    curve(mw.compression_plot, x, a['return_loss'], palette.c1, 'measured')
                    curve(mw.compression_plot, x, a['rl_lower'], palette.c1, 'more than (reflection below the '
                          'detector range)', lines=False, symbol='t1', size=10)
                    mw.compression_plot.setTitle('Return loss of the antenna (sent - reflected)')
                else:
                    if sent:
                        curve(mw.antenna_plot, x, a['antenna'], palette.c3, 'measured', lines=False, size=7)
                        if math.isfinite(a['offset']):
                            shift = a['forward_shift']
                            mw.antenna_plot.plot(g, a['offset'] + shift + 20 * np.log10(g),
                                                 pen=pg.mkPen(palette.c2, width=1),
                                                 name=f'fit: P (dBm) = {a["offset"] + shift:.2f} + 20 log10(gain)')
                    curve(mw.compression_plot, x, a['compression'], palette.c1)
                    mw.compression_plot.setTitle('Compression')
                curve(mw.path_plot, x, a['path_gain'], palette.c2)
                mw.path_plot.setTitle('Gain DAC -> port 2')
            if math.isfinite(a['floor']):
                mw.power_plot.addItem(pg.InfiniteLine(a['floor'], angle=0,
                                                      pen=pg.mkPen('gray', style=QtCore.Qt.PenStyle.DotLine)))
        if setup in ('port2', 'port3_open'):
            lo, hi = self._logic_con().amplifier_gain_range
            region = pg.LinearRegionItem((lo, hi), orientation='horizontal', movable=False,
                                         brush=pg.mkBrush(255, 165, 0, 30))
            mw.path_plot.addItem(region)
        if not antenna_setup:
            mw.compression_plot.addItem(pg.InfiniteLine(0, angle=0, pen=pg.mkPen('gray')))
        for plot in all_plots:
            plot.enableAutoRange()
