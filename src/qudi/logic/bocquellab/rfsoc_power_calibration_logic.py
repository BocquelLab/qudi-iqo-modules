# -*- coding: utf-8 -*-
"""
Qudi logic module: microwave power of the RFSoC DAC_B vs. generator gain and frequency, read with the ZX47-40LN-S+
detector of the USBADC board: DAC alone, at circulator port 2 (after the amplifier), or at port 3 with port 2 open
(power sent to the antenna) or with the antenna on port 2 (power reflected by the antenna, return loss).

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

__all__ = ['RFSoCPowerCalibrationLogic']

import copy
import datetime
import math
import time

import numpy as np
from PySide6 import QtCore

from qudi.core.configoption import ConfigOption
from qudi.core.connector import Connector
from qudi.core.module import LogicBase
from qudi.core.statusvariable import StatusVar
from qudi.util.datastorage import TextDataStorage
from qudi.util.mutex import RecursiveMutex

_WAIT_USER = object()  # yielded by the measurement generator: wait for continue_measurement()

SETUPS = {
    'dac': 'DAC_B straight to the detector',
    'port2': 'DAC_B -> amplifier -> circulator port 1; port 2 -> attenuator -> detector; port 3 -> 50 ohm load',
    'port3_open': 'DAC_B -> amplifier -> circulator port 1; port 2 open; port 3 -> attenuator -> detector',
    'port3_antenna': 'DAC_B -> amplifier -> circulator port 1; port 2 -> antenna; port 3 -> attenuator -> detector',
}
AMPLIFIED = ('port2', 'port3_open', 'port3_antenna')
CABLING = {
    'dac': 'Connect DAC_B straight to the detector input (no amplifier, no attenuator).',
    'port2': 'DAC_B -> amplifier input, amplifier output -> circulator port 1.\n'
             'Circulator port 2 -> attenuator -> detector. Port 3: 50 ohm load.\nAmplifier 28 V on.',
    'port3_open': 'DAC_B -> amplifier input, amplifier output -> circulator port 1.\n'
                  'Circulator port 2 OPEN (e.g. the antenna cable, disconnected from the antenna): all the power is '
                  'reflected to port 3.\nPort 3 -> attenuator -> detector. Amplifier 28 V on.',
    'port3_antenna': 'DAC_B -> amplifier input, amplifier output -> circulator port 1.\n'
                     'Circulator port 2 -> antenna (as in the experiment).\n'
                     'Port 3 -> attenuator -> detector. Amplifier 28 V on.',
}

DEFAULT_SETTINGS = {
    'setup': 'dac',  # a key of SETUPS
    'attenuation_chain': 30.0,  # dB in front of the detector in the port 2 / port 3 setups (dac: straight, 0 dB)
    'mode': 'single',  # 'single': one frequency; 'sweep': frequency range
    'frequency': 2870e6,  # Hz
    'sweep_start': 2000e6,
    'sweep_stop': 4000e6,
    'sweep_step': 100e6,
    'gain_mode': 'sweep',  # 'single': one gain; 'sweep': gains from gain_start to gain_stop (at every frequency)
    'gain_single': 8000,
    'gain_start': 1000,
    'gain_stop': 32000,
    'gain_step': 1000,  # gain sweep: start, start + step, ... up to stop (stop included)
    'nyquist_zone': 0,  # 0: automatic (1 below fs/2, 2 above)
    'average': 1.0,  # s of detector readings per point
    'settle': 0.5,  # s after switching the tone on
    'hold_gain': 8000,
    'fit_min_chain': 2000,  # chain: gains of the linear fit (below: detector low end; above: amplifier compression)
    'fit_max_chain': 5000,
    'note': '',
}


class RFSoCPowerCalibrationLogic(LogicBase):
    """ Measures the power of the RFSoC microwave output (generator of 'microwave', a
    bocquellab.rfsoc_microwave.RFSoCMicrowave) with the power detector ('detector', bocquellab.usbadc.BocquelLabUsbAdc
    or its simulation), in one of four cablings (SETUPS):

    - dac: DAC_B straight to the detector: the DAC power itself.
    - port2: DAC_B -> amplifier -> circulator port 1, port 2 -> attenuator -> detector (port 3 on a load): the power
      sent to the antenna is the measured point.
    - port3_open: as above, but port 2 OPEN and port 3 -> attenuator -> detector: all the power reaching port 2 is
      reflected to port 3, so the power sent to the antenna is measured point + circulator_pass_loss.
    - port3_antenna: antenna on port 2, port 3 -> attenuator -> detector: port 3 sees the power the antenna
      reflects (reflected at port 2 = measured point + circulator_pass_loss). The power sent comes from the last
      port2 / port3_open measurement (status variable forward_reference, same frequency, interpolated in gain);
      return loss = sent - reflected, absorbed = sent - reflected in mW.

    Frequency: one frequency or a frequency sweep; gain (power): one gain or a gain sweep (start, stop, step), played
    at every frequency (frequency sweep x gain sweep = map of power vs frequency and gain; an extra file holds it as
    a matrix). In the amplified setups a sweep above gain 2000 gets a probe point at gain 2000 (safety prediction,
    see below). A line P = offset + 20 log10(gain) (the DAC is linear in gain) is fitted to the points inside the
    detector range and at least 10 dB above the outputs-off reading: all of them for the dac setup, those with
    gains in the settings fit_min_chain .. fit_max_chain for the amplified setups (the amplifier compresses above,
    the detector reads high at its low end); the deviation from it is the compression. port2 / port3_open
    measurements are compared with the last dac measurement (status variable dac_reference, with its date) to give
    the gain from the DAC to port 2. Data (.dat) and plot (.png) are saved in the daily data folder, with the date
    and time of the measurement.

    Safety in the amplified setups (as tools/mw_power_chain.py of RFSoC-NV): the gain limit of the microwave module
    applies; gains above 2000 need a prediction from a reading inside the detector range (port3_antenna: or the
    power sent, from forward_reference, as if all of it were reflected); the gains of a frequency
    stop before a point predicted above max_point_power (measured point), max_detector_power (detector input) or
    max_amplifier_input (estimated with amplifier_min_gain), and after a reading above one of them. The output is
    switched off at the end, on Stop and on errors.

    Example config for copy-paste:

    rfsoc_power_calibration_logic:
        module.Class: 'bocquellab.rfsoc_power_calibration_logic.RFSoCPowerCalibrationLogic'
        options:
            circulator_band: [2.0e+9, 4.0e+9]  # Hz, Pasternack PE83CR005
            circulator_pass_loss: 0.75  # dB per pass, PE83CR005 typical
            amplifier_min_gain: 31.0  # dB, ZHL-10M4G21W0+ minimum (safety estimate of its input)
            amplifier_gain_range: [31.0, 40.0]  # dB, datasheet min / max (shown in the plot)
            max_point_power: 27.0  # dBm at the measured point
            max_detector_power: 10.0  # dBm at the detector input (ZX47-40LN-S+ maximum +15)
            max_amplifier_input: -3.0  # dBm (absolute maximum +5)
        connect:
            microwave: rfsoc_microwave
            detector: usbadc
    """

    _microwave = Connector(name='microwave', interface='RFSoCMicrowave')
    _detector = Connector(name='detector', interface='ProcessValueInterface')

    _circulator_band = ConfigOption(name='circulator_band', default=[2.0e9, 4.0e9])
    _circulator_pass_loss = ConfigOption(name='circulator_pass_loss', default=0.75, constructor=float)
    _amplifier_min_gain = ConfigOption(name='amplifier_min_gain', default=31.0, constructor=float)
    _amplifier_gain_range = ConfigOption(name='amplifier_gain_range', default=[31.0, 40.0])
    _max_point_power = ConfigOption(name='max_point_power', default=27.0, constructor=float)
    _max_detector_power = ConfigOption(name='max_detector_power', default=10.0, constructor=float)
    _max_amplifier_input = ConfigOption(name='max_amplifier_input', default=-3.0, constructor=float)
    _detector_range = ConfigOption(name='detector_range', default=[-38.0, 12.0])  # dBm, calibration meaningful
    _voltage_channel = ConfigOption(name='voltage_channel', default='Detector voltage')

    _settings = StatusVar(name='settings', default=None)
    _dac_reference = StatusVar(name='dac_reference', default=None)  # last dac measurement: date, f, nqz, offset
    # last port2 / port3_open measurement: date, setup, freq_hz, gain, power (power sent to port 2, dBm)
    _forward_reference = StatusVar(name='forward_reference', default=None)

    SAFE_MAX_GAIN = 2000  # chain: above this, a prediction from a reading inside the detector range is needed
    FULL_SCALE_GAIN = 32766
    CAL_GAIN = 8000  # calibration point proposed for rfsoc_microwave
    FIT_MAX_GAIN = 8000  # gains above this do not enter the linear fit (compression)
    FLOOR_MARGIN = 10.0  # dB above the outputs-off reading for a point to enter the fit
    CIRCULATOR_LOSS_SAFETY = 1.0  # dB assumed from the amplifier output to the measured point (safety estimate)
    IMAGE_WARN = 150e6  # Hz: tone this close to fs/2 -> tone and image both read by the detector

    sigSettingsChanged = QtCore.Signal(dict)
    sigStateChanged = QtCore.Signal(str, str)  # state ('idle', 'running', 'waiting', 'holding'), message
    sigCablingRequest = QtCore.Signal(str, str)  # setup, text
    sigResultUpdated = QtCore.Signal(dict)  # analysed result of the running (or last) step
    # detector V, detector dBm, measured point dBm, power sent to port 2 (antenna) dBm, power reflected back into
    # port 2 dBm (NaN where unknown)
    sigReading = QtCore.Signal(float, float, float, float, float)
    sigSummary = QtCore.Signal(str)

    _sigNextStep = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = RecursiveMutex()
        self._timer = None
        self._steps = None
        self._state = 'idle'
        self._result = None
        self._summary = ''

    # ---------------------------------------------------------------- module lifecycle
    def on_activate(self):
        detector = self._detector()
        if not hasattr(detector, 'detector_power_for_voltage'):
            raise TypeError('The detector must be a bocquellab.usbadc.BocquelLabUsbAdc (or its simulation): '
                            'detector_power_for_voltage() is needed.')
        settings = copy.deepcopy(DEFAULT_SETTINGS)
        if isinstance(self._settings, dict):
            settings.update({k: v for k, v in self._settings.items() if k in settings})
        if settings['setup'] not in SETUPS:  # 'chain' / 'both' of earlier versions
            settings['setup'] = 'port3_open' if settings['setup'] == 'chain' else 'dac'
        self._settings = settings
        self._timer = QtCore.QTimer()
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._advance, QtCore.Qt.ConnectionType.QueuedConnection)
        self._sigNextStep.connect(self._advance, QtCore.Qt.ConnectionType.QueuedConnection)
        self._state = 'idle'
        self._result = None

    def on_deactivate(self):
        self._abort('module deactivated')
        self._timer.timeout.disconnect()
        self._sigNextStep.disconnect()
        self._timer = None

    # ---------------------------------------------------------------- properties for the GUI
    @property
    def settings(self):
        with self._lock:
            return copy.deepcopy(self._settings)

    @property
    def state(self):
        return self._state

    @property
    def result(self):
        with self._lock:
            return None if self._result is None else self.analyse(self._result)

    @property
    def summary(self):
        return self._summary

    @property
    def gain_limit(self):
        return int(self._microwave().gain_limit)

    @property
    def dac_reference(self):
        """ Last dac measurement used for the chain: dict(date, freq_hz, nqz, offset) or None. """
        return copy.deepcopy(self._dac_reference)

    @property
    def forward_reference(self):
        """ Last port2 / port3_open measurement used for port3_antenna: dict(date, setup, freq_hz, gain, power). """
        return copy.deepcopy(self._forward_reference)

    @property
    def detector_range(self):
        """ dBm at the detector input where its calibration is meaningful. """
        return tuple(float(p) for p in self._detector_range)

    @property
    def circulator_band(self):
        return tuple(float(f) for f in self._circulator_band)

    @property
    def circulator_pass_loss(self):
        return float(self._circulator_pass_loss)

    @property
    def amplifier_gain_range(self):
        return tuple(float(g) for g in self._amplifier_gain_range)

    # ---------------------------------------------------------------- control
    @QtCore.Slot(dict)
    def set_settings(self, settings):
        with self._lock:
            if self._state != 'idle':
                self.log.warning('Settings cannot be changed during a measurement.')
            else:
                self._settings.update({k: copy.deepcopy(v) for k, v in settings.items() if k in self._settings})
            current = copy.deepcopy(self._settings)
        self.sigSettingsChanged.emit(current)

    @QtCore.Slot()
    def start_measurement(self):
        with self._lock:
            if self._state != 'idle':
                return
            try:
                plan = self._plan(self._settings)
            except ValueError as err:
                self.log.error(f'Power calibration not started: {err}')
                self.sigStateChanged.emit('idle', f'Not started: {err}')
                return
            self._steps = self._run_measurement(plan)
            self.module_state.lock()
            self._set_state('running', 'Starting...')
        self._sigNextStep.emit()

    @QtCore.Slot()
    def start_hold(self):
        """ Play the hold gain at the frequency of the one-frequency setting until stop, detector every second. """
        with self._lock:
            if self._state != 'idle':
                return
            s = self._settings
            try:
                gain = int(s['hold_gain'])
                if not 1 <= gain <= self.gain_limit:
                    raise ValueError(f'hold gain {gain} outside 1 .. {self.gain_limit} (max_gain)')
                setup = s['setup']
                if setup not in SETUPS:
                    raise ValueError(f'unknown setup {setup!r}')
            except (ValueError, TypeError) as err:
                self.log.error(f'Hold not started: {err}')
                return
            self._steps = self._run_hold(setup, float(s['frequency']), gain, int(s['nyquist_zone']) or None)
            self.module_state.lock()
            self._set_state('holding', f'Gain {gain} at {float(s["frequency"]) / 1e6:g} MHz')
        self._sigNextStep.emit()

    @QtCore.Slot()
    def continue_measurement(self):
        """ The cables are connected as asked by sigCablingRequest. """
        with self._lock:
            if self._state != 'waiting':
                return
            self._set_state('running', 'Measuring...')
        self._sigNextStep.emit()

    @QtCore.Slot()
    def stop_measurement(self):
        self._abort('stopped')

    # ---------------------------------------------------------------- engine
    def _set_state(self, state, message):
        self._state = state
        self.sigStateChanged.emit(state, message)

    @QtCore.Slot()
    def _advance(self):
        with self._lock:
            if self._steps is None:
                return
            try:
                delay = next(self._steps)
            except StopIteration:
                self._finish('finished')
                return
            except Exception as err:
                self.log.exception('Power calibration failed:')
                self._finish(f'failed: {err}')
                return
            if delay is _WAIT_USER:
                self._set_state('waiting', 'Waiting for the cables')
            else:
                self._timer.start(max(0, round(1000 * delay)))

    def _abort(self, why):
        with self._lock:
            if self._steps is None:
                return
            self._timer.stop()
            try:
                self._steps.close()  # runs the finally blocks of the generator: output off
            except Exception:
                self.log.exception('Error while stopping the power calibration:')
            self._finish(why)

    def _finish(self, why):
        self._steps = None
        off = self._microwave_off()
        if self.module_state() == 'locked':
            self.module_state.unlock()
        note = ('RFSoC output off: cables can be changed.' if off else
                'RFSoC output NOT confirmed off: do not touch the cables, use Stop / check the log.')
        self._set_state('idle', why[:1].upper() + why[1:] + ' - ' + note)

    def _microwave_off(self):
        """ Switch the test tone off (gain 0 on every generator, PMOD low). True once the board confirmed it.
        An output started by another module (ODMR CW) is not touched: False then.
        """
        try:
            microwave = self._microwave()
            if microwave.test_tone is not None:
                microwave.off()  # returns after the board has confirmed all generators silent
            return microwave.test_tone is None and microwave.module_state() == 'idle'
        except Exception:
            self.log.exception('Could not switch the RFSoC output off:')
            return False

    # ---------------------------------------------------------------- measurement plan
    def _plan(self, s):
        setup = s['setup']
        if setup not in SETUPS:
            raise ValueError(f'unknown setup {setup!r}')
        if s['mode'] == 'sweep':
            start, stop, step = (float(s[k]) for k in ('sweep_start', 'sweep_stop', 'sweep_step'))
            if step <= 0 or stop < start:
                raise ValueError('sweep: stop >= start and step > 0 needed')
            freqs = list(np.round(np.arange(start, stop + step / 2, step), 3))
        else:
            freqs = [float(s['frequency'])]
        gains = self.gains_for(s)
        fs = self._microwave().dac_sample_rate
        if min(freqs) < 10e6 or max(freqs) > fs - 10e6:
            raise ValueError(f'frequencies must be within 10 .. {fs / 1e6 - 10:g} MHz')
        if not gains or gains != sorted(set(gains)) or gains[0] < 1:
            raise ValueError('gains must be increasing, without repeats, >= 1')
        if gains[-1] > self.gain_limit:
            raise ValueError(f'gain {gains[-1]} above the limit of {self.gain_limit} (max_gain of rfsoc_microwave / '
                             f'rfsoc_board)')
        nqz = int(s['nyquist_zone'])
        if nqz not in (0, 1, 2):
            raise ValueError('Nyquist zone must be 0 (automatic), 1 or 2')
        average, settle = float(s['average']), float(s['settle'])
        if not 0 < average <= 60 or not 0 <= settle <= 60:
            raise ValueError('average must be in ]0, 60] s, settle in [0, 60] s')
        steps = [setup]
        fit_range = (int(s['fit_min_chain']), int(s['fit_max_chain']))
        if not 1 <= fit_range[0] <= fit_range[1]:
            raise ValueError('chain fit: 1 <= from <= to needed')
        return dict(steps=steps, fit_range=fit_range, mode=s['mode'], freqs=freqs, gains=gains, nqz=nqz, average=average, settle=settle,
                    fs=fs, note=str(s['note']),
                    attenuation=float(s['attenuation_chain']) if setup in AMPLIFIED else 0.0)

    @staticmethod
    def gains_for(s):
        """ Generator gains of the settings `s` (gain_mode single or sweep), increasing integers. """
        if s['gain_mode'] == 'single':
            return [int(round(float(s['gain_single'])))]
        start, stop, step = int(s['gain_start']), int(s['gain_stop']), int(s['gain_step'])
        if not 1 <= start < stop or step < 1:
            raise ValueError('gain sweep: 1 <= start < stop and step >= 1 needed')
        return sorted(set(range(start, stop + 1, step)) | {stop})

    def _zone_for(self, frequency, nqz, fs):
        return nqz if nqz else (1 if frequency < fs / 2 else 2)

    # ---------------------------------------------------------------- measurement (generators, one yield = wait)
    def _read(self, seconds):
        """ Mean detector voltage over `seconds` (a sample every 0.1 s) -> (V, dBm at the detector input). """
        detector = self._detector()
        volts = []
        end = time.monotonic() + seconds
        while True:
            volts.append(float(detector.get_process_value(self._voltage_channel)))
            if time.monotonic() >= end:
                break
            yield 0.1
        v = float(np.mean(volts))
        return v, float(detector.detector_power_for_voltage(v))

    def _over_limits(self, setup, point, attenuation):
        amp_input = point + self.CIRCULATOR_LOSS_SAFETY - self._amplifier_min_gain if setup in AMPLIFIED else -99.0
        too_high = (point > self._max_point_power or point - attenuation > self._max_detector_power
                    or amp_input > self._max_amplifier_input)
        return too_high, amp_input

    def _in_range(self, det):
        return self._detector_range[0] <= det <= self._detector_range[1]

    def _run_measurement(self, plan):
        try:
            for index, setup in enumerate(plan['steps']):
                if not self._microwave_off():
                    raise RuntimeError('the RFSoC output is not off (still on from another module?): switch it '
                                       'off before changing cables')
                self.sigCablingRequest.emit(setup, 'RFSoC output OFF (confirmed by the board).\n\n' + CABLING[setup])
                yield _WAIT_USER
                yield from self._run_step(plan, setup, index, len(plan['steps']))
        finally:
            self._microwave_off()

    def _run_step(self, plan, setup, index, n_steps):
        microwave = self._microwave()
        amplified = setup in AMPLIFIED
        attenuation = plan['attenuation']
        sim_setup = getattr(self._detector(), 'set_simulated_setup', None)
        if sim_setup is not None:
            sim_setup(setup)
        now = datetime.datetime.now()
        gains = list(plan['gains'])
        if amplified and gains[-1] > self.SAFE_MAX_GAIN and self.SAFE_MAX_GAIN not in gains:
            # probe: the power of the higher gains is predicted from it
            gains = sorted(gains + [self.SAFE_MAX_GAIN])
        forward_ref = copy.deepcopy(self._forward_reference) if setup == 'port3_antenna' else None
        result = dict(setup=setup, mode=plan['mode'], freqs=plan['freqs'], gains=gains, fs=plan['fs'],
                      attenuation=attenuation, nqz_setting=plan['nqz'], average=plan['average'],
                      settle=plan['settle'], note=plan['note'], timestamp=now.strftime('%Y-%m-%d %H:%M:%S'),
                      floor=math.nan, rows=[], reasons={},
                      reference=self._dac_reference if setup in ('port2', 'port3_open') else None,
                      forward_reference=forward_ref,
                      fit_range=plan['fit_range'] if amplified else (1, self.FULL_SCALE_GAIN))
        with self._lock:
            self._result = result
        prefix = f'Step {index + 1}/{n_steps} ({setup}): ' if n_steps > 1 else f'{setup}: '
        self.sigStateChanged.emit('running', prefix + 'reading with the output off')
        v, det = yield from self._read(plan['average'])
        result['floor'] = det + attenuation
        self.sigReading.emit(v, det, det + attenuation, math.nan, math.nan)
        total = len(plan['freqs']) * len(gains)
        done = 0
        for f in plan['freqs']:
            nqz = self._zone_for(f, plan['nqz'], plan['fs'])
            previous = None  # (gain, point) of the last reading inside the detector range
            for gain in gains:
                if amplified and gain > self.SAFE_MAX_GAIN and previous is None:
                    # port3_antenna: allowed if even a total reflection of the power sent stays within the limits
                    worst = (self._forward_at(forward_ref, f, gain) - self.circulator_pass_loss if forward_ref
                             else math.nan)
                    if not math.isfinite(worst) or self._over_limits(setup, worst, attenuation)[0]:
                        result['reasons'][f] = (f'no reading inside the detector range up to gain '
                                                f'{self.SAFE_MAX_GAIN}: higher gains skipped')
                        break
                if previous is not None:
                    predicted = previous[1] + 20 * math.log10(gain / previous[0])
                    too_high, amp_input = self._over_limits(setup, predicted, attenuation)
                    if too_high:
                        result['reasons'][f] = (f'stopped before gain {gain}: predicted {predicted:.1f} dBm at the '
                                                f'measured point')
                        self.log.warning(f'{f / 1e6:g} MHz: {result["reasons"][f]}')
                        break
                self.sigStateChanged.emit('running', f'{prefix}{f / 1e6:g} MHz, gain {gain} ({done + 1}/{total})')
                microwave.play_test_tone(f, gain, nqz)
                yield plan['settle']
                v, det = yield from self._read(plan['average'])
                point = det + attenuation
                done += 1
                with self._lock:
                    result['rows'].append([f, nqz, gain, point, det, v])  # f as asked (played: within ~1 Hz)
                self.sigReading.emit(v, det, point, *self._sent_reflected(setup, f, gain, point, forward_ref))
                self.sigResultUpdated.emit(self.analyse(result))
                if self._over_limits(setup, point, attenuation)[0]:
                    result['reasons'][f] = f'stopped at gain {gain}: {point:.1f} dBm at the measured point'
                    self.log.warning(f'{f / 1e6:g} MHz: {result["reasons"][f]}')
                    break
                if self._in_range(det):
                    previous = (gain, point)
        microwave.off()
        analysed = self.analyse(result)
        if setup == 'dac':
            self._store_reference(analysed, result['timestamp'])
        elif setup in ('port2', 'port3_open'):
            self._store_forward_reference(analysed, result['timestamp'], setup)
        self._summary = '\n'.join(analysed['summary'])
        self.sigResultUpdated.emit(analysed)
        self.sigSummary.emit(self._summary)
        self._save(result, analysed, now)

    def _run_hold(self, setup, frequency, gain, nqz):
        microwave = self._microwave()
        attenuation = float(self._settings['attenuation_chain']) if setup in AMPLIFIED else 0.0
        forward_ref = copy.deepcopy(self._forward_reference) if setup == 'port3_antenna' else None
        sim_setup = getattr(self._detector(), 'set_simulated_setup', None)
        if sim_setup is not None:
            sim_setup(setup)
        try:
            played = microwave.play_test_tone(frequency, gain, nqz)
            self.log.info(f'Hold: gain {gain} at {played / 1e6:.3f} MHz until Stop.')
            while True:
                v, det = yield from self._read(1.0)
                point = det + attenuation
                self.sigReading.emit(v, det, point, *self._sent_reflected(setup, frequency, gain, point, forward_ref))
                if self._over_limits(setup, point, attenuation)[0]:
                    self.log.warning(f'Hold stopped: {point:.1f} dBm at the measured point is over a limit.')
                    return
        finally:
            self._microwave_off()

    def _sent_reflected(self, setup, frequency, gain, point, forward_ref):
        """ (power sent to port 2 = to the antenna, power reflected back into port 2) in dBm, NaN where unknown. """
        loss = self.circulator_pass_loss
        if setup == 'port2':
            return point, math.nan
        if setup == 'port3_open':
            return point + loss, math.nan
        if setup == 'port3_antenna':
            sent = self._forward_at(forward_ref, frequency, gain) if forward_ref else math.nan
            return sent, point + loss
        return math.nan, math.nan

    # ---------------------------------------------------------------- analysis
    def analyse(self, result):
        """ Arrays and summary lines for the GUI, the files and the plot. """
        rows = np.array(result['rows'], dtype=float).reshape(-1, 6)
        setup, gains, freqs = result['setup'], result['gains'], np.array(result['freqs'], dtype=float)
        floor, att = result['floor'], result['attenuation']
        amplified = setup in AMPLIFIED
        loss = float(self._circulator_pass_loss)
        usable = np.array([self._in_range(r[4]) and r[3] >= floor + self.FLOOR_MARGIN for r in rows], dtype=bool)
        out = dict(setup=setup, mode=result['mode'], timestamp=result['timestamp'], gains=list(gains),
                   attenuation=att, floor=floor, rows=rows, usable=usable, fs=result['fs'],
                   circulator_band=self.circulator_band, amplified=amplified,
                   forward_shift={'port2': 0.0, 'port3_open': loss}.get(setup, math.nan), summary=[])
        summary = out['summary']
        summary.append(f'{result["timestamp"]}  setup "{setup}": {SETUPS[setup]}, attenuation {att:g} dB')
        reference = result.get('reference')
        forward_ref = result.get('forward_reference')
        ref_offset = (lambda f, z: self._reference_offset(reference, f, z)) if reference else (lambda f, z: math.nan)

        # per row: power sent to port 2 (antenna), reflected back into port 2, return loss, absorbed, DAC -> port 2
        n = len(rows)
        sent, reflected, path = np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan)
        rl_lower = np.full(n, np.nan)  # port3_antenna, reflection below the detector range: return loss above this
        det_low = float(self._detector_range[0])
        for i, r in enumerate(rows):
            sent_i, reflected_i = self._sent_reflected(setup, r[0], r[2], r[3], forward_ref)
            if usable[i]:
                sent[i], reflected[i] = sent_i, reflected_i
                if setup in ('port2', 'port3_open'):
                    path[i] = sent[i] - (ref_offset(r[0], int(r[1])) + 20 * math.log10(r[2]))
            elif setup == 'port3_antenna':
                sent[i] = sent_i  # known from the reference measurement even when the reflection is not readable
                if r[4] < det_low:
                    rl_lower[i] = sent_i - (det_low + att + loss)
        return_loss = sent - reflected
        for f in np.unique(rows[:, 0]) if n else []:  # a bound says nothing where a larger value was measured
            sel = rows[:, 0] == f
            measured_rl = return_loss[sel]
            if np.any(np.isfinite(measured_rl)):
                bounds = rl_lower[sel]
                bounds[bounds <= np.nanmax(measured_rl)] = np.nan
                rl_lower[sel] = bounds
        with np.errstate(invalid='ignore', divide='ignore'):
            absorbed_mw = 10 ** (sent / 10) - 10 ** (reflected / 10)
            absorbed = np.where(absorbed_mw > 0, 10 * np.log10(np.abs(absorbed_mw)), np.nan)
        out.update(row_sent=sent, row_reflected=reflected, row_return_loss=return_loss, row_absorbed=absorbed,
                   row_rl_lower=rl_lower)

        # per frequency: P = offset + 20 log10(gain) over the usable points; dac: all of them (the DAC is linear),
        # amplified setups: gains in fit_range only (detector low end, amplifier compression). Free slope too.
        fit_min, fit_max = result.get('fit_range', (1, self.FIT_MAX_GAIN if amplified else math.inf))
        per_f = []
        for f in freqs:
            sel = rows[:, 0] == f
            fr, fu = rows[sel], usable[sel]
            fit = fr[fu & (fr[:, 2] >= fit_min) & (fr[:, 2] <= fit_max)] if len(fr) else fr
            if not len(fit) and len(fr) and np.any(fu):
                fit = fr[fu][:1]  # no usable point inside the fit range: the lowest usable one
            offset = float(np.mean(fit[:, 3] - 20 * np.log10(fit[:, 2]))) if len(fit) >= 1 else math.nan
            slope = math.nan
            if len(fit) >= 2 and np.ptp(fit[:, 2]) > 0:
                slope = float(np.polyfit(np.log10(fit[:, 2]), fit[:, 3], 1)[0])
            nqz = int(fr[0, 1]) if len(fr) else self._zone_for(f, result['nqz_setting'], result['fs'])
            per_f.append(dict(f=f, nqz=nqz, rows=fr, usable=fu, offset=offset, ref=ref_offset(f, nqz),
                              n_fit=len(fit), slope=slope))
        out['offsets'] = np.array([p['offset'] for p in per_f])
        out['nqz'] = np.array([p['nqz'] for p in per_f])
        out['fit_range'] = (fit_min, fit_max)
        no_forward = setup == 'port3_antenna' and not forward_ref

        if result['mode'] != 'sweep':
            p = per_f[0]
            fr, fu = p['rows'], p['usable']  # = rows, usable (one frequency)
            g = fr[:, 2] if len(fr) else np.zeros(0)
            lin = p['offset'] + 20 * np.log10(g) if len(g) else g
            out.update(frequency=p['f'], x=g, point=fr[:, 3] if len(fr) else g,
                       compression=np.where(fu, fr[:, 3] - lin, np.nan) if len(fr) else g,
                       path_gain=path, antenna=sent if amplified else None,
                       reflected=reflected if setup == 'port3_antenna' else None,
                       return_loss=return_loss if setup == 'port3_antenna' else None,
                       absorbed=absorbed if setup == 'port3_antenna' else None,
                       rl_lower=rl_lower if setup == 'port3_antenna' else None,
                       offset=p['offset'], n_fit=p['n_fit'], slope=p['slope'])
            summary.append(f'{p["f"] / 1e6:g} MHz, Nyquist zone {p["nqz"]}')
            if abs(p['f'] - result['fs'] / 2) < self.IMAGE_WARN:
                summary.append('  tone close to fs/2: the detector reads the tone and its image together')
            if amplified and not self.circulator_band[0] <= p['f'] <= self.circulator_band[1]:
                summary.append('  OUTSIDE the circulator band')
            if math.isfinite(p['offset']):
                over = ('all usable points' if setup == 'dac' else
                        f'usable points with gains {fit_min:g} .. {fit_max:g}')
                summary.append(f'Linear fit ({p["n_fit"]} points, {over}): P = {p["offset"]:.2f} dBm + 20 log10(gain); '
                               f'full scale if linear {p["offset"] + 20 * math.log10(self.FULL_SCALE_GAIN):+.2f} dBm')
                if math.isfinite(p['slope']):
                    summary.append(f'  free slope: {p["slope"]:.2f} dB per decade of gain (20 expected; the detector '
                                   f'reads slopes about 6 percent low)')
            if len(fr):
                i = int(np.argmax(fr[:, 3]))
                summary.append(f'Highest power at the measured point: {fr[i, 3]:+.2f} dBm (gain {fr[i, 2]:.0f})')
            if setup in ('port2', 'port3_open'):
                if reference:
                    pg = [f'{gg:.0f}: {x:.1f}' for gg, x in zip(g, path) if math.isfinite(x)]
                    summary.append(f'Gain DAC -> port 2 (dB) vs gain, DAC reference of {reference["date"]}: '
                                   + ', '.join(pg))
                else:
                    summary.append('No dac measurement yet: no gain DAC -> port 2.')
                how = 'measured point' if setup == 'port2' else f'measured point + {loss:g} dB, port 2 open'
                summary.append(f'Power sent to the antenna (port 2 = {how}):')
                for gg, a in zip(g, sent):
                    if math.isfinite(a):
                        summary.append(f'  gain {gg:5.0f}: {a:+6.2f} dBm = {10 ** (a / 10):8.2f} mW')
                if math.isfinite(p['offset']):
                    summary.append(f'For rfsoc_microwave: calibration_gain: {self.CAL_GAIN}, calibration_power: '
                                   f'{p["offset"] + 20 * math.log10(self.CAL_GAIN) + out["forward_shift"]:.1f}  # at '
                                   f'the antenna, measured {result["timestamp"][:16]}, {p["f"] / 1e6:g} MHz')
            elif setup == 'port3_antenna':
                if no_forward:
                    summary.append('No port 2 / port 3 (open) measurement yet: power sent unknown, only the reflected '
                                   'power is given.')
                else:
                    summary.append(f'Power sent: {forward_ref["setup"]} measurement of {forward_ref["date"]}. '
                                   f'Reflected at port 2 = measured point + {loss:g} dB.')
                summary.append('  gain   sent (dBm)  reflected (dBm)  return loss (dB)  absorbed (mW)')
                for gg, a, r_, rl, ab, lb in zip(g, sent, reflected, return_loss, absorbed, rl_lower):
                    if math.isfinite(r_):
                        ab_mw = f'{10 ** (ab / 10):8.2f}' if math.isfinite(ab) else '       -'
                        summary.append(f'  {gg:5.0f}  {a:+10.2f}  {r_:+15.2f}  {rl:16.1f}  {ab_mw}')
                    elif math.isfinite(lb):
                        summary.append(f'  {gg:5.0f}  {a:+10.2f}  {"< %+.2f" % (a - lb):>15}  {"> %.1f" % lb:>16}  '
                                       f'{"~ %.2f" % 10 ** (a / 10):>8}   (reflection below the detector range)')
                if np.any(np.isfinite(rl_lower)) and not np.any(np.isfinite(reflected)):
                    summary.append('  Reflection below the detector range at every gain: less attenuation in front of '
                                   'the detector (e.g. 20 or 10 dB) would measure it.')
        else:
            def matrix(values):
                m = np.full((len(freqs), len(gains)), np.nan)
                for r, val in zip(rows, values):
                    m[int(np.argmin(np.abs(freqs - r[0]))), gains.index(int(r[2]))] = val
                return m

            power = matrix(np.where(usable, rows[:, 3], np.nan))
            cal = out['offsets'] + 20 * math.log10(self.CAL_GAIN)
            top = len(gains) - 1
            compression = power[:, top] - (out['offsets'] + 20 * math.log10(gains[top]))
            path_matrix = matrix(path)
            measured = np.isfinite(path_matrix).any(axis=0)
            if np.any(measured):
                candidates = np.flatnonzero(measured)
                path_col = int(candidates[np.argmin(np.abs(np.log(np.array(gains)[candidates] / self.CAL_GAIN)))])
            else:
                path_col = int(np.argmin(np.abs(np.log(np.array(gains, dtype=float) / self.CAL_GAIN))))
            antenna_setup = setup == 'port3_antenna'
            out.update(x=freqs, power=power, cal_power=cal, compression=compression, top_gain=gains[top],
                       path_gain=path_matrix[:, path_col], path_gain_matrix=path_matrix, path_gain_at=gains[path_col],
                       antenna=matrix(sent) if amplified else None,
                       reflected=matrix(reflected) if antenna_setup else None,
                       return_loss=matrix(return_loss) if antenna_setup else None,
                       absorbed=matrix(absorbed) if antenna_setup else None,
                       rl_lower=matrix(rl_lower) if antenna_setup else None)
            summary.append(f'Frequency sweep {freqs[0] / 1e6:g} .. {freqs[-1] / 1e6:g} MHz, {len(freqs)} points, '
                           f'{len(gains)} gain(s) {gains[0]}' + (f' .. {gains[-1]}' if len(gains) > 1 else ''))
            if np.any(np.isfinite(cal)):
                summary.append(f'Power at the measured point, gain {self.CAL_GAIN} (fit): {np.nanmin(cal):+.1f} .. '
                               f'{np.nanmax(cal):+.1f} dBm')
            band = (freqs >= self.circulator_band[0]) & (freqs <= self.circulator_band[1])
            if setup in ('port2', 'port3_open'):
                summary.append('Power sent to the antenna (port 2), inside the circulator band:')
                for j, gg in enumerate(gains):
                    col = out['antenna'][band, j]
                    if np.any(np.isfinite(col)):
                        summary.append(f'  gain {gg:5d}: {np.nanmin(col):+.1f} .. {np.nanmax(col):+.1f} dBm')
                if reference and np.any(np.isfinite(out['path_gain'])):
                    summary.append(f'Gain DAC -> port 2 at gain {out["path_gain_at"]}: '
                                   f'{np.nanmin(out["path_gain"]):.1f} .. {np.nanmax(out["path_gain"]):.1f} dB '
                                   f'(DAC reference of {reference["date"]})')
                elif not reference:
                    summary.append('No dac measurement yet: no gain DAC -> port 2.')
            elif antenna_setup:
                if no_forward:
                    summary.append('No port 2 / port 3 (open) measurement yet: power sent unknown, only the reflected '
                                   'power is given.')
                rl, lower = out['return_loss'], out['rl_lower']
                if np.any(np.isfinite(rl)) or np.any(np.isfinite(lower)):
                    import warnings
                    with warnings.catch_warnings():
                        warnings.simplefilter('ignore', RuntimeWarning)
                        rl_f = np.nanmean(rl, axis=1)
                        lower_f = np.nanmax(lower, axis=1)
                    # a lower bound beyond every measured value marks a better matching than measured
                    score = np.where(np.isfinite(rl_f), rl_f, lower_f)
                    best = int(np.nanargmax(score))
                    summary.append('Return loss of the antenna (mean over the gains; ">": reflection below the '
                                   'detector range):')
                    for f, r_, lb in zip(freqs, rl_f, lower_f):
                        if math.isfinite(r_):
                            summary.append(f'  {f / 1e6:8.1f} MHz: {r_:5.1f} dB')
                        elif math.isfinite(lb):
                            summary.append(f'  {f / 1e6:8.1f} MHz: > {lb:.1f} dB')
                    bound = not math.isfinite(rl_f[best])
                    summary.append(f'Best matching at {freqs[best] / 1e6:g} MHz ({"> " if bound else ""}'
                                   f'{score[best]:.1f} dB)')
        for f, why in result['reasons'].items():
            summary.append(f'  {f / 1e6:g} MHz: {why}')
        return out

    def _store_reference(self, analysed, timestamp):
        """ The dac result becomes the reference of the next chain measurements (status variable). """
        freqs = analysed['x'] if analysed['mode'] == 'sweep' else [analysed['frequency']]
        rows = [(float(f), int(z), float(o)) for f, z, o in zip(freqs, analysed['nqz'], analysed['offsets'])
                if math.isfinite(o)]
        if not rows:
            return
        self._dac_reference = dict(date=timestamp, freq_hz=[r[0] for r in rows], nqz=[r[1] for r in rows],
                                   offset=[r[2] for r in rows])

    def _store_forward_reference(self, analysed, timestamp, setup):
        """ A port2 / port3_open result gives the power sent to port 2 for later port3_antenna runs. """
        rows, sent = analysed['rows'], analysed['row_sent']
        ok = np.isfinite(sent)
        if not np.any(ok):
            return
        self._forward_reference = dict(date=timestamp, setup=setup, freq_hz=[float(f) for f in rows[ok, 0]],
                                       gain=[float(g) for g in rows[ok, 2]], power=[float(p) for p in sent[ok]])

    @staticmethod
    def _forward_at(reference, frequency, gain):
        """ Power sent to port 2 (dBm) at (frequency, gain) from a forward reference: linear in log(gain) between
        the measured gains (no extrapolation), linear in frequency between the measured frequencies (or the same
        frequency within 1 MHz). NaN outside.
        """
        if not reference:
            return math.nan
        f_all = np.array(reference['freq_hz'], dtype=float)
        g_all = np.array(reference['gain'], dtype=float)
        p_all = np.array(reference['power'], dtype=float)

        def at(f0):
            sel = np.abs(f_all - f0) < 1e3
            g, p = g_all[sel], p_all[sel]
            if not len(g) or not g.min() * 0.999 <= gain <= g.max() * 1.001:
                return math.nan
            order = np.argsort(g)
            return float(np.interp(math.log10(gain), np.log10(g[order]), p[order]))

        freqs = np.unique(f_all)
        near = freqs[np.abs(freqs - frequency) < 1e6]
        if len(near):
            return at(near[np.argmin(np.abs(near - frequency))])
        below, above = freqs[freqs < frequency], freqs[freqs > frequency]
        if not len(below) or not len(above):
            return math.nan
        f1, f2 = below.max(), above.min()
        p1, p2 = at(f1), at(f2)
        return p1 + (p2 - p1) * (frequency - f1) / (f2 - f1)

    @staticmethod
    def _reference_offset(reference, frequency, nqz):
        f = np.array(reference['freq_hz'], dtype=float)
        z = np.array(reference['nqz'], dtype=int)
        o = np.array(reference['offset'], dtype=float)
        sel = z == nqz
        f, o = f[sel], o[sel]
        if not len(f):
            return math.nan
        if len(f) == 1:
            return float(o[0]) if abs(f[0] - frequency) < 1e6 else math.nan
        if not f.min() <= frequency <= f.max():
            return math.nan
        order = np.argsort(f)
        return float(np.interp(frequency, f[order], o[order]))

    # ---------------------------------------------------------------- saving
    def _save(self, result, analysed, timestamp):
        setup = result['setup']
        if result['mode'] == 'sweep':
            what = f'sweep_{result["freqs"][0] / 1e6:.0f}-{result["freqs"][-1] / 1e6:.0f}MHz'
        else:
            what = f'{result["freqs"][0] / 1e6:.0f}MHz'
        simulated = bool(getattr(self._microwave(), 'is_simulated', False))
        nametag = f'rfsoc_power_{setup}_{what}' + ('_SIMULATION' if simulated else '')
        rows = analysed['rows']
        data = np.column_stack([rows[:, 0], rows[:, 1], rows[:, 2], rows[:, 3], rows[:, 4], rows[:, 5],
                                analysed['usable'].astype(float), analysed['row_sent'], analysed['row_reflected'],
                                analysed['row_return_loss']]) if len(rows) else np.zeros((0, 10))
        metadata = {'setup': f'{setup}: {SETUPS[setup]}', 'attenuation (dB)': result['attenuation'],
                    'measured': result['timestamp'], 'Nyquist zone setting (0 = auto)': result['nqz_setting'],
                    'average (s)': result['average'], 'settle (s)': result['settle'],
                    'outputs off, measured point (dBm)': result['floor'],
                    'circulator pass loss (dB)': self._circulator_pass_loss,
                    'detector calibration': 'measured' if getattr(self._detector(), 'calibration_measured', False)
                    else 'datasheet (1-2 dB)',
                    'note': result['note'], 'simulated board': simulated}
        if result.get('reference'):
            metadata['DAC reference'] = result['reference']['date']
        if result.get('forward_reference'):
            metadata['power sent from'] = (f'{result["forward_reference"]["setup"]} measurement of '
                                           f'{result["forward_reference"]["date"]}')
        # the file header is written by configparser, which refuses '%' (interpolation syntax)
        metadata = {k: v.replace('%', ' percent') if isinstance(v, str) else v for k, v in metadata.items()}
        notes = '\n'.join(analysed['summary']).replace('%', ' percent')
        headers = ['frequency (Hz)', 'Nyquist zone', 'gain (DAC units)', 'measured point (dBm)',
                   'detector input (dBm)', 'detector (V)', 'usable for the fit (1/0)',
                   'power sent to port 2 / antenna (dBm)', 'reflected back into port 2 (dBm)', 'return loss (dB)']
        try:
            storage = TextDataStorage(root_dir=self.module_default_data_dir)
            path, _, _ = storage.save_data(data, metadata=metadata, notes=notes,
                                           nametag=nametag, timestamp=timestamp, column_headers=headers)
            storage.save_thumbnail(self._figure(analysed, simulated), file_path=path.rsplit('.', 1)[0])
            self.log.info(f'Power calibration saved: {path}')
            if result['mode'] == 'sweep':
                gains = analysed['gains']
                headers = ['frequency (Hz)'] + [f'gain {g}' for g in gains]
                matrices = [('_matrix', analysed['power'], 'power at the measured point (dBm)')]
                if setup == 'port3_antenna':
                    matrices.append(('_return_loss', analysed['return_loss'], 'return loss of the antenna (dB)'))
                for tag, values, content in matrices:
                    meta = dict(metadata, content=f'{content}, rows = frequencies, columns = gains; NaN outside the '
                                                  f'detector range or not measured')
                    storage.save_data(np.column_stack([analysed['x'], values]), metadata=meta, nametag=nametag + tag,
                                      timestamp=timestamp, column_headers=headers)
        except Exception:
            self.log.exception('Could not save the power calibration:')

    def _figure(self, a, simulated=False):
        from matplotlib import cm
        from matplotlib.figure import Figure
        setup, sweep = a['setup'], a['mode'] == 'sweep'
        antenna_setup = setup == 'port3_antenna'
        panels = ['power']
        if a.get('antenna') is not None:
            panels.append('antenna')
        panels.append('return_loss' if antenna_setup else 'compression')
        if np.any(np.isfinite(a['path_gain'])):
            panels.append('path')
        fig = Figure(figsize=(5.2 * len(panels), 4.6))
        axes = dict(zip(panels, np.atleast_1d(fig.subplots(1, len(panels)))))
        x = a['x'] / 1e6 if sweep else a['x']
        g_line = np.logspace(np.log10(max(1, x.min() if len(x) else 1)), np.log10(self.FULL_SCALE_GAIN))

        def curves(ax, values):
            n_gains = len(a['gains'])
            for j, g in enumerate(a['gains']):
                color = cm.viridis(j / max(1, n_gains - 1)) if n_gains > 6 else None
                ax.plot(x, values[:, j], 'o-', ms=3, color=color,
                        label=f'gain {g}' if n_gains <= 6 or j in (0, n_gains - 1) else None)

        ax = axes['power']
        if sweep:
            curves(ax, a['power'])
            ax.plot(x, a['cal_power'], 'k--', lw=1, label=f'gain {self.CAL_GAIN} (fit)')
        else:
            ax.semilogx(x, a['point'], 'o', label='measured')
            if math.isfinite(a['offset']):
                ax.semilogx(g_line, a['offset'] + 20 * np.log10(g_line), '-', lw=1,
                            label=f'P (dBm) = {a["offset"]:.2f} + 20 log10(gain)')
            ax.axhline(a['floor'], color='gray', ls=':', label='outputs off')
        ax.set_ylabel('DAC_B output (dBm)' if setup == 'dac' else 'measured point (dBm)')
        ax.set_title('Power at the detector side' if setup != 'dac' else 'DAC_B power')
        ax.legend(fontsize=7)
        if 'antenna' in axes:
            ax = axes['antenna']
            if antenna_setup:
                if sweep:
                    curves(ax, a['absorbed'])
                    ax.set_title('Power absorbed by the antenna')
                else:
                    ax.semilogx(x, a['antenna'], 's-', ms=4, label='sent (reference measurement)')
                    ax.semilogx(x, a['reflected'], 'v', label='reflected')
                    ax.semilogx(x, a['absorbed'], 'o', label='absorbed (sent - reflected)')
                    ax.set_title('Antenna: sent, reflected, absorbed')
            else:
                if sweep:
                    curves(ax, a['antenna'])
                else:
                    ax.semilogx(x, a['antenna'], 'o', color='C2', label='measured')
                    if math.isfinite(a['offset']):
                        shift = a['forward_shift']
                        ax.semilogx(g_line, a['offset'] + shift + 20 * np.log10(g_line), '-', lw=1,
                                    label=f'P (dBm) = {a["offset"] + shift:.2f} + 20 log10(gain)')
                ax.set_title('Power sent to the antenna (port 2)')
            ax.set_ylabel('dBm')
            ax.legend(fontsize=7)
        if 'compression' in axes:
            ax = axes['compression']
            if sweep:
                ax.plot(x, a['compression'], 'o-', ms=3)
                ax.set_title(f'Deviation from linear at gain {a["top_gain"]}')
            else:
                ax.semilogx(x, a['compression'], 'o-')
                ax.set_title('Deviation from linear (compression < 0)')
            ax.axhline(0, color='gray', lw=0.8)
            ax.set_ylabel('measured - linear fit (dB)')
        if 'return_loss' in axes:
            ax = axes['return_loss']
            if sweep:
                curves(ax, a['return_loss'])
                ax.plot(np.repeat(x[:, None], len(a['gains']), axis=1).ravel(), a['rl_lower'].ravel(), '^',
                        color='gray', ms=5, label='more than (reflection below the detector range)')
            else:
                ax.semilogx(x, a['return_loss'], 'o-', label='measured')
                ax.semilogx(x, a['rl_lower'], '^', color='gray', ms=6,
                            label='more than (reflection below the detector range)')
            ax.legend(fontsize=7)
            ax.set_ylabel('return loss (dB)')
            ax.set_title('Return loss of the antenna (sent - reflected)')
        if 'path' in axes:
            ax = axes['path']
            (ax.plot if sweep else ax.semilogx)(x, a['path_gain'], 'o-', ms=3)
            lo, hi = self.amplifier_gain_range
            ax.axhspan(lo, hi, color='orange', alpha=0.1, label=f'amplifier datasheet {lo:g}-{hi:g} dB')
            ax.set_ylabel('port 2 - DAC (dB)')
            ax.set_title('Gain DAC -> port 2' + (f' (gain {a["path_gain_at"]})' if sweep else ''))
            ax.legend(fontsize=7)
        for ax in axes.values():
            ax.set_xlabel('frequency (MHz)' if sweep else 'generator gain (DAC units)')
            ax.grid(alpha=0.3, which='both')
            if sweep:
                ax.axvline(a['fs'] / 2e6, color='red', ls=':', lw=0.8)
                if a['amplified']:
                    lo, hi = a['circulator_band']
                    if a['x'].min() < lo:
                        ax.axvspan(a['x'].min() / 1e6, lo / 1e6, color='gray', alpha=0.12)
                    if a['x'].max() > hi:
                        ax.axvspan(hi / 1e6, a['x'].max() / 1e6, color='gray', alpha=0.12)
        what = (f'{a["x"][0] / 1e6:g}-{a["x"][-1] / 1e6:g} MHz' if sweep else
                f'{a["frequency"] / 1e6:g} MHz, Nyquist zone {int(a["nqz"][0])}')
        fig.suptitle(f'RFSoC power, setup "{setup}" ({a["attenuation"]:g} dB in front of the detector), '
                     f'{what}\nmeasured {a["timestamp"]}' + (' - SIMULATION' if simulated else ''), fontsize=10)
        fig.tight_layout()
        return fig
