# -*- coding: utf-8 -*-
"""
BocquelLab predefined pulse sequences (found by the sequence generator like qudi's own predefined methods: every
module in the namespace package qudi.logic.pulsed.predefined_generate_methods is searched).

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

import numpy as np

from qudi.logic.pulsed.pulse_objects import PulseBlock, PulseBlockEnsemble
from qudi.logic.pulsed.pulse_objects import PredefinedGeneratorBase


class BocquelLabPredefinedGenerator(PredefinedGeneratorBase):
    """ Sequences for the BocquelLab measurements. """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def generate_pulsed_odmr_point(self, name='pulsed_odmr', pi_pulse=0.0):
        """ One point of a pulsed ODMR with its own bright reference, for an external microwave whose frequency is
        stepped between measurements (RFSoC pulser: the microwave channel is a gate, the frequency comes from
        "use ext. microwave"):

            laser (readout = bright reference, polarizes) - wait - MW pi pulse - laser (readout) - wait - repeat

        Two laser pulses per repetition. Measured signal: point 0 = reference (no microwave), point 1 = after the pi
        pulse; the x axis is the microwave pulse length (0, pi_pulse). On resonance point 1 / point 0 < 1.

        Parameters
        ----------
        name : str
            Name of the PulseBlockEnsemble.
        pi_pulse : float
            Microwave pulse length in s (pi pulse at the microwave power used). 0 = half the "Rabi period" of the
            generation parameters.
        """
        created_blocks = list()
        created_ensembles = list()
        created_sequences = list()

        pi_pulse = float(pi_pulse) if pi_pulse and pi_pulse > 0 else self.rabi_period / 2
        if pi_pulse <= 0:
            raise ValueError('pi_pulse must be > 0 (or set the Rabi period of the generation parameters)')

        laser_element = self._get_laser_gate_element(length=self.laser_length, increment=0)
        delay_element = self._get_delay_gate_element()
        waiting_element = self._get_idle_element(length=self.wait_time, increment=0)
        mw_element = self._get_mw_element(length=pi_pulse, increment=0, amp=self.microwave_amplitude,
                                          freq=self.microwave_frequency, phase=0)

        block = PulseBlock(name=name)
        block.append(laser_element)  # reference readout (the previous readout has polarized the NV into m_s = 0)
        block.append(delay_element)
        block.append(waiting_element)
        block.append(mw_element)
        block.append(laser_element)  # readout after the pi pulse
        block.append(delay_element)
        block.append(waiting_element)
        created_blocks.append(block)

        block_ensemble = PulseBlockEnsemble(name=name, rotating_frame=False)
        block_ensemble.append((block.name, 0))
        self._add_trigger(created_blocks=created_blocks, block_ensemble=block_ensemble)

        block_ensemble.measurement_information['alternating'] = False
        block_ensemble.measurement_information['laser_ignore_list'] = list()
        block_ensemble.measurement_information['controlled_variable'] = np.array([0.0, pi_pulse])
        block_ensemble.measurement_information['units'] = ('s', '')
        block_ensemble.measurement_information['labels'] = ('MW pulse length', 'Signal')
        block_ensemble.measurement_information['number_of_lasers'] = 2
        block_ensemble.measurement_information['counting_length'] = self._get_ensemble_count_length(
            ensemble=block_ensemble, created_blocks=created_blocks)

        created_ensembles.append(block_ensemble)
        return created_blocks, created_ensembles, created_sequences

    # ------------------------------------------------------------------ explicit pulse lengths
    def _explicit_pulses(self, pi_half, pi, pi3half):
        """ Pulse lengths in s; 0 = from the Rabi period (period / 4, / 2, 3 / 4 as qudi's own methods). """
        r = self.rabi_period
        lengths = (float(pi_half) if pi_half and pi_half > 0 else r / 4,
                   float(pi) if pi and pi > 0 else r / 2,
                   float(pi3half) if pi3half and pi3half > 0 else 3 * r / 4)
        if min(lengths) <= 0:
            raise ValueError('Pulse lengths must be > 0 (or set the Rabi period of the generation parameters)')
        return lengths

    def _mw(self, length):
        return self._get_mw_element(length=length, increment=0, amp=self.microwave_amplitude,
                                    freq=self.microwave_frequency, phase=0)

    @staticmethod
    def _tau_array(tau_start, tau_end, num_of_points, log_spacing):
        num_of_points = int(num_of_points)
        if num_of_points < 1 or tau_start < 0 or tau_end < tau_start:
            raise ValueError('Need num_of_points >= 1 and 0 <= tau_start <= tau_end')
        if log_spacing:
            if tau_start <= 0:
                raise ValueError('Logarithmic spacing needs tau_start > 0')
            return np.geomspace(tau_start, tau_end, num_of_points)
        return np.linspace(tau_start, tau_end, num_of_points)

    def _finish_tau_ensemble(self, name, block, tau_array, alternating, created_blocks):
        block_ensemble = PulseBlockEnsemble(name=name, rotating_frame=True)
        block_ensemble.append((block.name, 0))
        self._add_trigger(created_blocks=created_blocks, block_ensemble=block_ensemble)
        info = block_ensemble.measurement_information
        info['alternating'] = bool(alternating)
        info['laser_ignore_list'] = list()
        info['controlled_variable'] = tau_array
        info['units'] = ('s', '')
        info['labels'] = ('Tau', 'Signal')
        info['number_of_lasers'] = 2 * len(tau_array) if alternating else len(tau_array)
        info['counting_length'] = self._get_ensemble_count_length(ensemble=block_ensemble,
                                                                  created_blocks=created_blocks)
        return block_ensemble

    def generate_ramsey_pulses(self, name='ramsey_bl', tau_start=0.1e-6, tau_end=2.0e-6, num_of_points=20,
                               pi_half=0.0, pi3half=0.0, log_spacing=False, alternating=True):
        """ Ramsey with the pulse lengths typed in (needed when the microwave edges add a fixed time to every
        pulse, so that 3pi/2 is not 3 x pi/2; digital microwave channel, no phase control):

            pi/2 - tau - pi/2 - laser            (alternating: also  pi/2 - tau - 3pi/2 - laser)

        tau = free time between the end of the first and the start of the second pulse.
        pi_half, pi3half: pulse lengths in s that give these rotations (from a Rabi: with the period T and the
        time of the first minimum t_pi, offset d = T/2 - t_pi, pi/2 = T/4 - d, 3pi/2 = 3T/4 - d);
        0 = Rabi period / 4 and 3 / 4.
        """
        created_blocks, created_ensembles, created_sequences = list(), list(), list()
        pi_half, _, pi3half = self._explicit_pulses(pi_half, 0, pi3half)
        tau_array = self._tau_array(tau_start, tau_end, num_of_points, log_spacing)

        laser = self._get_laser_gate_element(length=self.laser_length, increment=0)
        delay = self._get_delay_gate_element()
        wait = self._get_idle_element(length=self.wait_time, increment=0)
        block = PulseBlock(name=name)
        for tau in tau_array:
            free = self._get_idle_element(length=tau, increment=0)
            block.extend([self._mw(pi_half), free, self._mw(pi_half), laser, delay, wait])
            if alternating:
                block.extend([self._mw(pi_half), free, self._mw(pi3half), laser, delay, wait])
        created_blocks.append(block)
        created_ensembles.append(self._finish_tau_ensemble(name, block, tau_array, alternating, created_blocks))
        return created_blocks, created_ensembles, created_sequences

    def generate_hahnecho_pulses(self, name='hahn_echo_bl', tau_start=1.0e-6, tau_end=300.0e-6, num_of_points=20,
                                 pi_half=0.0, pi=0.0, pi3half=0.0, log_spacing=True, alternating=True):
        """ Hahn echo with the pulse lengths typed in (digital microwave channel, no phase control):

            pi/2 - tau - pi - tau - pi/2 - laser      (alternating: also  ... - tau - 3pi/2 - laser)

        tau = free time between the pulses (edge to edge, on each side of the pi pulse; total free evolution 2 tau).
        pi_half, pi, pi3half: pulse lengths in s (0 = Rabi period / 4, / 2, 3 / 4). log_spacing: tau points
        evenly spaced on a log scale between tau_start and tau_end (T2 decays over decades), else linear.
        """
        created_blocks, created_ensembles, created_sequences = list(), list(), list()
        pi_half, pi, pi3half = self._explicit_pulses(pi_half, pi, pi3half)
        tau_array = self._tau_array(tau_start, tau_end, num_of_points, log_spacing)

        laser = self._get_laser_gate_element(length=self.laser_length, increment=0)
        delay = self._get_delay_gate_element()
        wait = self._get_idle_element(length=self.wait_time, increment=0)
        block = PulseBlock(name=name)
        for tau in tau_array:
            free = self._get_idle_element(length=tau, increment=0)
            block.extend([self._mw(pi_half), free, self._mw(pi), free, self._mw(pi_half), laser, delay, wait])
            if alternating:
                block.extend([self._mw(pi_half), free, self._mw(pi), free, self._mw(pi3half), laser, delay, wait])
        created_blocks.append(block)
        created_ensembles.append(self._finish_tau_ensemble(name, block, tau_array, alternating, created_blocks))
        return created_blocks, created_ensembles, created_sequences
