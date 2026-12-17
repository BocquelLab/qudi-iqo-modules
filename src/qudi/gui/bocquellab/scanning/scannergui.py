# -*- coding: utf-8 -*-
"""
Lab version of the confocal scanner GUI: never moves the scanner by itself (neither at start-up nor after a scan, the
scanner hardware keeps its own position, see hardware/bocquellab/attocube_ni_scanning_probe_interfuse.py), and shows
the backward scan images on request, and saves scans by itself on request ("auto-save" box of each scan).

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

__all__ = ['BocquelLabScannerGui']

from typing import Optional

import numpy as np
from PySide6 import QtCore, QtWidgets

from qudi.core.statusvariable import StatusVar
from qudi.gui.scanning.scannergui import ScannerGui
from qudi.gui.bocquellab.shared_save_tag import link_save_tag
from qudi.interface.scanning_probe_interface import ScanData


class BocquelLabScannerGui(ScannerGui):
    """ Upstream ScannerGui with three differences:

    - The GUI never moves the scanner by itself. Upstream moves it to the target it had when a scan started, both
      when the GUI opens (restore_history) and after every finished scan (the scan enters the history, and the
      history restore sets the target). Here history entries only show images; the scanner stays where the scan
      ended, and the target fields and crosshairs are updated to that position when a scan ends.
      Consequence: the history back / forward buttons also only show the images, they do not move the scanner.
    - Every scan image (1D and 2D) has a Forward / Backward selector. Backward shows the image of the back scan,
      mirrored along the fast axis so that it has the orientation of the forward image (the back line runs from the
      end of the range to its start). Greyed out while there is no back scan image.
    - Position fields (target, scan range): use the existing option default_position_unit_prefix, e.g. 'u' to read
      a number typed without unit as um.
    - "auto-save" box in every scan dock: a scan of that dock started with its own scan button is saved (as its save
      button does, with its save name) when it ends, finished or stopped. Optimizer scans are never saved.

    Example config for copy-paste:

    scanner_gui:
        module.Class: 'bocquellab.scanning.scannergui.BocquelLabScannerGui'
        options:
            default_position_unit_prefix: 'u'  # optional: numbers typed without unit are in um
        connect:
            scanning_logic: scanning_probe_logic
            data_logic: scanning_data_logic
            optimize_logic: scanning_optimize_logic
    """

    _FORWARD = 'Forward'
    _BACKWARD = 'Backward'

    _auto_save_axes = StatusVar(name='auto_save_axes', default=list())  # scan axes ('xy', 'z', ...) with auto-save

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._direction_boxes = dict()  # scan axes -> QComboBox
        self._last_scan_data = dict()  # scan axes -> (forward ScanData, backward ScanData or None)
        self._unlink_save_tags = dict()  # scan axes -> unlink function of its save tag field
        self._auto_save_boxes = dict()  # scan axes -> QCheckBox
        self._auto_save_running = set()  # scan axes whose running scan was started here with auto-save on
        self._auto_save_pending = set()  # scan axes whose ended scan waits for its history entry to be saved

    def on_deactivate(self):
        for unlink in self._unlink_save_tags.values():
            unlink()
        self._unlink_save_tags.clear()
        self._store_auto_save_axes()
        self._auto_save_running.clear()
        self._auto_save_pending.clear()
        super().on_deactivate()
        self._auto_save_boxes.clear()
        self._direction_boxes.clear()
        self._last_scan_data.clear()

    def restore_history(self):
        """ For all axes, restore the last taken image; then show the latest scan. Never moves the scanner. """
        data_logic = self._data_logic()
        for axes in list(self.scan_1d_dockwidgets) + list(self.scan_2d_dockwidgets):
            data_logic.restore_from_history(axes, set_target=False)
        data_logic.restore_from_history(set_target=False)

    @QtCore.Slot(ScanData, ScanData, int)
    def _update_from_history(self, scan_data: ScanData, back_scan_data: Optional[ScanData], set_target: bool):
        """ Show a history entry; never move the scanner (also not after a new scan entered the history). """
        super()._update_from_history(scan_data, back_scan_data, False)
        axes = tuple(scan_data.settings.axes) if scan_data is not None else None
        if set_target and axes in self._auto_save_pending:  # set_target: a new entry, not browsing the history
            self._auto_save_pending.discard(axes)
            # PySide may deliver this slot in the data logic's thread; the save opens the "Saving..." dialog, which
            # must be created in the GUI thread: run it there (main window as context object)
            QtCore.QTimer.singleShot(0, self._mw, lambda ax=axes: self._auto_save_scan(ax))

    def _auto_save_scan(self, axes):
        if self._mw is None or axes not in self._auto_save_boxes:
            return
        self.log.info(f'Scan {"".join(axes)} ended: auto-save.')
        self.save_scan_data(axes)

    def scan_state_updated(self, is_running, scan_data=None, back_scan_data=None, caller_id=None):
        super().scan_state_updated(is_running, scan_data, back_scan_data, caller_id)
        if scan_data is not None and caller_id is self.module_uuid:
            axes = tuple(scan_data.settings.axes)
            box = self._auto_save_boxes.get(axes)
            if is_running:
                if box is not None and box.isChecked():
                    self._auto_save_running.add(axes)
            elif axes in self._auto_save_running:
                # saved when the data logic has entered this scan in its history (_update_from_history): the scan
                # logic sends the history entry only after this "scan ended" signal
                self._auto_save_running.discard(axes)
                self._auto_save_pending.add(axes)
        elif not is_running and scan_data is None:
            self._auto_save_running.clear()  # scan did not start
        if not is_running:
            # the scanner stays where the scan ended: show that target (crosshairs, target fields)
            try:
                self.scanner_target_updated()
            except Exception:
                self.log.exception('Could not read the scanner target after the scan.')

    # ---------------------------------------------------------------- forward / backward images
    def _add_scan_dockwidget(self, axes):
        super()._add_scan_dockwidget(axes)
        axes = tuple(axes)
        dockwidget = self._dockwidget(axes)
        if dockwidget is None or axes in self._direction_boxes:
            return
        self._unlink_save_tags[axes] = link_save_tag(dockwidget.scan_widget.save_nametag_lineedit)
        auto_save = QtWidgets.QCheckBox('auto-save')
        auto_save.setChecked(''.join(axes) in self._auto_save_axes)
        auto_save.setToolTip('Save this scan (as the save button, with this save name) when a scan started with this '
                             'dock\'s scan button ends, finished or stopped.')
        auto_save.toggled.connect(lambda _checked: self._store_auto_save_axes())
        dockwidget.scan_widget.layout().addWidget(auto_save, 0, 6)
        self._auto_save_boxes[axes] = auto_save
        box = QtWidgets.QComboBox()
        box.addItems([self._FORWARD, self._BACKWARD])
        box.setToolTip('Show the forward or the backward (back scan) image. Backward is mirrored along the fast '
                       'axis to the orientation of the forward image.')
        box.setEnabled(False)
        box.currentIndexChanged.connect(lambda _index, ax=axes: self._show_scan_image(ax))
        dockwidget.scan_widget.layout().addWidget(box, 0, 5)
        self._direction_boxes[axes] = box

    def _remove_scan_dockwidget(self, axes):
        unlink = self._unlink_save_tags.pop(tuple(axes), None)
        if unlink is not None:
            unlink()
        self._direction_boxes.pop(tuple(axes), None)
        self._auto_save_boxes.pop(tuple(axes), None)
        self._auto_save_running.discard(tuple(axes))
        self._auto_save_pending.discard(tuple(axes))
        self._last_scan_data.pop(tuple(axes), None)
        super()._remove_scan_dockwidget(axes)

    def _update_scan_data(self, scan_data: ScanData, back_scan_data: Optional[ScanData]):
        super()._update_scan_data(scan_data, back_scan_data)
        axes = tuple(scan_data.settings.axes)
        self._last_scan_data[axes] = (scan_data, back_scan_data)
        box = self._direction_boxes.get(axes)
        if box is not None:
            has_back = back_scan_data is not None and back_scan_data.data is not None
            box.setEnabled(has_back)
            if box.currentText() == self._BACKWARD:
                self._show_scan_image(axes)

    def _show_scan_image(self, axes):
        dockwidget = self._dockwidget(axes)
        box = self._direction_boxes.get(axes)
        forward, backward = self._last_scan_data.get(axes, (None, None))
        if dockwidget is None or box is None or forward is None:
            return
        if box.currentText() == self._BACKWARD:
            if backward is None or backward.data is None:
                box.blockSignals(True)
                box.setCurrentText(self._FORWARD)
                box.blockSignals(False)
                box.setEnabled(False)
            else:
                dockwidget.scan_widget.set_scan_data(self._mirrored(backward))
                return
        dockwidget.scan_widget.set_scan_data(forward)

    @staticmethod
    def _mirrored(back_scan_data: ScanData) -> ScanData:
        """ Back scan data with the fast axis (axis 0) reversed: index 0 is then the start of the range. """
        mirrored = back_scan_data.copy()
        mirrored.data = {ch: np.flip(np.asarray(values), axis=0) for ch, values in back_scan_data.data.items()}
        return mirrored

    def _store_auto_save_axes(self):
        if self._auto_save_boxes:
            self._auto_save_axes = sorted(''.join(ax) for ax, box in self._auto_save_boxes.items() if box.isChecked())

    def _dockwidget(self, axes):
        axes = tuple(axes)
        return self.scan_2d_dockwidgets.get(axes, self.scan_1d_dockwidgets.get(axes))
