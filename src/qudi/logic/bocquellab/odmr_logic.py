# -*- coding: utf-8 -*-
"""
BocquelLab extension of qudi's ODMR logic (qudi.logic.odmr_logic): after every action of this logic
that changes the microwave source (CW on/off, scan start/stop) and at activation, the actual
frequency, power and RF output state are read back from the source and sent to the GUI
(sigMicrowaveReadback). There is no periodic polling. Also forwards a settle time chosen in the GUI
to the data scanner. Fit results carry the contrast (amplitude / offset in percent) and the full
width at half maximum of each line, with their errors (one per line for multi-line fits), shown in the
fit dock and saved with the data. Everything else is inherited unchanged.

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

__all__ = ['BocquelLabOdmrLogic', 'ContrastFitContainer', 'fit_contrasts', 'fit_fwhms', 'fit_derived',
           'format_derived']

import datetime as dt
import math
import re
from typing import Optional, Dict

import numpy as np
from PySide6 import QtCore

from qudi.core.statusvariable import StatusVar
from qudi.logic.odmr_logic import OdmrLogic
from qudi.util.datafitting import FitContainer
from qudi.util.units import ScaledFloat

_AMPLITUDE = re.compile(r'amplitude(_\d+)?$')
_SIGMA = re.compile(r'sigma(_\d+)?$')
# FWHM / sigma of the qudi line shapes: Lorentzian sigma = half width at half maximum,
# Gaussian sigma = standard deviation
_FWHM_PER_SIGMA = (('Lorentzian', 2.0), ('Gaussian', 2.0 * math.sqrt(2.0 * math.log(2.0))))


def fit_contrasts(fit_result) -> Dict[str, tuple]:
    """ Contrast of each fitted line: 100 * amplitude / offset (%), signed (negative for a dip), with its
    standard error from the fit covariance. {'contrast': (value, error)} for one line, 'contrast_1', ...
    for multi-line models. Empty if the model has no offset or the offset is 0.
    """
    params = fit_result.params
    if 'offset' not in params:
        return dict()
    offset = params['offset']
    o = float(offset.value)
    if o == 0 or not math.isfinite(o):
        return dict()
    var_names = list(getattr(fit_result, 'var_names', None) or [])
    covar = getattr(fit_result, 'covar', None)

    def stderr(param):
        if not param.vary:
            return 0.0
        return float('nan') if param.stderr is None else float(param.stderr)

    def covariance(a, b):
        if covar is None or a not in var_names or b not in var_names:
            return 0.0
        return float(covar[var_names.index(a), var_names.index(b)])

    contrasts = dict()
    for name in sorted(n for n in params if _AMPLITUDE.match(n)):
        a = float(params[name].value)
        sa, so = stderr(params[name]), stderr(offset)
        variance = (sa / o) ** 2 + (a * so / o ** 2) ** 2 - 2 * a / o ** 3 * covariance(name, 'offset')
        error = math.sqrt(variance) if variance >= 0 else float('nan')
        contrasts['contrast' + name[len('amplitude'):]] = (100 * a / o, 100 * error)
    return contrasts


def fit_fwhms(fit_result) -> Dict[str, tuple]:
    """ Full width at half maximum of each fitted line (Hz) with its standard error: {'fwhm': (value,
    error)}, 'fwhm_1', ... for multi-line models. Lorentzian models: 2 sigma; Gaussian models:
    2 sqrt(2 ln 2) sigma = 2.3548 sigma. Empty for other models.
    """
    model_name = type(getattr(fit_result, 'model', None)).__name__
    factor = next((f for name, f in _FWHM_PER_SIGMA if name in model_name), None)
    if factor is None:
        return dict()
    params = fit_result.params
    fwhms = dict()
    for name in sorted(n for n in params if _SIGMA.match(n)):
        param = params[name]
        if not param.vary:
            error = 0.0
        else:
            error = float('nan') if param.stderr is None else float(param.stderr)
        fwhms['fwhm' + name[len('sigma'):]] = (factor * abs(float(param.value)), factor * error)
    return fwhms


def fit_derived(fit_result) -> Dict[str, tuple]:
    """ Contrasts and FWHMs of a fit result: {name: (value, error, unit)}, contrasts first. """
    derived = {k: (v, e, '%') for k, (v, e) in fit_contrasts(fit_result).items()}
    derived.update({k: (v, e, 'Hz') for k, (v, e) in fit_fwhms(fit_result).items()})
    return derived


def _format_value(value, error, unit) -> str:
    """ Value and error rounded to 2 significant digits of the error, SI prefix for Hz. """
    scale, prefix = 1.0, ''
    if unit == 'Hz' and value != 0 and math.isfinite(value):
        scaled = ScaledFloat(value)
        scale, prefix = scaled.scale_val, scaled.scale
    value, error = value / scale, error / scale
    if math.isfinite(error) and error > 0:
        digits = min(6, max(0, 1 - int(math.floor(math.log10(error)))))
        return f'({value:.{digits}f} \u00B1 {error:.{digits}f}) {prefix}{unit}'
    return f'{value:.4g} {prefix}{unit}'


def format_derived(derived: Dict[str, tuple]) -> str:
    """ One line per contrast / FWHM: "contrast = amplitude / offset: (-12.3 ± 0.4) %",
    "fwhm: (5.4 ± 0.3) MHz".
    """
    lines = list()
    for key, (value, error, unit) in derived.items():
        if key.startswith('contrast'):
            label = f'{key} = amplitude{key[len("contrast"):]} / offset'
        else:
            label = f'{key} (full width at half maximum)'
        lines.append(f'{label}: {_format_value(value, error, unit)}')
    return '\n'.join(lines)


class ContrastFitContainer(FitContainer):
    """ qudi's FitContainer; every fit result also gets the attribute "derived" (contrasts and FWHMs,
    see fit_derived), set before the result is announced, and the formatted result ends with them.
    """

    @QtCore.Slot(str, object, object)
    def fit_data(self, fit_config, x, data):
        blocked = self.blockSignals(True)  # announce the result only once it has its contrasts / FWHMs
        try:
            config, result = super().fit_data(fit_config, x, data)
        finally:
            self.blockSignals(blocked)
        if result is not None:
            try:
                result.derived = fit_derived(result)
            except Exception:
                result.derived = dict()
        if config:
            self.sigLastFitResultChanged.emit(config, result)
        return config, result

    @staticmethod
    def formatted_result(fit_result, parameters_units=None) -> str:
        text = FitContainer.formatted_result(fit_result, parameters_units)
        derived = getattr(fit_result, 'derived', None) if fit_result is not None else None
        if derived:
            text += format_derived(derived) + '\n'
        return text


class BocquelLabOdmrLogic(OdmrLogic):
    """ qudi's OdmrLogic plus a read-back of the microwave source after each change made by qudi.

    Read-back dict (also property last_microwave_readback):
        frequency (Hz), power (dBm, or power_unit): as reported by the source (None if the read failed)
        rf_on (bool or None): actual output state if the source provides rf_output_active
                              (BocquelLab SG384 driver), otherwise qudi's module state
        rf_state_from_device (bool): True if rf_on was read from the device
        time (str): time of the read-back, HH:MM:SS

    Changes made on the generator front panel are only seen at the next read-back.

    Settle time: if the data scanner provides settle_time / set_settle_time (BocquelLab NI stepped
    ODMR counter), set_settle_time() changes it (not during a scan) and the value is saved and
    re-applied at the next activation (sigSettleTimeUpdated).

    Power unit: power_unit is the microwave source's power_unit ('dBm' or 'gain' for the RFSoC with
    power_unit: 'gain'; 'dBm' for sources without it). It is saved with the powers: if it differs at the
    next activation, the saved CW and scan powers are replaced by the lowest power of the source (a gain
    is never read as dBm or the reverse). The saved file names the power columns with the unit.

    Example config for copy-paste:

    odmr_logic:
        module.Class: 'bocquellab.odmr_logic.BocquelLabOdmrLogic'
        connect:
            microwave: <MicrowaveInterface_name>
            data_scanner: <FiniteSamplingInputInterface_name>
    """

    sigMicrowaveReadback = QtCore.Signal(dict)
    sigSettleTimeUpdated = QtCore.Signal(object)  # float (s) or None if the data scanner has none

    # settle time chosen in the GUI (s); None: keep the data scanner's configured value
    _saved_settle_time = StatusVar(name='settle_time', default=None)
    _saved_power_unit = StatusVar(name='power_unit', default='dBm')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_readback = None

    def on_activate(self):
        unit = self.power_unit
        if unit != self._saved_power_unit:
            self.log.warning(f'Microwave power unit changed from {self._saved_power_unit} to {unit}: CW and scan '
                             f'power reset to the lowest power of the source.')
            self._cw_power = self._scan_power = float('-inf')  # clipped to the minimum by OdmrLogic
        self._saved_power_unit = unit
        super().on_activate()
        old_container = self._fit_container
        self._fit_container = ContrastFitContainer(parent=self, config_model=self._fit_config_model)
        old_container.deleteLater()
        scanner = self._data_scanner()
        if self._saved_settle_time is not None and hasattr(scanner, 'set_settle_time'):
            try:
                scanner.set_settle_time(self._saved_settle_time)
            except Exception:
                self.log.exception('Saved settle time not applied; using the configured value:')
        self.read_back_microwave()

    @property
    def power_unit(self) -> str:
        """ 'dBm', or 'gain' (DAC units) for an RFSoC microwave with power_unit: 'gain'. """
        return str(getattr(self._microwave(), 'power_unit', 'dBm'))

    def _get_metadata(self):
        metadata = super()._get_metadata()
        for channel, results in self._fit_results.items():
            for ii, fit_result in enumerate(results):
                key = f'fit result (channel "{channel}" range {ii})'
                derived = getattr(fit_result[1], 'derived', None) if fit_result else None
                if derived and isinstance(metadata.get(key), dict):
                    for name, (value, error, unit) in derived.items():
                        # no '%' in the saved header: the file header (configparser) refuses it
                        metadata[key][name] = {'value': value, 'stderr': error,
                                               'unit': 'percent' if unit == '%' else unit}
        unit = self.power_unit
        if unit == 'dBm':
            return metadata
        return {(key.replace('Power (dBm)', f'Power ({unit})') if key.startswith('Microwave ') else key): value
                for key, value in metadata.items()}

    def _draw_figure(self, channel, range_index):
        fig = super()._draw_figure(channel, range_index)
        fit_result = self._fit_results[channel][range_index]
        derived = getattr(fit_result[1], 'derived', None) if fit_result else None
        if derived and fig.axes:
            fig.axes[0].set_title(format_derived(derived).replace('\n', '; '), fontsize=8)
        return fig

    @property
    def settle_time(self) -> Optional[float]:
        """ Wait after each frequency step before counting (s); None if not supported by the
        data scanner (e.g. a dummy).
        """
        scanner = self._data_scanner()
        return float(scanner.settle_time) if hasattr(scanner, 'settle_time') else None

    @QtCore.Slot(float)
    def set_settle_time(self, seconds: float) -> None:
        with self._threadlock:
            scanner = self._data_scanner()
            if not hasattr(scanner, 'set_settle_time'):
                self.log.error('The connected data scanner has no settle time.')
            elif abs(float(seconds) - float(scanner.settle_time)) < 1e-9:
                pass  # unchanged: nothing to do, also during a scan
            elif self.module_state() != 'idle':
                self.log.error('Unable to change the settle time while an ODMR scan is running.')
            else:
                try:
                    scanner.set_settle_time(seconds)
                    self._saved_settle_time = float(scanner.settle_time)
                except Exception:
                    self.log.exception('Unable to set the settle time:')
            self.sigSettleTimeUpdated.emit(self.settle_time)

    @property
    def last_microwave_readback(self) -> Optional[Dict]:
        return None if self._last_readback is None else dict(self._last_readback)

    @QtCore.Slot()
    def read_back_microwave(self) -> Dict:
        """ Read frequency, power and RF state from the microwave source and emit them. """
        microwave = self._microwave()
        readback = {'frequency': None, 'power': None, 'rf_on': None, 'rf_state_from_device': False,
                    'time': dt.datetime.now().strftime('%H:%M:%S')}
        try:
            readback['frequency'] = float(microwave.cw_frequency)
            readback['power'] = float(microwave.cw_power)
            if hasattr(microwave, 'rf_output_active'):
                readback['rf_on'] = bool(microwave.rf_output_active)
                readback['rf_state_from_device'] = True
            else:
                readback['rf_on'] = microwave.module_state() != 'idle'
        except Exception:
            self.log.exception('Microwave read-back failed:')
        self._last_readback = readback
        self.sigMicrowaveReadback.emit(dict(readback))
        return readback

    @QtCore.Slot(bool)
    def toggle_cw_output(self, enable):
        try:
            super().toggle_cw_output(enable)
        finally:
            self.read_back_microwave()

    @QtCore.Slot()
    def start_odmr_scan(self):
        try:
            super().start_odmr_scan()
        finally:
            self.read_back_microwave()

    @QtCore.Slot()
    def stop_odmr_scan(self):
        try:
            super().stop_odmr_scan()
        finally:
            self.read_back_microwave()
