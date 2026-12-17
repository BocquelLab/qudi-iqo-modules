# CLAUDE.md — qudi project guide

This repo is **qudi-iqo-modules** (fork `BocquelLab/qudi-iqo-modules`, upstream `Ulm-IQO`), installed in
*editable* mode into the conda env `qudi-env` next to **qudi-core 1.8.0** (normal install). qudi is a modular
Python/Qt (PySide6) framework for controlling lab experiments. Read this before changing code.

## Where things are on this machine

| What | Path |
|---|---|
| qudi-core 1.8.0 (installed package, never edit) | `C:\Users\bocj0388\AppData\Local\miniconda3\envs\qudi-env\Lib\site-packages\qudi\` → `core/`, `util/`, `gui/`, `logic/`, `tools/` |
| qudi-iqo-modules (this repo, editable install) | `C:\Software\qudi-iqo-modules\src\qudi\` → `hardware/`, `interface/`, `logic/`, `gui/`, `util/`, `default.cfg` |
| Config files (separate git repo `BocquelLab/qudi-config`) | `C:\Software\qudi-config\dummy.cfg`, `C:\Software\qudi-config\lab_setup.cfg` |
| Python 3.10 (`python` is **not** on PATH) | `C:\Users\bocj0388\AppData\Local\miniconda3\envs\qudi-env\python.exe`; `qudi.exe` in the env's `Scripts\` |
| Lab PC (user `dphy-bocquellab`; Cobolt laser on COM8) | env `C:\Users\dphy-bocquellab\.conda\envs\qudi-env\` (`python.exe`, `Lib\site-packages\qudi\`), logs `C:\Users\dphy-bocquellab\qudi\log\` |
| RFSoC repositories (lab PC; forks `BocquelLab/qick`, `/qick-dawg`, `/RFSoC-NV`), see "RFSoC4x2 / QICK" | `C:\Software\qick`, `C:\Software\qick-dawg`, `C:\Software\RFSoC-NV` |
| Logs | `C:\Users\bocj0388\qudi\log\` |
| Status variables (one YAML file per module) | `%APPDATA%\qudi\status-<Class>_<base>_<module_name>.cfg` |
| Last loaded config (re-used at next start) | `%APPDATA%\qudi\load.cfg` |

`qudi`, `qudi.hardware`, `qudi.interface`, `qudi.logic`, `qudi.gui` and `qudi.util` are **namespace packages**:
there is no `__init__.py` anywhere under `src/qudi/` and none must be added. `import qudi.hardware.x` resolves in
this repo, `import qudi.core.x` in site-packages, and `qudi.util` is merged from both (`src/sitecustomize.py`
puts this repo first so that same-named files here win over qudi-core's, e.g. in `qudi.util.fit_models`).

## Lab wiring

The setup wiring diagram is in `C:\Software\qudi-config\docs\nv_setup_wiring.pdf`. It must be read before
any work on counting, scanning, microwave, laser modulation or pulsed measurements.

Microwave power monitor: a Mini-Circuits ZX47-40LN-S+ detector on the circulator, read by the lab's **USBADC** board
(STM32, repository `BocquelLab/USBADC`, USB CDC on COM7 of the lab PC, USB ID FFFF:0001; it also makes the 28 V of the
amplifier and the detector's 5 V). Not the NI card, not the RFSoC. qudi module `hardware/bocquellab/usbadc.py`
(read only; never write its output pins from qudi, the board's open-drain outputs may drive relays). Its firmware
scales the ADC with 3.0 V although VDDA is the 3.3 V rail (corrected by `voltage_scale`).

Confocal scan: attocube ANSxy100lr xy scanner on two ANM200 modules of an **ANC300** (192.168.0.5, "Instruments"
network, telnet console port 7230). NI ao0 -> ANC300 axis 1 DC-IN (x), ao1 -> axis 2 (y), gain 15; 0-4.0 V at the NI
= 0-60 V = room-temperature maximum. The ANC300 limits do not apply to DC-IN: the NI voltage ranges in `lab_setup.cfg`
are the only protection. `hardware/bocquellab/attocube_anc300.py` switches the axes (GND on activation and
deactivation), `hardware/bocquellab/attocube_ni_scanning_probe_interfuse.py` (config name `ni_scanner`) sets ao0/ao1 to
0 V before DC-IN goes on, then ramps to the last cursor position (written to
`%APPDATA%\qudi\ni_scanner_position.json` at every move), and ramps to 0 V before GND. Without its `anc300`
connector it is a blind scan. z: ANSz100 on ANC300 axis 3 in offset mode (no NI output; 0-60 V = 0-24 um, hard
limit `offset_max_voltage` of `anc300`), driven by `hardware/bocquellab/attocube_xyz_scanner.py` (config name
`xyz_scanner`, used by `scanning_probe_logic`): delegates x/y to `ni_scanner`, ramps the z offset (2.5 V per 10 ms),
z-only scans stepped with one short NI frame per point for the APD counts (about 75 ms overhead per point); xz / yz
scans with z as the slow axis (one NI line per z step, forward and back lines recorded; z-x / z-y refused), z saved
in `%APPDATA%\qudi\xyz_scanner_position.json`, ramped to 0 V and grounded on deactivation.
Grounding needs a normal quit (File -> Quit): killing the qudi process leaves all axes on.
After a scan all axes stay at the last scanned point (`return_after_scan: False`, option of both `ni_scanner` and
`xyz_scanner`); the interfuse sets the NI AO setpoints to the frame's end voltages so that re-enabling the AO
channels does not jump back to the pre-scan voltage. `gui/bocquellab/scanning/scannergui.py` keeps the upstream GUI
from moving the scanner by itself (no move to the start of the last scan on opening or when a scan ends), adds a
Forward / Backward image selector per scan dock (back data mirrored to the forward orientation; saved back scans
need `save_back_scan_data: True` of `scanning_data_logic`, file names with "back", not mirrored), and
`default_position_unit_prefix: 'u'` makes unitless numbers in the target / range fields um. Verified on the setup
2026-12-09. qudi-env
must stay on PySide6 6.10.3: 6.12 sends the interfuse's queued signals to the wrong method (scans never end), 6.11.x
and 6.12.0 collapse the GUI value fields.

## Config files: dummy vs lab

- **`C:\Software\qudi-config\dummy.cfg`** — development on **any PC**. Dummy hardware only (`hardware/dummy/*`).
  Use it to test logic, GUIs and the module-loading machinery.
- **`C:\Software\qudi-config\lab_setup.cfg`** — **real hardware, lab PC only**. Activating its modules opens
  VISA / NI-DAQ resources; never load it on a development PC. New real drivers get their config block here.
- `dummy.cfg` is upstream `src/qudi/default.cfg` (keep that one as the untouched upstream reference) plus, at
  the end, the simulated RFSoC blocks (`rfsoc_board` with `simulate: True`). New RFSoC blocks go into `dummy.cfg`
  (simulated) first and into `lab_setup.cfg` only once the simulated version works.
  `lab_setup.cfg` has diverged: Cobolt laser, SG384 + NI stepped ODMR counter, M8190A + NI gated counter, etc.
- Config blocks live in the config repo, not in this repo. Commit config changes in `C:\Software\qudi-config`.
- This dev PC has pyvisa but **no VISA backend** (no NI-VISA / Keysight IO Libraries): `pyvisa.ResourceManager()`
  raises here. Expected — real drivers can only be activated on the lab PC.

Start qudi (shell with `qudi-env` activated, or use the full python path):

```
qudi -c C:\Software\qudi-config\dummy.cfg                      # GUI; add -d for debug logging
python -m qudi.core -c C:\Software\qudi-config\dummy.cfg -g    # same, headless (-g = no GUI)
qudi-config-editor                                             # GUI editor for .cfg files
```

Without `-c`, qudi reloads the path stored in `%APPDATA%\qudi\load.cfg` (last session), then falls back to
`~\qudi\config\default.cfg`. In the manager window, modules are activated per column; the IPython console dock
(View → Show console) exposes every **active** module under its config name, e.g. `laser_dummy.get_power()`.

## RFSoC4x2 / QICK

An RFSoC4x2 board running QICK is an additional, config-selected option for microwave, CW ODMR and pulsed
measurements. It replaces nothing: the SG384 and M8190A setups keep working, and the NI card keeps the
confocal scan, optimizer and live counts. No RFSoC scanning.

Plan (decided 2026-11-13). Near term: microwaves from the RFSoC, **all counting on the NI card, no APD
rewiring** (APD 1 on PFI0 for ODMR, pulsed, confocal; APD 2 for the time series).
1. CW ODMR: `rfsoc_microwave` stepped by the existing `NISteppedOdmrCounter` (done, see below).
2. Pulsed: RFSoC `PulserInterface` only (digital channels laser gate, microwave gate, and a marker on a spare
   PMOD pin to the NI gate input PFI1), with the unchanged `fast_counter_ni`; channel names and settings as
   the M8190A setup in `lab_setup.cfg`, so that switching is a config change (done in simulation and on the
   open board, see below; blocks `pulsed_gui_rfsoc` ... `rfsoc_pulser` in `lab_setup.cfg` since 2026-12-11, approved by the user; laser trigger PMOD0_0 -> Cobolt modulation input, Cobolt in modulation mode set in Cobolt Monitor).
3. Next stage, not built yet (keep the board module ready for it): RFSoC edge counters for both APDs (APD 1 =
   NV- on readout 0 / ADC_D, APD 2 = NV0 on readout 1 / ADC_C) for ODMR with on-board sweep, gated counting,
   two-channel time series and per-shot counts; extra laser gate lines on PMOD pins; DAC_A left free.

| Repository (lab PC) | Branch | What it is | Installed in `qudi-env` as |
|---|---|---|---|
| `C:\Software\qick` (fork of openquantumhardware/qick) | local `qick-0.2.302` (commit 1eba156) | QICK library: program classes, assembler, `QickConfig` | `qick` 0.2.302, editable, `--no-deps` |
| `C:\Software\qick-dawg` (fork of sandialabs/qick-dawg) | `main` | NV programs (`LockinODMR`, `RabiSweep`, `Ramsey`, ...) and the photon counting firmware | `qickdawg`, editable, `--no-deps` |
| `C:\Software\RFSoC-NV` (lab repository) | `qudi-board-client` | board notes and start-up scripts (French), plus package `rfsoc_nv` in `src_controlleur\rfsoc_nv\`: board client, tProc v1 emulator, simulated board | `rfsoc-nv`, editable, `--no-deps` |

Rules:

- The PC must run the **same qick version as the board (0.2.302)**; `rfsoc_nv` refuses a mismatch. Never
  `pip install qickdawg` with dependencies (it pins `qick==0.2.302` from PyPI and would replace the editable
  qick). Other packages added to `qudi-env` for this: `Pyro4`, `serpent`, `tqdm`, `itemattribute`.
- Never change anything on the board: its qick, firmware (`qick-dawg/firmware/photon_counting/qick_4x2.bit`)
  or start-up scripts (`RFSoC-NV/startup/`). One exception, made at the user's request on 2026-12-09:
  `/home/xilinx/startup.sh` now gives the Pyro4 name server the Ethernet address 192.168.0.x (waits up to 90 s)
  instead of the 2nd address of `hostname --all-ip-addresses`, which was often 192.168.3.1 (USB) when the PC's
  DHCP answer came after the script (~32 s after boot) -> "No QICK board found at 192.168.0.2:8888". Original
  on the board as `startup.sh.orig-2026-12-09`, note `STARTUP_MODIFIED.txt`; details and revert in
  `RFSoC-NV/startup/README.md`.
- Do not copy qick / qick-dawg / RFSoC-NV code into this repo. Board client and simulator code goes into
  `RFSoC-NV` (new files only, existing files stay untouched); this repo only holds thin qudi adapters in
  `src/qudi/hardware/bocquellab/rfsoc_*.py` that import `rfsoc_nv`, `qick`, `qickdawg` inside `on_activate`.
- Board: `192.168.0.2` (also `pynq.local`) on the "Instruments" network, Pyro4 name server on port 8888,
  QickSoc registered as `myqick`, pickle serializer. The board has Python 3.8 / numpy 1.x and cannot
  unpickle numpy 2 objects: send plain Python numbers and lists only (`rfsoc_nv` converts).
- Firmware facts (`print(soccfg)`): tProc v1 at 307.2 MHz (3.2552 ns per cycle), 1024-word program memory,
  generator 0 = DAC_B (microwave), generator 1 = DAC_A, readout 0 = ADC_D (APD), readout 1 = ADC_C, both with
  edge counter, 8 digital outputs PMOD0_0..7 (laser gate = PMOD0_0), all on tProc output port 7.
- Safety pattern (as in `awg_keysight_m8190a.py`): `max_gain` is a mandatory hard limit; a program that sets
  a higher generator gain, or changes a gain while it runs, is refused when it is loaded (never clipped);
  outputs are switched off on activation and deactivation; activation fails if the board is unreachable.
  Generator 0 is meant for the ZHL-10M4G21W0+ amplifier (input absolute maximum +5 dBm): the DAC power per
  gain must be measured before the amplifier is connected.
- Do not drive real signals until the user says the cables (microwave output, laser gate, APD input; Swap A,
  B, C in the wiring diagram) are connected. Running programs on the unconnected board is fine.
- Every module that counts with the RFSoC warns in the log when it gets zero counts (`board.warn_if_zero`).
- Not verified on the setup yet (the proven "_live" scripts are on another PC): Nyquist zone 2 for the
  microwave generator and edge counter thresholds 2000 / 500. Both are config options (`nyquist_zone` of
  `rfsoc_microwave`, `edge_counter_thresholds` of `rfsoc_board`).
- The DAC also emits the image of the wanted tone (4915.2 MHz - f, i.e. 2045.2 MHz for 2870 MHz), see the
  docstring of `QickSoc.set_nyquist`; the amplifier (10 MHz - 4.2 GHz) passes both.

Modules and tools:

- `hardware/bocquellab/rfsoc_qick_board.py` (`RFSoCQickBoard`, config name `rfsoc_board`): owns the connection,
  one user at a time (`claim('name')` / `release('name')`), `soc` / `soccfg` for qick programs; qick-dawg
  programs find the board through `qickdawg.soc` once the module is active. `simulate: True` uses
  `rfsoc_nv.SimulatedSoc`: the real compiled program runs in a tProc v1 emulator and a small NV model returns
  synthetic counts (ODMR dip, Rabi, Ramsey, echo); `simulation: {world: {apd_connected: False}}` etc. unplug
  cables in the simulation. `board.soc.sim_report()` lists program size, late outputs and queue fill.
- `hardware/bocquellab/rfsoc_microwave.py` (`RFSoCMicrowave`, config name `rfsoc_microwave`, connector `board`):
  `MicrowaveInterface` on one generator, CW and jump-list scans. Continuous output (periodic pulse); the
  frequency list sits in the tProc data memory and `trigger_scan_point()` restarts a 20-word program that
  plays the next entry (`rfsoc_nv.SteppedCW`, one network call per point); `reset_scan()` checks that the
  board did every step. Power in dBm through `calibration_gain` / `calibration_power` (placeholder until
  measured, `calibration_measured: False` logs a warning), or `power_unit: 'gain'`: every "power" is the DAC
  gain itself (BocquelLab ODMR GUI: integer "gain" fields; the ODMR logic resets its saved powers to the
  minimum when the unit changes; the pulsed microwave follows the same unit); own mandatory `max_gain`; holds the board
  (`claim`) while the output is on; `off()` = all outputs off. `laser_gate_pins: [0]` holds PMOD0_0 high
  while the output is on (needed when the laser modulation input is on the RFSoC).
- `hardware/bocquellab/rfsoc_sim_odmr_counter.py` (`RFSoCSimOdmrCounter`): the NI stepped ODMR counter with
  fake NI tasks that count the simulated APD (`board.soc.sim_apd_counts(dwell)`); `dummy.cfg` only
  (`odmr_logic_rfsoc`, `odmr_gui_rfsoc`). With the real board the unchanged `NISteppedOdmrCounter` counts.
- `hardware/bocquellab/rfsoc_pulser.py` (`RFSoCPulser`, config name `rfsoc_pulser`, connector `board`):
  `PulserInterface`, digital channels only, set in the config: `d_ch1: 'PMOD0_0'` (laser gate), `d_ch2:
  'microwave'` (generator plays a rectangular pulse while high), `d_ch3: 'PMOD0_1'` (marker to NI PFI1); same
  laser / gate channel names as the M8190A setup. Sample rate 307.2 MHz (3.2552 ns grid). `write_waveform`
  keeps only the edges; `load_waveform` compiles (`rfsoc_nv.PulseSequencer`: one `seti` per PMOD change, 2-3
  instructions per microwave pulse, endless loop, about 200 Rabi points in 1024 words) and refuses what
  does not fit or is too dense; `pulser_on` recompiles with the microwave settings, claims the board and
  starts; `pulser_off` = all outputs off. No analog channels, no sequence mode, no phase control.
- `hardware/bocquellab/rfsoc_pulsed_microwave.py` (`RFSoCPulsedMicrowave`, connectors `pulser`,
  `calibration`): the pulsed logic's optional `microwave` connector. "use ext. microwave" + frequency + power
  in the pulsed GUI set the pulser's microwave frequency and gain (dBm through the calibration of
  `rfsoc_microwave`); it plays nothing itself. Without it a sequence with microwave pulses is refused.
- `hardware/bocquellab/rfsoc_sim_fast_counter.py` (`RFSoCSimFastCounter`): gated fast counter on the simulated
  experiment with the behaviour of `fast_counter_ni` (10 ns bins, record per marker edge, row = edge number
  modulo number of gates); `dummy.cfg` only (`pulsed_gui_rfsoc`, `pulsed_master_logic_rfsoc`, ...).
- Parameter sweep: `logic/bocquellab/parameter_sweep_logic.py` + `gui/bocquellab/parameter_sweep/`
  (`parameter_sweep_logic` / `parameter_sweep_gui`, both configs). Drives `odmr_logic_rfsoc` (ODMR vs power) or
  `pulsed_master_logic_rfsoc` (loaded sequence vs ext. microwave power or frequency) through their own signals and
  slots, never the hardware; optional refocus via `scanning_optimize_logic`, laser to constant power for it and back
  (`laser_logic`). Laser power is also a swept parameter (modulation ON power in digital modulation, else the
  setpoint; 1.5 s settling; pulsed sweeps refused while the laser is not in digital modulation). Saved files
  (`_matrix.dat`: row 0 = x axis, column 0 = swept values, [0,0] = NaN; `_fits.dat`; `.png`) carry the settings
  of the used measurement, the sweep and the laser in the header. Display Contrast / Normalized / Signal (display
  only); contrast = (S / S_bright - 1) x 100 %, S_bright = mean of the highest 10 % of the points, shared with the
  "Contrast" second plot of the pulsed GUI (`logic/pulsed/alt_plot_methods/bocquellab_contrast_alt_plot.py`); the
  Rabi fit contrast is (bright - dark) / bright to match. Pulsed step end: counting time / sweeps from `sigTimerUpdated` (the pulsed logic keeps the old
  sweep count until its first analysis). Tested offline (fake logics) and in an isolated headless qudi on the
  simulated board (other ports, `USERPROFILE` / `APPDATA` redirected); not yet on the setup.
- `gui/bocquellab/pulsed/pulsed_maingui.py` (`pulsed_gui_rfsoc`): "Stop after" minutes / sweeps (first reached, 0 =
  off) and "auto-save", only for measurements started with that GUI's Start button (the parameter sweep is not
  affected); sweeps ignored while elapsed time is 0 (stale count of the previous run). Also the class of `pulsed_gui`
  (M8190A) in `lab_setup.cfg` since 2026-12-13. A GUI module can be loaded anew without restarting qudi: Reload of
  that module in the manager (its logic keeps running).
- "auto-save" check boxes (state kept as status variable): BocquelLab ODMR GUI (toolbar, after the save tag; saves at
  the end of a scan started with it, runtime or Stop), pulsed GUI (any end of a measurement started with its Start),
  scanner GUI (one per scan dock, follows the box state at scan start; saves once the data logic has the scan in its
  history, marshalled to the main thread with `QTimer.singleShot(0, self._mw, ...)` because that slot can run in the
  data logic thread), pulsed ODMR and saturation GUIs. Parameter sweep and time series already save by themselves.
- Pulsed ODMR: `logic/bocquellab/pulsed_odmr_logic.py` (`pulsed_odmr_logic`, connectors `pulsed_master_logic`,
  optional `optimize_logic`, `laser_logic`; option `power_unit`) + `gui/bocquellab/pulsed_odmr/` (`pulsed_odmr_gui`).
  Pi pulse (not pi/2) typed in or taken from the Rabi fit of the pulsed logic (bounded 2 ns..100 us); predefined
  method `pulsed_odmr_point` in `logic/pulsed/predefined_generate_methods/bocquellab_predefined_methods.py` (laser
  reference, pi, laser signal; 2 lasers, invoke settings); one point = ext. microwave frequency + start / stop of
  the pulsed measurement for the dwell time; contrast (sig / ref - 1) x 100 %, sweeps averaged, Lorentzian (1-3 dips)
  fit, refocus every n sweeps; the previous sequence, invoke flag, ext. microwave and counter settings are restored
  at the end. Files `.dat`, `_sweeps.dat`, `.png`. Frequency step must be below the pi-limited linewidth (~0.8 / pi).
- `bocquellab_predefined_methods.py` also has `ramsey_pulses` and `hahnecho_pulses`: pi/2, pi, 3pi/2 typed in (0 = from
  the Rabi period), tau = free time edge to edge, linear or log spacing. Needed on the RFSoC because the microwave
  edges add a fixed time to every pulse (measured +44 ns at gain ~4000, 2026-12-13): offset d = T/2 - t_pi from a
  Rabi (T = period, t_pi = first minimum), pi/2 = T/4 - d, 3pi/2 = 3T/4 - d. qudi's spin-lock methods (HHamp, HHtau,
  HHpol) need amplitude / phase control and cannot run on the RFSoC.
- Saturation curve: `logic/bocquellab/saturation_logic.py` (`saturation_logic`, connectors `laser_logic`,
  `time_series_logic`, optional `power_monitor_logic`, `optimize_logic`) + `gui/bocquellab/saturation/`
  (`saturation_gui`): the GUI version of `qudi-config/scripts/saturation_curve.py` (calibration with the power
  meter, NV sweep, background sweep, fit, same file format in `<daily>/saturation_curve/`); laser restored after
  every sweep; ND filter mismatch with the calibration is flagged.
- New logic modules with public start / stop methods emit an internal queued signal to their own thread (a QTimer
  cannot be started from the caller's thread, e.g. the console).
- Save name tag: `gui/bocquellab/shared_save_tag.py` (`link_save_tag(line_edit)`) links the save fields of the
  BocquelLab ODMR, pulsed, scanner (every scan dock), parameter sweep, pulsed ODMR and saturation GUIs: typing in one fills all, a GUI opened
  later starts with the last tag; held in memory for the qudi session only. New lab GUIs with a save field link it too.
- RFSoC microwave power calibration: `logic/bocquellab/rfsoc_power_calibration_logic.py` (connectors
  `microwave` = `rfsoc_microwave`, `detector` = `usbadc`) and `gui/bocquellab/rfsoc_power_calibration/`
  (`rfsoc_power_calibration_gui`). Setups "dac" (DAC_B straight to the detector), "port2" (amplifier ->
  circulator 1 -> 2 -> attenuator -> detector: power sent to the antenna), "port3_open" (port 2 open, e.g. the
  antenna cable unplugged; port 3 -> attenuator -> detector; sent = measured point + 0.75 dB) and "port3_antenna"
  (antenna on port 2, port 3 sees its reflection: reflected power, return loss, absorbed power; the power sent
  comes from the last port2 / port3_open run). With 30 dB in front of the detector a well matched antenna
  reflects below the detector range (shown as "return loss > x dB"): use 10-20 dB there. One frequency or a
  frequency sweep, one gain or a gain sweep (start, stop, step), Nyquist zone automatic. Plays through
  `rfsoc_microwave.play_test_tone()` (raw gain, laser pins low, same gain limit, `off()` ends it, output off
  confirmed before every cabling request). Status variables: last dac result (DAC -> port 2 gain of later
  port2 / port3_open runs) and last port2 / port3_open result (power sent, for port3_antenna), each with its
  date. Files in the daily data folder (`_SIMULATION` with the simulated board;
  `rfsoc_sim_power_detector.py` stands in for the USBADC in `dummy.cfg`). Script equivalent without qudi:
  `RFSoC-NV\tools\mw_power_chain.py`. Circulator Pasternack PE83CR005: 2-4 GHz, 0.75 dB per pass.
- Measured 2026-12-09/10 at 2870 MHz with the USBADC detector (datasheet calibration, 1-2 dB): DAC_B alone
  -8.6 dBm at full scale (zone 2; -9.1 dBm zone 1); after amplifier + circulator (port 2 open) +18.8 dBm at
  full scale, +10.3 dBm at gain 8000; amplifier path gain about 31 dB, compressing above gain ~16000 although
  the datasheet P1dB is +32 dBm (28 V supply from the USBADC board, 1 A max, not checked yet). `max_gain` of
  `rfsoc_board` and `rfsoc_microwave` in `lab_setup.cfg` is 32766 since then (user decision 2026-12-10).
- tProc v1 facts every long program must respect (firmware source `qick/firmware/ip/axis_tproc64x32_x8_v1`,
  confirmed by measurement): 48-bit clock; 16-entry queue per output port, the processor stalls while one is
  full; queues are NOT flushed by a stop or start, so outputs left in them block that port until the clock
  of the next program reaches their time. `PulseSequencer` keeps the processor at most 1 ms ahead and
  `QickBoard.outputs_off()` waits 50 ms after stopping. A port outputs at most every 3 clock cycles.
- Tests (no qudi needed): `python C:\Software\RFSoC-NV\tests\test_simulator.py` (simulation only),
  `python C:\Software\RFSoC-NV\tests\board_check.py [--simulate]` (real board with nothing connected: low-gain
  pulses on generator 0, PMOD pins toggling, tProc timing measurement, stepped CW, pulse pattern) and
  `tests\instruction_timing.py` (cycles per instruction). `tools\cw_tone.py`: tone at a list of gains for the
  DAC power measurement (gains above 2000 need `--amplifier-disconnected`).
- Measured on the board (2026-11-12): 5.0 clock cycles (16 ns) per `mathi`, 5.2-5.5 per `loopnz`; a 59-word
  qick-dawg `RabiSweep` with 51 000 shots runs in 0.46 s; `outputs_off` takes about 70 ms.
- Measured 2026-11-13: a frequency step (`trigger_scan_point`) takes 0.8 ms (1.0 ms worst of 505), switching
  the microwave on 155 ms; ODMR with the NI counter at 5 ms dwell and 1 ms settle time: 7.6 ms per point.
  Instruction times in clock cycles: regwi 2.2, memwi 2.4, synci 3.0, set 3.6, seti 3.7, memri 3.6, condj
  3.6 (5 taken), mathi 4.9, bitwi 4.8, waiti 7.2. Pulse pattern of 50 Rabi points: repetition period 242.42 us
  for 242.43 us programmed; through the qudi pulsed logic: start 0.2 s, stop 0.1 s, no gap between repetitions.
- Not measured yet (needs cables / a scope): delay between the generator output and the PMOD pins, minimum
  marker width the NI gate input (PFI1) accepts, the gate marker path as a whole.

## Big picture: three module layers

```
GUI  ──(Qt signals / connectors)──>  LOGIC  ──(connectors, via interfaces)──>  HARDWARE
```

- **Hardware modules** (`src/qudi/hardware/...`): talk to real devices (or dummies). Each implements one or
  more **interfaces**. No experiment logic here.
- **Interfaces** (`src/qudi/interface/...`): abstract classes — `class XInterface(Base)` with `@abstractmethod`
  members — defining what a hardware module must provide. Logic depends on interfaces, never on a concrete
  hardware class.
- **Logic modules** (`src/qudi/logic/...`): experiment control, data processing, measurement sequences.
- **GUI modules** (`src/qudi/gui/...`): Qt windows. Only display / forward user input to logic.

Threads (from `qudi.core.module`): `LogicBase._threaded = True` → every logic module gets its own QThread.
`Base._threaded = False` → a hardware module has **no thread of its own; its methods run in the thread of the
caller** (a logic thread, or the console). GUI modules run in the main thread. Consequences: hardware modules
guard device I/O with a `Mutex`; GUI↔logic communication uses Qt signals/slots, never long blocking calls from
the GUI. (`_threaded = True` on a hardware class gives it a QThread for its own QTimers/slots; direct method
calls still execute in the caller's thread.)

Rule: data and control flow GUI → logic → hardware. Never skip a layer.

## Core API (verified against the qudi-core 1.8.0 source in site-packages)

```python
from qudi.core.module import Base, LogicBase, GuiBase      # hardware / logic / gui base classes
from qudi.core.connector import Connector, ConnectorList
from qudi.core.configoption import ConfigOption
from qudi.core.statusvariable import StatusVar
from qudi.util.mutex import Mutex, RecursiveMutex          # prefer Mutex
from qudi.util.constraints import ScalarConstraint         # qudi.core.interface.ScalarConstraint is deprecated
from PySide6 import QtCore                                 # PySide6 — not PySide2, not qtpy
```

- **`ConfigOption(name=None, default=None, *, missing='nothing', constructor=None, checker=None, converter=None)`**
  with `missing` ∈ `'nothing' | 'info' | 'warn' | 'error'`. Resolved in `Base.__init__`: afterwards the instance
  attribute holds the plain value (deep-copied from YAML, so lists, not tuples). `missing='error'` and no entry
  under `options:` → `ValueError`, the module fails to load. `@_opt.constructor` marks a method that post-processes
  the value (see `dummy/process_control_dummy.py`).
- **`StatusVar(name=None, default=None, *, constructor=None, representer=None)`** — loaded from disk right before
  `on_activate`, written right after `on_deactivate` (even if that raised). Values must be YAML-serialisable; use
  `representer`/`constructor` for numpy arrays, enums, etc.
- **`Connector(interface, name=None, optional=False)`** — `interface` is the class or its name as a string; at
  connect time the target module's MRO must contain a class of that *name*. Call it to get the module:
  `self._laser()`. Optional and unconnected → `None`. `ConnectorList` takes a list of module names in the config.
- If `name` is omitted for ConfigOption / StatusVar / Connector, the attribute name (leading underscore included)
  becomes the config key. Always pass `name=` explicitly.
- `self.log` (logger), `self.module_name` (config key), `self.module_default_data_dir`,
  `self.module_state()` → `'deactivated' | 'idle' | 'locked'`. Convention: `self.module_state.lock()` while the
  device is busy / output is running, `unlock()` when done (see any `microwave/mw_source_*.py`).
- `on_activate()` / `on_deactivate()` are abstract in `Base`. An exception in `on_activate` is logged and the
  module stays deactivated; qudi keeps running. `__init__` must not touch hardware (only
  `super().__init__(*args, **kwargs)` plus attribute defaults); open/close the device in `on_activate` /
  `on_deactivate`.
- A class with any unimplemented `@abstractmethod` cannot be instantiated (`TypeError` at load);
  `Cls.__abstractmethods__` must be empty.
- Two interfaces defining the same attribute name: use `qudi.util.overload.OverloadedAttribute`
  (see `hardware/interface_test_hardware.py`).
- Signals are class attributes `sigSomething = QtCore.Signal(object)`; slots are `@QtCore.Slot()` methods.
  `GuiBase` subclasses must also implement `show()`.

## Configuration file schema

A `.cfg` file is YAML, validated against a JSON schema at load time (unknown keys are rejected):

```yaml
global:                               # every key optional
    startup_modules: []               # module names to activate at start
    stylesheet: 'qdark.qss'
    daily_data_dirs: True
    default_data_dir: null            # fallback: ~\qudi\Data
    extension_paths: []
    remote_modules_server: {address: 'localhost', port: 12345}
    namespace_server_port: 18861
    force_remote_calls_by_value: True
    hide_manager_window: False

hardware:                             # logic: and gui: have the same structure
    my_device:                        # module name, pattern [a-zA-Z_][a-zA-Z0-9_]*
        module.Class: 'temperature.acme_tc200.AcmeTc200'   # dotted path relative to qudi.hardware
        options:                      # ConfigOption name -> value
            visa_address: 'ASRL3::INSTR'
        connect:                      # Connector name -> module name (a list for ConnectorList)
            other: some_module
        allow_remote: False           # optional
```

- qudi imports `module.Class` as `importlib.import_module(f'qudi.{section}.{dotted_module}')` and takes the last
  element as the class name. So a hardware driver must sit under `src/qudi/hardware/` and the dotted path mirrors
  the folders: `src/qudi/hardware/temperature/acme_tc200.py` → `temperature.acme_tc200.AcmeTc200`.
- `connect:` keys must match `Connector` names, `options:` keys must match `ConfigOption` names. A missing
  mandatory connector is an error at activation.
- A hardware module may itself have `connect:` entries (an *interfuse*): `interfuse/switch_combiner_interfuse.py`
  merges two switches, `interfuse/magnet_motor_interfuse.py` turns motors into a `MagnetInterface`.
- Remote modules use `{native_module_name, address, port}` instead of `module.Class`.

## How to add a new instrument

### 1. Choose the interface

| Device | Interface (`src/qudi/interface/`) | Logic / GUI already driving it (`module.Class` values from `dummy.cfg`) |
|---|---|---|
| Read-only sensor: power meter, thermometer, gauge | `ProcessValueInterface` (`process_control_interface.py`) | `software_pid_controller.SoftPIDController` (connectors `process_value`, `setpoint`) → `pid_logic.PIDLogic` → `pidgui.pidgui.PIDGui`; with `ProcessControlSwitchMixin` also `switch_logic.SwitchLogic` → `switch.switch_gui.SwitchGui` |
| Source with setpoint only: voltage/current source, heater | `ProcessSetpointInterface` | same |
| Setpoint + readback: temperature controller, PSU | `ProcessControlInterface` | same |
| Discrete states: shutter, flip mirror, relay, fiber switch | `SwitchInterface` | `switch_logic.SwitchLogic` → `switch.switch_gui.SwitchGui` |
| Fixed-wavelength laser (power / current / shutter) | `SimpleLaserInterface` | `laser_logic.LaserLogic` → `laser.laser_gui.LaserGui` |
| CW / swept microwave source | `MicrowaveInterface` | `odmr_logic.OdmrLogic` → `odmr.odmrgui.OdmrGui` |
| Translation / rotation stage | `MotorInterface` | no generic GUI; `interfuse/magnet_motor_interfuse.py` → `magnet_logic` |
| Spectrometer | `SpectrometerInterface` | `spectrometer_logic.SpectrometerLogic` → `spectrometer.spectrometer_gui.SpectrometerGui` |
| Camera | `CameraInterface` | `camera_logic.CameraLogic` → `camera.cameragui.CameraGui` |
| Continuous data stream (counter, wavemeter) | `DataInStreamInterface` | `time_series_reader_logic.TimeSeriesReaderLogic` → `time_series.time_series_gui.TimeSeriesGui` |
| Triggered finite acquisition / output | `FiniteSamplingInput/Output/IOInterface` | `odmr_logic`, scanning toolchain |
| Pulse generator / AWG, time tagger | `PulserInterface`, `FastCounterInterface` | `pulsed.*` |
| Confocal scanner | `ScanningProbeInterface` | `scanning_probe_logic.ScanningProbeLogic` → `scanning.scannergui.ScannerGui` |
| PID hardware | `PIDControllerInterface` | `pid_logic.PIDLogic` → `pidgui.pidgui.PIDGui` |

Prefer the generic `ProcessValue/Setpoint/ControlInterface` for anything that is "set a number / read a number"
(multi-channel, with units and limits in `ProcessControlConstraints`). Write a new interface only when nothing
fits (step 7).

Read, in this order: the interface file (every `@abstractmethod` and the constraints class), its dummy in
`hardware/dummy/`, and one real driver with the same bus (table at the end of this section).

### 2. Create the file

- Location: `src/qudi/hardware/<folder>/<vendor>_<model>.py`. Use an existing category folder (`laser`,
  `microwave`, `motor`, `switches`, `temperature`, `power_supply`, `powermeter`, `spectrometer`, `camera/<vendor>`,
  `wavemeter`, `awg`, `fast_adc`) or create a new snake_case folder named after the category or the vendor
  (`swabian_instruments`, `picoquant`, `ni_x_series` are vendor folders). **No `__init__.py`.**
- Names: file snake_case; class CamelCase `VendorModel` (existing: `MicrowaveSmiq`, `OSW12`,
  `ThorlabsPowermeter`); one qudi module class per file (helper classes / enums allowed); config module name
  snake_case.
- Dummy counterpart (needed for a new interface, useful for GUI work): `src/qudi/hardware/dummy/<interface>_dummy.py`,
  class `<Interface>Dummy`.
- Keep the LGPL header from any existing file, start the module docstring with one line on what the device is,
  and put an **"Example config for copy-paste:"** block in the class docstring whose `module.Class` path matches
  the real file location (several upstream dummies carry stale paths — don't copy them blindly).

### 3. Write the class (template)

Copy, rename, replace the SCPI strings. This template was import-checked and run through a mocked
activate/deactivate cycle against qudi-core 1.8.0 (every abstract method implemented, missing `visa_address`
rejected, options resolved, status variable collected).

```python
# -*- coding: utf-8 -*-
"""
Qudi hardware module for the (fictional) Acme TC-200 temperature controller, SCPI over VISA.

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

import pyvisa

from qudi.core.configoption import ConfigOption
from qudi.core.statusvariable import StatusVar
from qudi.util.mutex import Mutex
from qudi.interface.process_control_interface import ProcessControlInterface
from qudi.interface.process_control_interface import ProcessControlConstraints


class AcmeTc200(ProcessControlInterface):
    """ Acme TC-200 temperature controller (SCPI over serial/USB/LAN through VISA).

    One setpoint channel ('Setpoint', K) and one read-only process channel ('Temperature', K).

    Example config for copy-paste:

    acme_tc200:
        module.Class: 'temperature.acme_tc200.AcmeTc200'
        options:
            visa_address: 'ASRL3::INSTR'  # or 'USB0::0x1234::0x5678::SN1234::INSTR', 'TCPIP0::192.168.1.10::inst0::INSTR'
            comm_timeout: 2000  # optional, in ms
            baud_rate: 9600  # optional, serial (ASRL) resources only
            setpoint_limits: [4.0, 350.0]  # optional, soft limits in K
            restore_setpoint_on_activate: False  # optional
    """

    # ConfigOption: attribute is private, "name" is the key under "options:" in the .cfg file.
    _visa_address = ConfigOption(name='visa_address', missing='error')
    _comm_timeout = ConfigOption(name='comm_timeout', default=2000, missing='info')
    _baud_rate = ConfigOption(name='baud_rate', default=None)
    _setpoint_limits = ConfigOption(name='setpoint_limits', default=(0.0, 400.0))
    _restore_setpoint = ConfigOption(name='restore_setpoint_on_activate', default=False)

    # StatusVar: saved to %APPDATA%\qudi\status-AcmeTc200_hardware_<module_name>.cfg on deactivation,
    # loaded again right before on_activate(). Must be YAML-serialisable.
    _last_setpoint = StatusVar(name='last_setpoint', default=None)

    _SETPOINT_CH = 'Setpoint'
    _PROCESS_CH = 'Temperature'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = Mutex()  # hardware methods run in the thread of the calling logic module
        self._rm = None
        self._inst = None
        self._constraints = None
        self._active = {self._SETPOINT_CH: False, self._PROCESS_CH: False}

    # ---------------------------------------------------------------- module lifecycle
    def on_activate(self):
        """ Open the connection, identify the device and build the constraints.
        Raise on any failure: qudi logs the exception and leaves the module deactivated.
        """
        self._rm = pyvisa.ResourceManager()
        kwargs = dict(timeout=self._comm_timeout, write_termination='\n', read_termination='\n')
        if self._baud_rate is not None:
            kwargs['baud_rate'] = self._baud_rate
        self._inst = self._rm.open_resource(self._visa_address, **kwargs)
        idn = self._query('*IDN?')
        self.log.info(f'Connected to "{idn}" at {self._visa_address}')

        low, high = sorted(float(x) for x in self._setpoint_limits)
        self._constraints = ProcessControlConstraints(
            setpoint_channels=(self._SETPOINT_CH,),
            process_channels=(self._PROCESS_CH,),
            units={self._SETPOINT_CH: 'K', self._PROCESS_CH: 'K'},
            limits={self._SETPOINT_CH: (low, high), self._PROCESS_CH: (0.0, 1000.0)},
            dtypes={self._SETPOINT_CH: float, self._PROCESS_CH: float}
        )
        if self._restore_setpoint and self._last_setpoint is not None:
            self.set_setpoint(self._SETPOINT_CH, self._last_setpoint)

    def on_deactivate(self):
        """ Release the hardware. Must not raise, even if the device is already gone. """
        try:
            if self._inst is not None:
                self._inst.close()
            if self._rm is not None:
                self._rm.close()
        except pyvisa.VisaIOError:
            self.log.warning('VISA connection was not closed cleanly.')
        finally:
            self._inst = None
            self._rm = None

    # ---------------------------------------------------------------- interface methods
    @property
    def constraints(self):
        """ Read-only ProcessControlConstraints (channels, units, limits, dtypes). """
        return self._constraints

    def set_activity_state(self, channel, active):
        """ Enable/disable a channel (here: the control loop output). """
        self._check_channel(channel)
        with self._lock:
            self._write('OUTP ON' if active else 'OUTP OFF')  # adapt to the real command set
            self._active[channel] = bool(active)

    def get_activity_state(self, channel):
        self._check_channel(channel)
        return self._active[channel]

    def set_setpoint(self, channel, value):
        self._check_channel(channel, setpoint=True)
        in_range, clipped = self._constraints.channel_value_in_range(channel, value)
        if not in_range:
            raise ValueError(f'Setpoint {value} for "{channel}" out of range '
                             f'{self._constraints.channel_limits[channel]}')
        with self._lock:
            self._write(f'SETP {value:.3f}')
            self._last_setpoint = float(value)

    def get_setpoint(self, channel):
        self._check_channel(channel, setpoint=True)
        with self._lock:
            return float(self._query('SETP?'))

    def get_process_value(self, channel):
        self._check_channel(channel)
        with self._lock:
            return float(self._query('TEMP?'))

    # ---------------------------------------------------------------- helpers
    def _check_channel(self, channel, setpoint=False):
        valid = self._constraints.setpoint_channels if setpoint else self._constraints.all_channels
        if channel not in valid:
            raise ValueError(f'Unknown channel "{channel}". Valid channels: {valid}')

    def _write(self, cmd):
        """ Single place for all writes: easy to add logging, retries or error polling. """
        self._inst.write(cmd)

    def _query(self, cmd):
        return self._inst.query(cmd).strip()
```

What the template encodes:

- Communication: all maintained drivers use **pyvisa** for GPIB, USB-TMC, LAN (`TCPIP0::<ip>::inst0::INSTR` or
  `TCPIP::<ip>::<port>::SOCKET`) *and* RS-232 (`ASRL<n>::INSTR` + `baud_rate=`). Don't use pyserial directly
  (`motor/motor_newport_conex_agp.py` is the only such driver and is unmaintained); it is only present as a
  dependency of pycobolt. Vendor DLLs go through `ctypes` (`powermeter/thorlabs_powermeter.py`); vendor Python
  packages are imported at module top (`zaber_motion`, `nidaqmx` are installed; `seabreeze`, `TimeTagger` are
  not). Packages that exist on the lab PC only are imported inside `on_activate` instead, so qudi still starts
  without them (`laser/cobolt_06_laser.py` -> `pycobolt`).
- Extra packages to install into `qudi-env` (`pip install <name>` with the env activated): **`pycobolt`** for the
  Cobolt 06-01 laser (`laser/cobolt_06_laser.py`; pulls in pyserial; version 0.2.2 on the lab PC). When extending
  that driver, read the installed source (`python -c "import pycobolt; print(pycobolt.__file__)"`), not the
  GitHub page; the command set is in `docs/D0951-D-Manual-Cobolt-06-01-Series-12-V.pdf`, section 4.6.
- Thorlabs Zelux camera (`camera/thorlabs/thorlabs_zelux.py`, config name `zelux_camera`, used by `camera_logic` /
  `camera_gui` in `lab_setup.cfg`): needs **`thorlabs_tsi_sdk`** (Thorlabs "Scientific Camera Support" download, Python
  toolkit, `pip install --no-deps thorlabs_tsi_camera_python_sdk_package.zip`, not on PyPI; 1.2.0 installed on the lab
  PC 2026-12-15 from the "linux" download, which also contains the Windows DLLs). Close ThorImageCAM first.
  `camera/thorlabs/thorlabs_DCx.py` is for the older DCx (uc480) cameras and does not open a Zelux. Not yet tested
  on the camera (2026-12-14).
- Set `timeout`, `write_termination`, `read_termination` explicitly in `open_resource`; route every write/query
  through `_write`/`_query` helpers under the `Mutex`.
- Constraints (channels, units, limits) are built in `on_activate`, ideally from `*IDN?` / device queries, with
  optional soft limits from `ConfigOption`s (pattern: `microwave/mw_source_smiq.py`).
- Validate inputs and `raise ValueError` / `RuntimeError`; never return error codes or `-1`. Logic catches and logs.
- SI units everywhere (Hz, W, m, K, V, A, s); human-readable channel names.
- `on_deactivate` leaves the device in a safe state and never raises.

### 4. Wire it in the config

Add the block from your docstring to `C:\Software\qudi-config\lab_setup.cfg` under `hardware:`, then connect a
logic (and GUI) module to it under `logic:` / `gui:` — copy the pair from `dummy.cfg` and swap the hardware name:

```yaml
hardware:
    acme_tc200:
        module.Class: 'temperature.acme_tc200.AcmeTc200'
        options:
            visa_address: 'ASRL3::INSTR'

logic:
    softpid:
        module.Class: 'software_pid_controller.SoftPIDController'
        options: {process_value_channel: 'Temperature', setpoint_channel: 'Setpoint', timestep: 100}
        connect: {process_value: acme_tc200, setpoint: acme_tc200}
```

Keep `dummy.cfg` wired to the dummy of the same interface so the toolchain stays testable on any PC.
Commit the config in the `qudi-config` repo.

### 5. Offline check (any PC, no hardware)

Run with the env's python (`C:\Users\bocj0388\AppData\Local\miniconda3\envs\qudi-env\python.exe`), e.g. pasted
into IPython or saved as a scratch script:

```python
from qudi.hardware.temperature.acme_tc200 import AcmeTc200          # import path == module.Class path
assert not AcmeTc200.__abstractmethods__, AcmeTc200.__abstractmethods__  # every interface method implemented
inst = AcmeTc200(qudi_main_weakref=lambda: None, name='acme_tc200',
                 config={'visa_address': 'ASRL3::INSTR'})            # same dict as the options: block
print(inst.module_base, list(inst._meta['config_options']))          # 'hardware', option attribute names
```

Instantiation does not touch the hardware (that happens in `on_activate`), so this catches typos in option
names, forgotten `missing='error'` options and unimplemented abstract methods. To go further, mock
`pyvisa.ResourceManager` and call `inst.module_state.activate()` / `.deactivate()` (patch
`qudi.core.module.yaml_dump` so no status file is written). Lint with ruff (`pip install -e ".[dev-lint-format]"`,
not installed yet; line length 120 per `pyproject.toml`).

### 6. Test on the lab PC

1. `qudi -c C:\Software\qudi-config\lab_setup.cfg -d`
2. Manager window → hardware column → activate the module. Watch the log dock (also `C:\Users\<user>\qudi\log\`).
3. Console: `acme_tc200.constraints.channel_limits`, `acme_tc200.get_process_value('Temperature')`.
4. Activate logic + GUI and exercise them. Deactivate: the device must be released by `on_deactivate`, and
   `%APPDATA%\qudi\status-AcmeTc200_hardware_acme_tc200.cfg` should now hold the StatusVars.
5. Add a line to `docs/changelog.md` (Pre-Release → New Features); commit on a branch of the fork.

### 7. If no interface fits

- `src/qudi/interface/<thing>_interface.py`: `__all__`, `class <Thing>Interface(Base)` with `@abstractmethod`
  methods / properties (`@property` above `@abstractmethod`), a `<Thing>Constraints` class (use
  `qudi.util.constraints.ScalarConstraint(default, bounds, increment=None, enforce_int=False)` for numbers),
  docstrings with units. Device-agnostic (no vendor commands), SI units, raise on error. Non-abstract convenience
  members are fine (see `SwitchInterface.states`).
- Then `hardware/dummy/<thing>_dummy.py`, a logic module in `src/qudi/logic/`, optionally a GUI; wire all of it
  into `dummy.cfg` so it can be developed without hardware.

### Existing drivers worth copying from

| Bus / style | File | Interface |
|---|---|---|
| VISA GPIB/LAN SCPI, reference quality (Mutex, constraints, `module_state` lock) | `microwave/mw_source_smiq.py` | `MicrowaveInterface` |
| VISA serial (`ASRL`), minimal | `switches/osw12.py` | `SwitchInterface` |
| VISA serial, laser | `laser/coherent_obis_laser.py`, `laser/laserquantum_laser.py` | `SimpleLaserInterface` |
| VISA TCP socket address pattern only (file itself is broken, see below) | `temperature/cryocon.py` | — |
| USB via vendor DLL + ctypes | `powermeter/thorlabs_powermeter.py` | `ProcessValueInterface` |
| USB via vendor Python package | `motor/zaber_motion.py`, `spectrometer/oceanoptics_spectrometer.py` | `MotorInterface`, `SpectrometerInterface` |
| USB virtual COM via vendor package imported lazily in `on_activate`, fault reporting, state checks before run-mode changes and starts | `laser/cobolt_06_laser.py` | `SimpleLaserInterface` |
| NI-DAQmx | `ni_x_series/ni_x_series_analog_output.py` | `ProcessSetpointInterface` + `ProcessControlSwitchMixin` |
| Shared connection module without interface (other hardware modules connect to it), `simulate` option, lab packages imported in `on_activate` | `bocquellab/rfsoc_qick_board.py` | — (`Base`) |
| Binary packet protocol over USB CDC with pyserial (the device does not answer through NI-VISA), calibration table | `bocquellab/usbadc.py` | `ProcessValueInterface` |
| Telnet console over a plain TCP socket (password prompt, telnet negotiation bytes), one session per command group | `bocquellab/attocube_anc300.py` | — (`Base`) |
| Dummy with ConfigOption constructor + constraints | `dummy/process_control_dummy.py` | `ProcessControlInterface` |
| Dummy with StatusVar | `dummy/switch_dummy.py` | `SwitchInterface` |
| Hardware → hardware (interfuse) | `interfuse/switch_combiner_interfuse.py` | `SwitchInterface` |
| Two interfaces with a name clash | `interface_test_hardware.py` | test interfaces |

Avoid as models: `power_supply/*`, `temperature/*`, `dig_generator/national_instruments_pulser.py` (still inherit
`(Base, SomeInterface)`, implement the pre-2021 method set, warn "not tested on the new qudi core";
`Cryocon` references an undefined `ProcessInterface`, `CTC100` implements no interface) and
`motor/motor_newport_conex_agp.py` (pyserial, untested).

## Testing

- `pytest` + `pytest-qt` (`pip install -e ".[dev-test]"`, not installed yet). Tests in `tests/` start qudi
  in-process with `tests/test.cfg` (`conftest.py`). No hardware tests exist; new drivers are validated as in
  steps 5–6.
- Ruff config lives in `pyproject.toml` (line length 120).

## Conventions for Claude

- Before writing a new module, find a similar existing one (tables above) and follow its style.
- Prefer testing with dummy hardware; never assume real devices are attached; never load `lab_setup.cfg` on a
  dev PC.
- Don't edit qudi-core (site-packages). Extend in this repo; don't add `__init__.py` files.
- Lab-specific changes to upstream GUIs go into copies under `src/qudi/gui/bocquellab/` (e.g.
  `bocquellab/laser/laser_gui.py`, used by `lab_setup.cfg`); leave the upstream files untouched.
- Hardware modules: no experiment logic, no Qt widgets, no `print` (use `self.log`), no hardware access in
  `__init__`.
- Every new hardware class: subclass the interface only (not `Base` again), `Mutex` around I/O, `constraints`
  from the device, docstring with a correct config example, config block in `C:\Software\qudi-config`, and the
  offline check from step 5.
- When adding a module, also show the config snippet needed to load it.
- Old qudi (pre-2022: `core/`, `_modclass`, `_modtype`, `InterfaceMetaclass`, `abstract_interface_method`) is
  a different API; `docs/module_conversion.md` lists the mapping. Don't mix its patterns in.
