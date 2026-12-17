# -*- coding: utf-8 -*-
"""
BocquelLab: one save name tag shared by the save fields of the lab GUIs (ODMR, pulsed, confocal scan, parameter sweep).

Typing in one of the linked line edits puts the same text into all the others, and a GUI opened later starts with
the last text typed. Clearing one field clears them all. The tag lives for the qudi session only (not saved to disk),
so a new session never silently reuses the name of an earlier experiment. GUI modules all run in the main thread,
so a plain module-level object is enough.

Usage in a GUI module:
    from qudi.gui.bocquellab.shared_save_tag import link_save_tag
    self._unlink_tag = link_save_tag(self._mw.save_nametag_lineedit)   # in on_activate
    self._unlink_tag()                                                   # in on_deactivate (before the window closes)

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

__all__ = ['link_save_tag', 'shared_save_tag']

import warnings

from PySide6 import QtCore, QtWidgets


class _SharedSaveTag(QtCore.QObject):
    sigTagChanged = QtCore.Signal(str)

    def __init__(self):
        super().__init__()
        self._tag = ''

    @property
    def tag(self):
        return self._tag

    def set_tag(self, tag):
        tag = str(tag)
        if tag != self._tag:
            self._tag = tag
            self.sigTagChanged.emit(tag)


_shared = None


def shared_save_tag():
    """ The session-wide save tag object (created on first use, in the GUI thread). """
    global _shared
    if _shared is None:
        _shared = _SharedSaveTag()
    return _shared


def link_save_tag(line_edit: QtWidgets.QLineEdit):
    """ Keep ``line_edit`` in step with the shared save tag. Returns a function that undoes the link (safe to call
    more than once; the link also ends by itself when the line edit is destroyed). """
    shared = shared_save_tag()
    if shared.tag:
        line_edit.setText(shared.tag)  # setText does not emit textEdited: no echo

    def from_user(text):
        shared.set_tag(text)

    def from_shared(text):
        try:
            if line_edit.text() != text:
                line_edit.setText(text)
        except RuntimeError:  # line edit already deleted by Qt
            unlink()

    linked = [True]

    def unlink(*_):
        if not linked[0]:
            return
        linked[0] = False
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)  # PySide warns when the line edit is already gone
            for signal, slot in ((shared.sigTagChanged, from_shared), (line_edit.textEdited, from_user)):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass

    line_edit.textEdited.connect(from_user)
    shared.sigTagChanged.connect(from_shared)
    line_edit.destroyed.connect(unlink)
    return unlink
