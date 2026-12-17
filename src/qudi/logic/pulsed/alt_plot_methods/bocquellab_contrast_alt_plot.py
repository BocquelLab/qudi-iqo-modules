# -*- coding: utf-8 -*-
"""
BocquelLab: "Contrast" alternative plot for the pulsed measurement analysis tab (second plot).

Contrast of each point relative to the bright level of the trace, in %:
    contrast = (S / S_bright - 1) * 100
S_bright is the mean of the highest 10 % of the finite points of the trace (at least 3 points), i.e. the m_s = 0
level of a Rabi or the off-resonance level of an ODMR line. 0 % = bright, a 20 % dip reads -20 %. Taking the mean
of several of the highest points (not the single maximum) keeps the reference from following the noise of one
point. ``contrast_percent`` is also used by the BocquelLab parameter sweep GUI, so both show the same numbers.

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

from __future__ import annotations

import numpy as np

from qudi.logic.pulsed.pulse_alt_plot import AltPlotMethodBase

BRIGHT_FRACTION = 0.1
BRIGHT_MIN_POINTS = 3


def bright_level(trace) -> float:
    """ Mean of the highest BRIGHT_FRACTION of the finite points of ``trace`` (at least BRIGHT_MIN_POINTS, at most
    all of them). NaN if the trace has no finite point. """
    y = np.asarray(trace, dtype=float)
    y = y[np.isfinite(y)]
    if y.size == 0:
        return np.nan
    n = min(y.size, max(BRIGHT_MIN_POINTS, int(round(BRIGHT_FRACTION * y.size))))
    return float(np.mean(np.sort(y)[-n:]))


def contrast_percent(trace, reference=None) -> np.ndarray:
    """ (trace / reference - 1) * 100. ``reference`` defaults to ``bright_level(trace)``; all NaN if the reference is
    not a positive number (no counts yet). """
    y = np.asarray(trace, dtype=float)
    ref = bright_level(y) if reference is None else float(reference)
    if not np.isfinite(ref) or ref <= 0:
        return np.full(y.shape, np.nan)
    return (y / ref - 1.0) * 100.0


class ContrastAltPlot(AltPlotMethodBase):
    """ Signal as contrast to the bright level of trace 1, in %. An alternating trace (row 2) is shown relative to the
    same bright level, so both traces stay comparable. """

    name = 'Contrast'

    def compute(self, signal_data: np.ndarray) -> np.ndarray | None:
        if signal_data.ndim != 2 or len(signal_data) < 2 or signal_data.shape[1] < 1:
            return None
        reference = bright_level(signal_data[1])
        alt_data = np.empty(signal_data.shape, dtype=float)
        alt_data[0] = signal_data[0]
        for row in range(1, len(signal_data)):
            alt_data[row] = contrast_percent(signal_data[row], reference)
        return alt_data

    @property
    def y_axis_label(self) -> str:
        return 'Contrast'

    @property
    def y_axis_unit(self) -> str:
        # not '%': the saved figure puts the axis label into matplotlib mathtext ($\mathrm{...}$, see
        # PulsedMeasurementLogic._plot_pulsed_thumbnail), where '%' starts a comment and saving fails
        return 'percent'
