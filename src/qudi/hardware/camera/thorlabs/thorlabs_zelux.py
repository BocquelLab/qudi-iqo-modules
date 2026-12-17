# -*- coding: utf-8 -*-
"""
Qudi hardware module for the Thorlabs Zelux cameras (CS165MU / CS165CU and other cameras of the Thorlabs Scientific
Camera SDK, "TSI"), through Thorlabs' Python package thorlabs_tsi_sdk.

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

import os
import time

import numpy as np

from qudi.core.configoption import ConfigOption
from qudi.util.mutex import Mutex
from qudi.interface.camera_interface import CameraInterface


class ThorlabsZelux(CameraInterface):
    r""" Thorlabs Zelux camera (Scientific Camera SDK) for the qudi camera logic / GUI.

    Needs Thorlabs' Python package thorlabs_tsi_sdk in qudi-env (from the "Scientific Camera Support" download,
    Python toolkit: pip install --no-deps thorlabs_tsi_camera_python_sdk_package.zip). Version 1.2.0 brings its own
    Windows DLLs; only for a package without them, dll_path gives the folder of thorlabs_tsi_camera_sdk.dll. The
    package is loaded in on_activate only, so qudi starts without it. ThorImageCAM must be closed while qudi uses the camera (one program at a time).

    Exposure in s, gain in dB (cameras without gain: 0, setting refused). Single frame: software trigger, waits for
    the frame. Live: the camera runs continuously, get_acquired_data returns the newest frame. Colour (Bayer)
    sensors: bayer_mode 'bin2' returns a grey image of half the size (mean of each 2 x 2 cell), 'raw' the mosaic.

    Example config for copy-paste:

    zelux_camera:
        module.Class: 'camera.thorlabs.thorlabs_zelux.ThorlabsZelux'
        options:
            serial_number: ''  # optional, '' = first camera found
            dll_path: ''  # optional, '' = the DLLs inside the Python package
            default_exposure: 0.05  # s
            default_gain: 0.0  # dB
            binning: 1  # optional, same in x and y
            bayer_mode: 'bin2'  # optional, colour sensors only: 'bin2' or 'raw'
    """

    _serial_number = ConfigOption(name='serial_number', default='')
    _dll_path = ConfigOption(name='dll_path', default='')
    _default_exposure = ConfigOption(name='default_exposure', default=0.05)
    _default_gain = ConfigOption(name='default_gain', default=0.0)
    _binning = ConfigOption(name='binning', default=1)
    _bayer_mode = ConfigOption(name='bayer_mode', default='bin2')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = Mutex()
        self._sdk = None
        self._cam = None
        self._dll_handle = None
        self._is_bayer = False
        self._live = False
        self._armed = False
        self._last_frame = None
        self._name = ''

    # ---------------------------------------------------------------- module lifecycle
    def on_activate(self):
        if self._bayer_mode not in ('bin2', 'raw'):
            raise ValueError(f'bayer_mode must be "bin2" or "raw", not "{self._bayer_mode}"')
        dll_path = str(self._dll_path or '').strip()
        if dll_path:
            if not os.path.isfile(os.path.join(dll_path, 'thorlabs_tsi_camera_sdk.dll')):
                raise RuntimeError(f'thorlabs_tsi_camera_sdk.dll not found in "{dll_path}" (option dll_path)')
            os.environ['PATH'] = dll_path + os.pathsep + os.environ.get('PATH', '')
            self._dll_handle = os.add_dll_directory(dll_path)
        try:
            from thorlabs_tsi_sdk.tl_camera import TLCameraSDK, OPERATION_MODE
            from thorlabs_tsi_sdk.tl_camera_enums import SENSOR_TYPE
        except ImportError as err:
            raise RuntimeError('Python package thorlabs_tsi_sdk missing in qudi-env: pip install --no-deps '
                               'thorlabs_tsi_camera_python_sdk_package.zip (Thorlabs Scientific Camera Support, '
                               'Python toolkit).') from err

        self._sdk = TLCameraSDK()
        try:
            serials = list(self._sdk.discover_available_cameras())
            if not serials:
                raise RuntimeError('No Thorlabs TSI camera found (USB cable, or ThorImageCAM still open?).')
            serial = str(self._serial_number or '').strip()
            if serial and serial not in serials:
                raise RuntimeError(f'Camera {serial} not found; available: {serials}')
            serial = serial or serials[0]
            self._cam = self._sdk.open_camera(serial)
            cam = self._cam
            self._check_replies()
            cam.operation_mode = OPERATION_MODE.SOFTWARE_TRIGGERED
            if int(self._binning) > 1:
                cam.binx = int(self._binning)
                cam.biny = int(self._binning)
            try:
                self._is_bayer = cam.camera_sensor_type == SENSOR_TYPE.BAYER
            except Exception as err:
                self._is_bayer = False
                self.log.warning(f'Sensor type not readable, treated as monochrome: {err}')
            self._name = f'Thorlabs {cam.model} {serial}'
            self.log.info(f'Connected to {self._name}: {cam.image_width_pixels} x {cam.image_height_pixels} '
                          f'pixels, {cam.bit_depth} bit, {"colour (Bayer)" if self._is_bayer else "monochrome"}.')
            self.set_exposure(self._default_exposure)
            if self._has_gain():
                self.set_gain(self._default_gain)
        except Exception:
            self._close()
            raise

    def on_deactivate(self):
        try:
            self.stop_acquisition()
        except Exception as err:
            self.log.warning(f'Camera not stopped cleanly: {err}')
        self._close()

    def _close(self):
        for obj in (self._cam, self._sdk):
            if obj is not None:
                try:
                    obj.dispose()
                except Exception as err:
                    self.log.warning(f'Thorlabs SDK not closed cleanly: {err}')
        self._cam = None
        self._sdk = None
        self._armed = False
        self._live = False
        if self._dll_handle is not None:
            try:
                self._dll_handle.close()
            except Exception:
                pass
            self._dll_handle = None

    # ---------------------------------------------------------------- interface methods
    def get_name(self):
        return self._name

    def get_size(self):
        w, h = self._cam.image_width_pixels, self._cam.image_height_pixels
        if self._is_bayer and self._bayer_mode == 'bin2':
            return w // 2, h // 2
        return w, h

    def support_live_acquisition(self):
        return True

    def start_live_acquisition(self):
        with self._lock:
            self._disarm()
            self._cam.frames_per_trigger_zero_for_unlimited = 0
            self._cam.image_poll_timeout_ms = 0
            self._cam.arm(2)
            self._armed = True
            self._live = True
            self._cam.issue_software_trigger()
        return True

    def start_single_acquisition(self):
        """ Takes one frame and waits for it (get_acquired_data then returns it). """
        with self._lock:
            self._disarm()
            cam = self._cam
            cam.frames_per_trigger_zero_for_unlimited = 1
            timeout_ms = int(cam.exposure_time_us / 1000) + 2000
            cam.image_poll_timeout_ms = timeout_ms
            cam.arm(2)
            self._armed = True
            try:
                cam.issue_software_trigger()
                deadline = time.monotonic() + timeout_ms / 1000 + 1
                frame = None
                while frame is None and time.monotonic() < deadline:
                    frame = cam.get_pending_frame_or_null()
                if frame is None:
                    raise RuntimeError('No frame from the camera within the timeout.')
                self._last_frame = self._convert(frame.image_buffer)
            finally:
                self._disarm()
        return True

    def stop_acquisition(self):
        with self._lock:
            self._disarm()
        return True

    def get_acquired_data(self):
        """ Newest frame (live: all pending frames are read, the last one kept). """
        with self._lock:
            if self._live and self._armed:
                newest = None
                for _ in range(10):  # bounded: never stay here if frames arrive faster than they are read
                    frame = self._cam.get_pending_frame_or_null()
                    if frame is None:
                        break
                    newest = np.array(frame.image_buffer, copy=True)  # only valid until the next poll
                if newest is not None:
                    self._last_frame = self._convert(newest)
            if self._last_frame is None:
                w, h = self.get_size()
                return np.zeros((h, w), dtype=np.uint16)
            return self._last_frame

    def set_exposure(self, exposure):
        with self._lock:
            low, high = self._cam.exposure_time_range_us
            us = int(round(float(exposure) * 1e6))
            if not low <= us <= high:
                raise ValueError(f'Exposure {exposure} s outside the camera range {low * 1e-6:g} .. {high * 1e-6:g} s')
            self._cam.exposure_time_us = us
            return self._cam.exposure_time_us * 1e-6

    def get_exposure(self):
        with self._lock:
            return self._cam.exposure_time_us * 1e-6

    def set_gain(self, gain):
        with self._lock:
            if not self._has_gain():
                raise ValueError('This camera has no adjustable gain.')
            low, high = self._cam.gain_range
            low_db, high_db = self._cam.convert_gain_to_decibels(low), self._cam.convert_gain_to_decibels(high)
            if not low_db <= float(gain) <= high_db:
                raise ValueError(f'Gain {gain} dB outside the camera range {low_db:g} .. {high_db:g} dB')
            self._cam.gain = self._cam.convert_decibels_to_gain(float(gain))
            return self._cam.convert_gain_to_decibels(self._cam.gain)

    def get_gain(self):
        with self._lock:
            if not self._has_gain():
                return 0.0
            return float(self._cam.convert_gain_to_decibels(self._cam.gain))

    def get_ready_state(self):
        return self._cam is not None and not self._armed

    # ---------------------------------------------------------------- helpers
    def _check_replies(self):
        """ The camera can get out of step with the SDK (seen 2026-12-15: every answer belonged to another question,
        e.g. image width -40547). Reopening does not help, only unplugging the camera. Refuse to run like that. """
        cam = self._cam
        try:
            model = str(cam.model).strip()
            width, height = cam.image_width_pixels, cam.image_height_pixels
            low, high = cam.exposure_time_range_us
            problem = None
            if not 0 < len(model) <= 40 or ' ' in model:
                problem = f'model "{model[:40]}"'
            elif width < 16 or height < 16:
                problem = f'image size {width} x {height}'
            elif not 0 <= low < high:
                problem = f'exposure range {low} .. {high} us'
        except Exception as err:
            problem = str(err)
        if problem:
            raise RuntimeError(f'The camera gives nonsensical answers ({problem}). Unplug its USB cable, wait 10 s, plug '
                               f'it in again, then activate this module again (ThorImageCAM closed).')

    def _has_gain(self):
        low, high = self._cam.gain_range
        return high > low

    def _disarm(self):
        if self._armed:
            self._cam.disarm()
        self._armed = False
        self._live = False

    def _convert(self, buffer):
        """ Copy of the SDK buffer (it is reused by the SDK); Bayer 2 x 2 cells averaged if bayer_mode is 'bin2'. """
        img = np.array(buffer, copy=True)
        if self._is_bayer and self._bayer_mode == 'bin2':
            h, w = (img.shape[0] // 2) * 2, (img.shape[1] // 2) * 2
            img = img[:h, :w].reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3))
        return img
