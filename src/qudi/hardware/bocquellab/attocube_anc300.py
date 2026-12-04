# -*- coding: utf-8 -*-
"""
Qudi hardware module for the attocube ANC300 piezo controller with ANM200 scanner modules, used to switch the
scanner axes between GND and DC-IN (the NI card drives the DC-IN inputs, see
bocquellab/attocube_ni_scanning_probe_interfuse.py). Standard console over Ethernet (telnet port 7230).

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

__all__ = ['AttocubeANC300']

import re
import socket
import time
from typing import Dict, Iterable, List, Optional

from qudi.core.configoption import ConfigOption
from qudi.core.module import Base
from qudi.util.mutex import Mutex


class AttocubeANC300(Base):
    """ attocube ANC300: switches ANM200 scanner axes between GND and DC-IN.

    Plain TCP socket to the standard console (port 7230, password, CR+LF, every answer ends with "OK" or
    "ERROR"); the console sends telnet negotiation bytes and an unterminated password prompt, so it is not
    opened through VISA. One short session per group of commands, no idle connection to time out.

    Safety: on activation and on deactivation every configured axis is put in GND (output connected to chassis
    ground, DC-IN off). DC-IN (mode inp, DC-IN on, AC-IN off) only on request, normally from the scanner
    interfuse once the NI output is at the start of its range. Only ANM200 modules are accepted (DC-IN gain 15;
    the ANC300 voltage limits do NOT apply to DC-IN, the NI output range is the only protection).

    Console: anc300.axis_states(), anc300.ground(), anc300.enable_dc_in()

    Example config for copy-paste:

    anc300:
        module.Class: 'bocquellab.attocube_anc300.AttocubeANC300'
        options:
            address: '192.168.0.5'
            axes: {x: 1, y: 2}  # scanner axis name -> ANC300 axis number (ANM200 only)
            port: 7230  # optional
            password: '123456'  # optional, ANC300 default
            timeout: 2.0  # optional, s
    """

    _address = ConfigOption(name='address', missing='error')
    _axes_config = ConfigOption(name='axes', missing='error')
    _port = ConfigOption(name='port', default=7230)
    _password = ConfigOption(name='password', default='123456')
    _timeout = ConfigOption(name='timeout', default=2.0)

    _MODULE_TYPE = 'ANM200'
    _IAC = re.compile(rb'\xff[\xfb-\xfe].|\xff[\xf0-\xfa]')  # telnet negotiation sequences

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = Mutex()
        self._axes = dict()
        self.controller_serial = ''
        self.axis_serials = dict()

    # ---------------------------------------------------------------- module lifecycle
    def on_activate(self):
        axes = {str(name): int(number) for name, number in dict(self._axes_config).items()}
        if not axes:
            raise ValueError('No axis configured in "axes".')
        if len(set(axes.values())) != len(axes):
            raise ValueError(f'Two scanner axes on the same ANC300 axis: {axes}')
        self._axes = axes
        with self._lock:
            with self._session() as ask:
                self.controller_serial = self._value(ask('getcser'))
                serials = {name: self._value(ask(f'getser {number}')) for name, number in axes.items()}
                wrong = {n: s for n, s in serials.items() if not s.startswith(self._MODULE_TYPE)}
                if wrong:
                    raise RuntimeError(f'ANC300 axes {wrong} are not {self._MODULE_TYPE} modules; refusing them.')
                self.axis_serials = serials
                self._ground(ask, axes.values())
        self.log.info(f'ANC300 {self.controller_serial} at {self._address}: axes {axes} '
                      f'({", ".join(serials.values())}) set to GND.')

    def on_deactivate(self):
        try:
            self.ground()
        except Exception:
            self.log.exception('Could not put the ANC300 scanner axes in GND. Check the front panel.')

    # ---------------------------------------------------------------- public methods
    @property
    def axes(self) -> Dict[str, int]:
        """ Scanner axis name -> ANC300 axis number. """
        return dict(self._axes)

    def axis_states(self) -> Dict[str, Dict[str, str]]:
        """ Mode, DC-IN, AC-IN, filter and output voltage of each configured axis, as read from the ANC300. """
        with self._lock:
            with self._session() as ask:
                return {name: self._read_axis(ask, number) for name, number in self._axes.items()}

    def ground(self, axes: Optional[Iterable[str]] = None) -> None:
        """ Put the given (default: all configured) axes in GND, DC-IN off. """
        numbers = self._numbers(axes)
        with self._lock:
            with self._session() as ask:
                self._ground(ask, numbers)
        self.log.info(f'ANC300 axes {numbers} in GND.')

    def enable_dc_in(self, axes: Optional[Iterable[str]] = None) -> None:
        """ Connect the given (default: all configured) axes to their DC-IN input: mode inp, AC-IN off, DC-IN on.
        The voltage at DC-IN (times 15) appears at the piezo at once: set the NI output first.
        Every axis is read back; on any failure all configured axes go back to GND and RuntimeError is raised.
        """
        numbers = self._numbers(axes)
        with self._lock:
            with self._session() as ask:
                try:
                    for number in numbers:
                        ask(f'setm {number} inp')
                        ask(f'setaci {number} off')
                        ask(f'setdci {number} on')
                    states = {number: self._read_axis(ask, number) for number in numbers}
                    bad = {n: s for n, s in states.items() if s['mode'] != 'inp' or s['dcin'] != 'on'}
                    if bad:
                        raise RuntimeError(f'ANC300 axes did not switch to DC-IN: {bad}')
                except Exception:
                    self._ground(ask, self._axes.values())
                    raise
        self.log.info(f'ANC300 axes {numbers} in INP with DC-IN on.')

    # ---------------------------------------------------------------- helpers
    def _numbers(self, axes: Optional[Iterable[str]]) -> List[int]:
        if axes is None:
            return list(self._axes.values())
        unknown = [a for a in axes if a not in self._axes]
        if unknown:
            raise ValueError(f'Unknown ANC300 axes {unknown}. Configured: {list(self._axes)}')
        return [self._axes[a] for a in axes]

    def _ground(self, ask, numbers: Iterable[int]) -> None:
        for number in numbers:
            ask(f'setm {number} gnd')  # disconnects the output first
            ask(f'setdci {number} off')

    def _read_axis(self, ask, number: int) -> Dict[str, str]:
        return {'mode': self._value(ask(f'getm {number}')),
                'dcin': self._value(ask(f'getdci {number}')),
                'acin': self._value(ask(f'getaci {number}')),
                'filter': self._value(ask(f'getfil {number}')),
                'output': self._value(ask(f'geto {number}'))}

    @staticmethod
    def _value(lines: List[str]) -> str:
        """ 'mode = gnd' -> 'gnd'; a bare line (serial numbers) is returned as is. """
        if not lines:
            return ''
        return lines[0].split('=', 1)[-1].strip()

    def _session(self):
        return _Anc300Session(self._address, int(self._port), str(self._password), float(self._timeout),
                              self._IAC)


class _Anc300Session:
    """ One console session: login, echo off, commands, exit. Use as a context manager that yields ask(cmd). """

    def __init__(self, address, port, password, timeout, iac_pattern):
        self._address = address
        self._port = port
        self._password = password
        self._timeout = timeout
        self._iac = iac_pattern
        self._sock = None
        self._buffer = b''

    def __enter__(self):
        try:
            self._sock = socket.create_connection((self._address, self._port), timeout=self._timeout)
        except OSError as err:
            raise ConnectionError(f'ANC300 not reachable at {self._address}:{self._port}: {err}') from err
        try:
            self._read_until(lambda text: 'Authorization code' in text)
            self._sock.sendall(self._password.encode('ascii') + b'\r\n')
            text = self._read_until(lambda t: t.rstrip().endswith('>') or 'fail' in t.lower()
                                    or t.count('Authorization code') > 1)
            if 'success' not in text:
                raise ConnectionError('ANC300 refused the console password.')
            self.ask('echo off')
        except Exception:
            self._close()
            raise
        return self.ask

    def __exit__(self, *exc):
        try:
            self._sock.sendall(b'exit\r\n')
        except OSError:
            pass
        self._close()
        return False

    def ask(self, command: str) -> List[str]:
        """ Send one command, return the data lines before "OK"; raise RuntimeError on "ERROR". """
        self._sock.sendall(command.encode('ascii') + b'\r\n')
        text = self._read_until(lambda t: re.search(r'^(OK|ERROR.*)\s*$', t, re.MULTILINE) is not None)
        lines = [line.strip() for line in text.splitlines()]
        lines = [line for line in lines if line and line != '>' and line != command]
        if any(line.startswith('ERROR') for line in lines):
            raise RuntimeError(f'ANC300 "{command}": {" | ".join(lines)}')
        return [line for line in lines if line != 'OK' and not line.startswith('>')]

    def _read_until(self, done) -> str:
        deadline = time.monotonic() + self._timeout
        data = self._buffer
        while True:
            text = self._iac.sub(b'', data).decode('ascii', 'replace')
            if done(text):
                self._buffer = b''
                return text
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f'No complete answer from the ANC300 within {self._timeout} s: {text!r}')
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError(f'ANC300 closed the connection: {text!r}')
            data += chunk

    def _close(self):
        try:
            if self._sock is not None:
                self._sock.close()
        finally:
            self._sock = None
