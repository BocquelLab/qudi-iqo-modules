# -*- coding: utf-8 -*-
"""
Lab version of the confocal scanner GUI: never moves the scanner by itself (neither at start-up nor after a scan, the
scanner hardware keeps its own position, see hardware/bocquellab/attocube_ni_scanning_probe_interfuse.py), and shows
the backward scan images on request.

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

from qudi.gui.scanning.scannergui import ScannerGui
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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._direction_boxes = dict()  # scan axes -> QComboBox
        self._last_scan_data = dict()  # scan axes -> (forward ScanData, backward ScanData or None)

    def on_deactivate(self):
        super().on_deactivate()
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

    def scan_state_updated(self, is_running, scan_data=None, back_scan_data=None, caller_id=None):
        super().scan_state_updated(is_running, scan_data, back_scan_data, caller_id)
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
        box = QtWidgets.QComboBox()
        box.addItems([self._FORWARD, self._BACKWARD])
        box.setToolTip('Show the forward or the backward (back scan) image. Backward is mirrored along the fast '
                       'axis to the orientation of the forward image.')
        box.setEnabled(False)
        box.currentIndexChanged.connect(lambda _index, ax=axes: self._show_scan_image(ax))
        dockwidget.scan_widget.layout().addWidget(box, 0, 5)
        self._direction_boxes[axes] = box

    def _remove_scan_dockwidget(self, axes):
        self._direction_boxes.pop(tuple(axes), None)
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

    def _dockwidget(self, axes):
        axes = tuple(axes)
        return self.scan_2d_dockwidgets.get(axes, self.scan_1d_dockwidgets.get(axes))
