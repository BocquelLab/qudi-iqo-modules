# Changelog

## Pre-Release

### Breaking Changes
- Improved pulse envelope handling by introducing the `PulseEnvelope` `dataclass`
- Improved representation of `DDMethods` to properly store it in measurement data
- Improved representation of `PulseEnvelopeType` to properly store it in measurement data

### Bugfixes
- Fix `installtion.py` for arbitrary Python versions
- Fixed tests for `rpyc>6`
- Fixed `sequence_generator_logic` configuration in `default.cfg`
- Fix several `POIManagerGUI` `PySide6` bugs
- Fix discovery of `AltPlotMethodBase` subclasses
- Fix NI IO for only analog input channels.
- bug fixes for millennia eV laser
- Fixed data trace generation for `FastCounterDummy` in gated and ungated modes, so that measurements yield a clean oscillation for an arbitrary number of points
- Fixed laser polling in `laser_logic.LaserLogic._query_loop_body` to leave `laser_logic` stuck in locked module state

### New Features
- BocquelLab: parameter sweep logic and GUI (`logic/bocquellab/parameter_sweep_logic.py`, `gui/bocquellab/parameter_sweep`): repeats an ODMR scan (vs microwave power) or the loaded pulsed sequence, e.g. Rabi (vs microwave power or frequency) through the existing logic modules; live 2D map, fit per step (Lorentzian dip / decaying sine), fit result vs the swept parameter, optional refocus every n steps with the laser switched to constant power and back; laser power as a third swept parameter; Save button with name tag (also during a sweep): 2D matrix file (row 0 = x axis, column 0 = swept values, `numpy.loadtxt`), fit results vs set and applied value, figure, all settings of the used measurement, sweep and laser in the header; display selector Contrast / Normalized / Signal for map and trace
- BocquelLab pulsed GUI: "Stop after" time and / or sweeps (Analysis tab) for measurements started with its Start button, optional auto-save
- BocquelLab: "auto-save" check boxes in the ODMR, pulsed, confocal scan (per dock), pulsed ODMR and saturation GUIs: save at the end of a measurement started with the box ticked
- BocquelLab: pulsed ODMR logic and GUI (`pulsed_odmr_logic`, `gui/bocquellab/pulsed_odmr`) with a pi pulse from the Rabi fit, predefined method `pulsed_odmr_point`, averaged sweeps, Lorentzian fit, refocus, previous pulsed settings restored
- BocquelLab: predefined methods `ramsey_pulses` and `hahnecho_pulses` with the pi/2, pi and 3pi/2 lengths typed in (pulse offset of the RFSoC microwave edges), log or linear tau
- Thorlabs Zelux camera driver (`camera.thorlabs.thorlabs_zelux.ThorlabsZelux`, `CameraInterface`, Thorlabs Scientific Camera SDK)
- BocquelLab: saturation curve logic and GUI (`saturation_logic`, `gui/bocquellab/saturation`), replaces the `saturation_curve.py` script: power calibration, NV and background sweeps, fit
- BocquelLab: one save name tag shared by the ODMR, pulsed, confocal scan and parameter sweep GUIs (`gui/bocquellab/shared_save_tag.py`): typing in one save field fills all the others, GUIs opened later start with it; qudi session only
- BocquelLab: "Contrast" second plot in the pulsed analysis tab (`logic/pulsed/alt_plot_methods/bocquellab_contrast_alt_plot.py`): (S / S_bright - 1) x 100 %, S_bright = mean of the highest 10 % of the points
- BocquelLab: RFSoC microwave power calibration logic and GUI (`rfsoc_power_calibration_logic`, `gui/bocquellab/rfsoc_power_calibration`): DAC alone, amplifier chain or both, one frequency or a frequency sweep, estimated power at the antenna; test tone method in `rfsoc_microwave`, simulated USBADC detector for `dummy.cfg`
- Refactored pulsed logic modules to use module finder that was added to core
- Added hardware file `hardware.ni_x_series.ni_x_series_counter` to use NI 63xx cards as fastcounters for pulsed measurements.
- Added resizeable `PulseBlockEditor` columns in `pulsed_gui`
- Added pulse shaping to the `pulsed` tool chain
- supporting custom alternative plots in pulsed analysis
- Added selectable `ScanningOptimizeLogic` optimization methods
- Added `gaussian unrestricted` and `maximum` optimization methods to `ScanningOptimizeLogic`
- Supported pyvisa for coherent obis laser
- Added Magnet Toolchain
- Added `hardware.bocquellab.mw_source_srssg.BocquelLabMicrowaveSRSSG`: SRS SG380 driver with a configurable RF power limit (`max_power`) and warning threshold (`warning_power`); front panel shows the parameter changed last; RF output state read-back
- Added `hardware.bocquellab.ni_stepped_odmr_counter.NISteppedOdmrCounter`: ODMR counting on NI X-series cards for a microwave source without hardware list trigger (SRS SG384): per point the source is stepped (`trigger_scan_point`, *TRG), then APD pulses are counted during a hardware-timed gate; NI tasks set up once per sweep (~0.5 ms overhead per point)
- Added BocquelLab ODMR logic and GUI (`logic.bocquellab.odmr_logic`, `gui.bocquellab.odmr.odmrgui`): microwave frequency, power and RF state read back after each change made by qudi, shown in a "Microwave readback" dock
- Added BocquelLab time series GUI and logic (`gui.bocquellab.time_series`, `logic.bocquellab.time_series_reader_logic`): channel display names from config (value displays, dialogs, saved column headers), count rates in kcps with all APDs on one axis, one value display per channel, optional APD sum trace and display, newly configured channels switched on automatically, moving average saved in trace snapshots
- Added `hardware.bocquellab.awg_keysight_m8190a.BocquelLabAWGM8190A`: Keysight M8190A driver with a hard analog amplitude limit (`max_amplitude`, refuses higher values instead of clipping), outputs locked to the direct DAC path (route and amplitude read back before every start), outputs switched off on deactivation, activation fails if the AWG cannot be reached; AXIe backplane reference clock (no internal one); fixes for the inherited driver: waveforms can be written with any channel activation (not only 'all'), `load_waveform`/`load_sequence` return a dict as required by `PulserInterface`, waveform names containing `_ch` (e.g. the upload benchmark) are deleted/rewritten correctly, `pulser_on` switches on only the outputs of the selected activation config (the inherited driver switched on both, so the next waveform with e.g. `ch1_2mrk` failed)
- Fixed `hardware.ni_x_series.ni_x_series_counter` not importing on Python < 3.12 (backslash inside f-string expressions)
- Added `hardware.laser.cobolt_06_laser.Cobolt06Laser`: Cobolt 06-01 Series lasers (via `pycobolt`) for the `SimpleLaserInterface` laser toolchain
- Added `hardware.bocquellab.rfsoc_qick_board.RFSoCQickBoard`: connection to the RFSoC4x2 / QICK board (Pyro4) shared by the RFSoC modules, with a mandatory hard generator gain limit (`max_gain`, programs above it are refused), single-user access (`claim` / `release`), outputs off on (de)activation and a simulated board (`simulate: True`, package `rfsoc_nv` of the RFSoC-NV repository) that runs the compiled tProc program and returns synthetic counts
- Added `hardware.bocquellab.rfsoc_microwave.RFSoCMicrowave`: an RFSoC4x2 / QICK generator as `MicrowaveInterface` source (CW and jump-list scans stepped with `trigger_scan_point()`, e.g. by `NISteppedOdmrCounter`), power in dBm through a one-point gain calibration (config, marked as not measured), mandatory `max_gain` that refuses instead of clipping, output off when a scan or CW stops and on deactivation
- Added `hardware.bocquellab.rfsoc_sim_odmr_counter.RFSoCSimOdmrCounter`: `NISteppedOdmrCounter` without NI card, counting the APD of the simulated RFSoC experiment (tests without hardware)
- Added `hardware.bocquellab.rfsoc_pulser.RFSoCPulser`: the RFSoC4x2 / QICK as `PulserInterface` pulse generator with digital channels only (PMOD pins and one channel that gates the microwave generator), endless repetition without gap, 3.2552 ns time grid, mandatory `max_gain`; sequences that do not fit the 1024-instruction program memory or are too dense for the processor are refused when loaded
- Added `hardware.bocquellab.rfsoc_pulsed_microwave.RFSoCPulsedMicrowave`: "ext. microwave" of the pulsed measurement logic for the RFSoC pulser (frequency and power in dBm of its microwave pulses, using the calibration of `RFSoCMicrowave`)
- Added `hardware.bocquellab.rfsoc_sim_fast_counter.RFSoCSimFastCounter`: gated fast counter on the simulated RFSoC experiment, standing in for the NI gated counter (tests without hardware)
- `gui.bocquellab.odmr.odmrgui.BocquelLabOdmrGui` no longer raises an error at start-up when 0 dBm is outside the power range of the microwave source
- Added `hardware.bocquellab.usbadc.BocquelLabUsbAdc`: the lab's USBADC board (USB CDC, read only) as `ProcessValueInterface` for the ZX47-40LN-S+ microwave power detector: power in dBm from a calibration table (datasheet curve until measured) plus attenuation, detector voltage, detector temperature; corrects the firmware's 3.0 V ADC scaling (`voltage_scale`)
- `gui.bocquellab.power_monitor.power_monitor_gui.PowerMonitorGui` shows dBm, dB and °C without SI prefix (0.5 dBm was shown as "500 mdBm")
- Added `hardware.bocquellab.attocube_anc300.AttocubeANC300`: switches attocube ANC300 / ANM200 scanner axes between GND and DC-IN over the Ethernet console (GND on activation and deactivation, DC-IN read back)
- Added `hardware.bocquellab.attocube_ni_scanning_probe_interfuse.AttocubeNiScanningProbeInterfuse`: NI scanning probe interfuse that sets the NI outputs to the range start before switching the ANC300 to DC-IN, and ramps them to the range start before grounding on deactivation; restores the last cursor position (saved to a file at every move, survives a crash) after switching DC-IN on (`restore_position`)
- Added `hardware.bocquellab.attocube_xyz_scanner.AttocubeXYZScanner`: scanning probe hardware with the NI-driven x/y axes plus a z axis on an ANC300 axis in offset mode (focus, optimizer z, stepped z scans counted with the NI card); `AttocubeANC300` gained offset mode (`offset_max_voltage`, `enable_offset`, `offset_session`, voltages outside the limit refused)
- `AttocubeXYZScanner`: xz / yz scans with z as the slow axis (one NI line per z step, forward and back data)
- `AttocubeNiScanningProbeInterfuse`, `AttocubeXYZScanner`: the scanner stays at the last scanned point after a scan (new option `return_after_scan`, default `False`); the NI outputs no longer jump back to the pre-scan voltage when the scan frame ends
- `gui.bocquellab.scanning.scannergui.BocquelLabScannerGui`: Forward / Backward image selector per scan dock, no scanner move when a scan ends or the history is restored
- Added `gui.bocquellab.scanning.scannergui.BocquelLabScannerGui`: upstream scanner GUI that reloads the last scan images at start-up without moving the scanner

### Other
- Disabled workflow triggers on a draft PR
- Displaying Qudi logs in the test workflow upon test failure
- Fixed automatic testing workflows

## Version 1.0.0

### Breaking Changes

- Dropped `Python 3.8` support
- Changed path order so `qudi-iqo-modules` always is first in resolution order and thus overwrites e.g. `qudi-core` definitions
- Dropped `Python 3.9` support

### Bugfixes
- Fixed scanning_probe_logic with netobtain so that the module works with a remote server connection
- Fixed code suggestions for `Connector` objects
- Fixed Keysight AWG's from breaking when setting the external reference clock through the configuration file
- Fixed ``laser_logic`` to work with remote laser hardware
- Fixed typo in ``MicrowaveAnritsu.on_activate`` preventing the module from activating
- Fixed `KeysightM8195A` not loading `PulseBlock`s in the pulsed main GUI
- Fixed counting length for the `t1_sequencing` predefined generate method for a gated counter
- Fixed sampling functions inheritance of parameters
- Improved error handling of `sample_pulse_block_sequence`, `sample_pulse_sequence`

### New Features
- changed to a better valid `PredefinedGenerator` class discovery method for the pulsed tool chain
- Added Spectrum Instrumentation AD converter as fast counter hardware file
- Added workflows for verifying that new versions of dependencies do not break qudi
- Added improved Gaussian fit methods to the Repo, replacing `qudi-core`'s Gaussian fit methods
- Added the `PredefinedGeneratorBase._get_sequence_count_length` method to easily and correctly determine the count length of `PulseSequence` objects similar to `PredefinedGeneratorBase._get_ensemble_count_length`
- Restricted `gaussian` optimization logic to optimization range
- Added ability to toggle laser polling in the laser GUI

### Other
- Updated versions for Github actions to fix Node.js 20 deprecation warnings
- Fixed testing workflow by removing deprecated `python 3.8`
- Configured Github Action bot as author for the testing branch commits
- Workflows automatically fetch all possible python versions from the `pyproject.toml` for testing, tests that only use a singular Python version now use the latest possible Python version
- Tests now use `QudiKernel` instead of a custom remote server
- Added install script
- Updated install documentation
- Improved Github Actions dependency testing
- Added tests for scanning tool chain
- No more automatic multi-switch channel deactivation on the wavemeter by the `high_finesse_proxy` upon starting/stopping of instreamers. Only reactivate channels (e.g. after deactivation through GUI) if they are associated to a running instreamer.

## Version 0.6.0

**⚠ DEPRECATION WARNING**
In future releases, `python 3.8` support will be dropped to be able to upgrade to `numpy > 1.24` package versions.

### Breaking Changes
- Refactoring of data classes in `qudi.interface.scanning_probe_interface`. Will break custom modules
  implementing this interface.
- Add back scan data and back scan settings getter and setter methods
  to `qudi.interface.scanning_probe_interface`.
- Moved ConfigOption ScannerGui.optimizer_plot_dimensions to qudi.logic.scanning_optimize_logic.optimizer_sequence_dimensions and optimizer sequence creation is solely handled by logic

### Bugfixes
- Fix a crash of pulsed gui on reload of pulsed logic, e.g. sequence_generator_logic
- Fix failure of saving plots in `QDPlotLogic` when fiting is used.
- Improve handling of errors during start of a scan in the scanning probe toolchain.
- Now correct microwave phases in predefined method generate_hahnecho_exp()
- "NFiniteSamplingInput supporting both trigger polarities via ConfigOption
- Old ODMR fits are now removed when starting a new measurement
- Remove hardcoded limits of the setpoint in the PID gui.
- Fixed missing `plot_index` when calling `QDPlotLogic._remove_plot` in `QDPlotLogic._set_plot_count`
- Fixed `QDPlotterGui` example config
- Fixed psu-dependent bugs for laser_quantum_laser
- Laser logic does not automatically start query loop, gui will still start it on startup
- Optimization sequences other than [2D, 1D] are now working
- Fixed `t1_sequencing` predefined method's `counting_length` for gated mode
- `QDPlotterGui` will continue to show fit results if new plot was added
- Added `PulseSequence.generation_method_parameters` variable to correctly save `generation_method_parameters` of a `PulseSequence` and save these parameters in the output file
- Fixed `ScanningOptimizeLogic` crashing on first start when using scanner with less than the default 3 axes configured
- Fixed Keysight M8195A AWG sequence mode
- Fixed setting of digital channel amplitude of Keysight M819X AWG
- Fixed potential `scanning_optimize_logic` deadlock when starting the optimizer
- Fixed loading of most recent target when starting scanning GUI
- added `waiting_element` to `generate_t1_sequencing` method
- Fixed example config typo in `tektronix_awg70k.py`
- Fixed issue when using same pfi channel on two different ni cards for NI instreamer
- Fixed POI manager auto-find
- Fixed overwriting of file in scanner GUI when using custom nametag
- Fix failure of saving plots in `QDPlotLogic` when fiting is used
- Fixed StatusVar initialization in POI manager
- Fixed checker for optimizer plot dimensions in scanning toolchain
- Disconnect GUI widgets on deactivation of laser `LaserGui`
- Fix failure of saving plots in `QDPlotLogic` when fiting is used.


### New Features
- New `qudi.interface.scanning_probe_interface.ScanSettings` dataclass added.
- Checkers and clipping methods added to `qudi.interface.scanning_probe_interface.Constraints`
- Data classes of the scanning probe interface now have an improved hierarchy
  (e.g. `ScanData` contains `ScanSettings`).
- Improved scanning probe dummy: new image generator class, more realistic forward and backward scan simulation.
- Major refactoring of scanning probe toolchain, including scanning probe logic, optimizer logic and gui modules.
  Implementation of configurable backward scans.
- Add widgets to configure back scan resolution and frequency from scanning GUI.
- Add config option to save backward scan data to scanning data logic.
- Get current sweeps and runtime of fastcomtec fastcounter MCS6 when pulling the data trace.
- Re-introduced tilt correction (from old core) to the scanning probe toolchain.
- Improved support for Stanford Research Systems signal generators
- Expanded documentation of the microwave interface
- Add new hardware module for the PID laser control functionality of HighFinesse wavemeters.
- Added option to specify custom save file name in scanning GUI (PR #148)
- Add support for digital output to NI X-series finite sampling io
- Added fastcounter hardware file support for Adlink PCIe 9834
- Save and restore window position of various module GUIs
- Added DMC output mode for Keysight M8195A AWG
- Updated workflows to follow new 'pyproject.toml' release workflow
- Altered tektronix_awg70k hardware file to allow the use of the newer, B-series of Tektronix AWGs
- Added ruff configuration to `pyproject.toml` to standardize formatting
- Added Windfreak synthHD documentation
- Added cursor position in `Scan2DWidget` of the scanning toolchain
- Added scanning settings to scanning toolchain
- Updated Documentation in `basic_predefined_methods`

### Other
- Remove the (non-functional) wavemeter dummy based on the already removed wavemeter interface.
- Removed `setup.py` and moved fully to `pyproject.toml` instead.
- Updated .gitignore to better exclude unwanted files
- Fix typos in repo management documentation
- Added documentation on testing of `test.pypi.org` release
- Added some integration tests that run automatically via Github Actions on PRs and commits to main.

## Version 0.5.1

**⚠ DEPRECATION WARNING**
This is the last release before major changes in the interfaces of the scanning probe toolchain (see PR #97).
No action is required if you're using our `ni_scanning_probe_interfuse` hardware. If you integrated new hardware
into the scanning probe toolchain, you will be required to adapt to the new interface beyond this version.


### Breaking Changes
- Major rework of `qudi.interface.data_instream_interface.DataInStreamInterface`. Time series
toolchain and NI x-series hardware module have been adapted but custom modules relying on this
interface will break.
Configuration for time series toolchain needs changes as well. See `default.cfg` or module
docstrings.

### Bugfixes
- Disconnect GUI widgets on deactivation of laser `LaserGui`
- Fix failure of saving plots in `QDPlotLogic` when fiting is used.
- Basic data saving in `TimeSeriesReaderLogic` works now.
- Fix missing meta info `generation_method_parameters` that occurred for generated sequences with granularity mismatch.
- Ni Finite Sampling Input module now returns digital input channel values in "clicks/counts" per second and not "clicks/counts" per clock cycle
- Fix wrong asset name, non-invokable settings for AWG Tek 70k in sequence mode.
- Fix disfunctional `mw_source_smbv`
- Fix Keysight AWG sample rate only set-able with too coarse 10 MHz precision
- Fix various Poimanager crashes

### New Features
- Added remote streamer support to `TimeSeriesReaderLogic`.
- New `qudi.interface.data_instream_interface.SampleTiming` Enum added to `DataInStreamInterface`
constraints to allow non-uniform sampling mode.
- Pulsed and odmr now add fit parameters to saved meta data.
- New hardware module added that implements the HighFinesse wavemeter as a data instream device, replacing the old (non-functional) wavemeter toolchain.
- Add option to save waveforms and sequence information for debugging to pulser dummy
- Introduce plugins to the pulsed toolchain that allow more control over `generation_parameters` and can influence all loaded `pulse_objects`.

### Other
- Bumped `qudi-core` package minimum version requirement to v1.5.0
- Got rid of deprecated `qudi.core.interface` module usage
- Support for Python 3.10
- This version 0.5.1 fixes a requirement issue found while pushing release 0.5.0 to test-pypi

## Version 0.4.0
### Breaking Changes
- `QDPlotLogic` has changed its public method signatures
- `OkFpgaPulser` now has a mandatory config option pointing towards a directory with the bitfiles necessary.

### Bugfixes
- Resolved some issues with QDPlot GUI layouts and improved overall QDPlot GUI code quality
- catching null bytes in Keysight M3202A module
- 2D gaussian fit arguments changed to be compatible with the datafitting toolchain.
### New Features
- First stable version of new scanning toolchain (aka omniscan):
    - New `blocking` argument for scanner moves executed via `ScanningProbeInterface`
    - Multiple bugfixes for the new scanning toolchain with NICard.
    - The NiScanningProbeInterfuse now polls data in chunks and independent of logic calls, as it should be.
    - More meta data of scans in saved data
- Support for Zaber (linear) motorized stages (in `qudi.hardware.motor.zaber_motion`)
- Overhaul of QDPlot toolchain (GUI and logic) to improve stability and consistency as well as
adding minor GUI features.
- Added mixin `qudi.interface.mixins.process_control_switch.ProcessControlSwitchMixin` to provide
optional default implementation satisfying the `SwitchInterface` for process control hardware
modules implementing any of the interfaces contained in `qudi.interface.process_control_interface`
- Overhaul of PID toolchain: added units support, normalization option, gui reset feature,
dependency option for `process_control_dummy` to simulate PID control
- support for Thorlabs power meters using the TLPM driver
- pulsed toolchain: generation parameters of sequence saved as meta data

### Other
- Bumped `qudi-core` package minimum version requirement to v1.2.0
