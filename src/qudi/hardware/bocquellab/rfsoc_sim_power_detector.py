# -*- coding: utf-8 -*-
"""
Qudi hardware module: simulated ZX47-40LN-S+ power detector (as read by the USBADC board) on the simulated RFSoC
microwave output, for dummy.cfg (development of the RFSoC power calibration without hardware).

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

__all__ = ['RFSoCSimPowerDetector']

import math

import numpy as np

from qudi.core.configoption import ConfigOption
from qudi.core.connector import Connector
from qudi.interface.process_control_interface import ProcessValueInterface, ProcessControlConstraints
from qudi.hardware.bocquellab.usbadc import DATASHEET_CALIBRATION


class RFSoCSimPowerDetector(ProcessValueInterface):
    """ Same channels and helper methods as bocquellab.usbadc.BocquelLabUsbAdc, with a synthetic detector reading
    computed from what the connected (simulated) RFSoC microwave module plays: DAC_B about -6 dBm at full scale at
    1 GHz falling to -9 dBm at 4 GHz, with a dip near fs/2; behind it (port2 / port3 setups) an amplifier of 32 dB
    that compresses at +19 dBm, 0.75 dB per circulator pass, a 30 dB attenuator and, in port3_antenna, an antenna
    matched at 2870 MHz. The cabling is set by the calibration logic (set_simulated_setup). Detector floor -48 dBm,
    noise 0.05 dB. dummy.cfg only.

    Example config for copy-paste:

    usbadc_sim:
        module.Class: 'bocquellab.rfsoc_sim_power_detector.RFSoCSimPowerDetector'
        options:
            attenuation: 30.0  # optional, dB added in the power channel (as the USBADC module)
        connect:
            microwave: rfsoc_microwave
    """

    _microwave = Connector(name='microwave', interface='RFSoCMicrowave')
    _attenuation = ConfigOption(name='attenuation', default=0.0, constructor=float)
    _power_channel = ConfigOption(name='power_channel', default='Microwave power')

    _VOLTAGE_CHANNEL = 'Detector voltage'
    _TEMPERATURE_CHANNEL = 'Detector temperature'
    _FULL_SCALE_GAIN = 32766

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._constraints = None
        self._setup = 'dac'
        self._cal_volts = np.array([v for v, _ in DATASHEET_CALIBRATION])
        self._cal_power = np.array([p for _, p in DATASHEET_CALIBRATION])

    def on_activate(self):
        power = self._power_channel
        self._constraints = ProcessControlConstraints(
            process_channels=(power, self._VOLTAGE_CHANNEL, self._TEMPERATURE_CHANNEL),
            units={power: 'dBm', self._VOLTAGE_CHANNEL: 'V', self._TEMPERATURE_CHANNEL: '°C'},
            limits={power: (-60.0, 60.0), self._VOLTAGE_CHANNEL: (0.0, 3.63), self._TEMPERATURE_CHANNEL: (-300, 1000)},
            dtypes={power: float, self._VOLTAGE_CHANNEL: float, self._TEMPERATURE_CHANNEL: float}
        )
        self.log.warning('Power detector is SIMULATED: readings are computed from the simulated RFSoC output.')

    def on_deactivate(self):
        self._constraints = None

    # ---------------------------------------------------------------- interface
    @property
    def constraints(self):
        return self._constraints

    def set_activity_state(self, channel, active):
        pass

    def get_activity_state(self, channel):
        return True

    def get_process_value(self, channel):
        if channel == self._TEMPERATURE_CHANNEL:
            return 25.0
        volts = self._voltage_for_detector_power(self._detector_power())
        if channel == self._VOLTAGE_CHANNEL:
            return volts
        if channel == self._power_channel:
            return self.detector_power_for_voltage(volts) + self._attenuation
        raise ValueError(f'Unknown channel "{channel}".')

    # ---------------------------------------------------------------- as bocquellab.usbadc
    @property
    def attenuation(self):
        return self._attenuation

    @property
    def calibration_measured(self):
        return False

    def detector_power_for_voltage(self, volts):
        x, y = self._cal_volts, self._cal_power
        i = 0 if volts <= x[0] else len(x) - 2 if volts >= x[-1] else int(np.searchsorted(x, volts)) - 1
        return float(y[i] + (volts - x[i]) * (y[i + 1] - y[i]) / (x[i + 1] - x[i]))

    # ---------------------------------------------------------------- simulation
    SETUPS = ('dac', 'port2', 'port3_open', 'port3_antenna')

    def set_simulated_setup(self, setup):
        """ 'dac': DAC_B straight to the detector; 'port2': amplifier, circulator 1 -> 2 and 30 dB attenuator;
        'port3_open': port 2 open, port 3 -> 30 dB attenuator; 'port3_antenna': antenna on port 2 (return loss 20 dB
        at 2870 MHz, 3 dB far from it), port 3 -> 30 dB attenuator. ('chain' = 'port3_open'.)
        """
        setup = 'port3_open' if setup == 'chain' else setup
        if setup not in self.SETUPS:
            raise ValueError(f'setup must be one of {self.SETUPS}, got {setup!r}')
        self._setup = setup

    def _detector_power(self):
        microwave = self._microwave()
        tone = microwave.test_tone
        if tone is not None:
            frequency, gain = tone[0] / 1e6, tone[1]
        elif microwave.module_state() == 'locked' and not microwave.is_scanning:
            frequency, gain = microwave.cw_frequency / 1e6, microwave.cw_gain
        else:
            gain = 0
        floor = -48.0
        if gain <= 0:
            power = -100.0
        else:
            full_scale = -6.0 - 3.0 * (frequency - 1000.0) / 3000.0 - 2.0 * math.exp(-((frequency - 2457.6) / 200) ** 2)
            power = 20 * math.log10(gain / self._FULL_SCALE_GAIN) + full_scale
            if self._setup != 'dac':
                linear = power + 32.0 + 2.0 * (2870.0 - frequency) / 3000.0
                port2 = linear - 10 * math.log10(1 + 10 ** ((linear - 19.0) / 10)) - 0.75
                if self._setup == 'port2':
                    power = port2 - 30.0
                elif self._setup == 'port3_open':
                    power = port2 - 0.2 - 0.75 - 30.0  # open end reflects all but 0.2 dB
                else:
                    return_loss = 3.0 + 17.0 * math.exp(-((frequency - 2870.0) / 60.0) ** 2)
                    power = port2 - return_loss - 0.75 - 30.0
        power = 10 * math.log10(10 ** (power / 10) + 10 ** (floor / 10))
        return power + np.random.normal(0, 0.05)

    def _voltage_for_detector_power(self, power):
        x, y = self._cal_power[::-1], self._cal_volts[::-1]  # increasing power
        i = 0 if power <= x[0] else len(x) - 2 if power >= x[-1] else int(np.searchsorted(x, power)) - 1
        return float(y[i] + (power - x[i]) * (y[i + 1] - y[i]) / (x[i + 1] - x[i]))
