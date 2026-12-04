# -*- coding: utf-8 -*-
"""
Lab version of the confocal scanner GUI: at start-up it reloads the last scan images without moving the scanner
(the scanner hardware restores its own last position, see hardware/bocquellab/attocube_ni_scanning_probe_interfuse.py).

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

from qudi.gui.scanning.scannergui import ScannerGui


class BocquelLabScannerGui(ScannerGui):
    """ Upstream ScannerGui; only difference: opening the GUI does not move the scanner.

    Upstream restore_history() shows the last image of every scan and then moves the scanner to the target it had
    when the latest scan started, which overrode the position the scanner hardware had just restored. Here the
    images are restored with set_target=False. The history back / forward buttons still move the scanner to the
    start target of the scan they show (explicit user action, unchanged).

    Example config for copy-paste:

    scanner_gui:
        module.Class: 'bocquellab.scanning.scannergui.BocquelLabScannerGui'
        connect:
            scanning_logic: scanning_probe_logic
            data_logic: scanning_data_logic
            optimize_logic: scanning_optimize_logic
    """

    def restore_history(self):
        """ For all axes, restore the last taken image; then show the latest scan. Never moves the scanner. """
        data_logic = self._data_logic()
        for axes in list(self.scan_1d_dockwidgets) + list(self.scan_2d_dockwidgets):
            data_logic.restore_from_history(axes, set_target=False)
        data_logic.restore_from_history(set_target=False)
