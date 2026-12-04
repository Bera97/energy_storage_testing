# Energy storage testing
Supervised bench software for testing energy storage cells (lithium-ion capacitors, EDLCs, batteries) with a Keysight B2902B source-measure unit (SMU). One command, `python -m smu`, runs an experiment described in a YAML profile, records every measurement to disk and can analyze the run afterwards. One profile drives one SMU channel; two profiles run both channels of one instrument together.
This is experimental bench software, not a charger or a protection system, and nothing here is hardware-qualified. Check the cell datasheet, polarity, wiring and limits before you run anything with `--execute`, and stay at the bench while it runs.
What is in the repository:
- `smu.py`: the command line (`python -m smu`).
- `configs/`: one template profile per experiment type and channel: `<test>_ch1.yaml` for specimen 7&8 on channel 1 and `<test>_ch2.yaml` for specimen 5&6 on channel 2. Copy one and adapt it. To test a different capacitor, copy `<test>.template.yaml` instead, rename it, and fill in every `null` and `REPLACE_WITH_A_NAME` field (specimen data, ratings, voltages).
- `experiments/`: planning and control of each experiment type.
- `drivers/`: SMU communication (VISA/SCPI).
- `acquisition/`: sampling and live monitoring.
- `recording/`: writes the run folders (CSV, metadata, completion markers).
- `analysis/`: validates finished runs and writes summaries.
- `checks/`: small manual diagnostics. `tests/`: offline test suite.
## Setup
The software runs in a Python virtual environment called `.SMUvenv` in the repository folder. It is not stored in Git, so every PC builds its own from `requirements.txt`, which pins the exact package versions of the instrument PC (PyYAML, PyVISA, numpy, matplotlib, pytest, pyflakes and their dependencies).
You need:
- Python 3.11 (the instrument PC uses 3.11.9). Check with `py -3.11 --version`.
- Git, to clone the repository.
- A VISA backend such as the Keysight IO Libraries. PyVISA alone is not enough, and pip cannot install it.
### Create the environment
```powershell
git clone https://github.com/Bera97/energy_storage_testing.git
cd energy_storage_testing
py -3.11 -m venv .SMUvenv
.\.SMUvenv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```
### Check that it works
```powershell
python -m smu --help
python -m pytest tests -q
python checks\check_visa.py
```
The tests run offline. `check_visa.py` needs the SMU connected over USB and lists what VISA can see.
### Daily use
- Activate the environment in every new terminal with `.\.SMUvenv\Scripts\Activate.ps1`. The prompt then starts with `(.SMUvenv)`. Leave it with `deactivate`.
- If PowerShell refuses to run the activation script, allow it for this window only: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
- Do not copy or move the `.SMUvenv` folder to another PC: it stores absolute paths. Delete it (`Remove-Item -Recurse -Force .SMUvenv`) and create it again with the commands above.
- After installing or upgrading a package, refresh the list and commit it: `python -m pip freeze | Set-Content -Encoding ascii requirements.txt`.
## Commands
```powershell
# Preview: validate the profile and print the plan. No hardware. This is the default.
python -m smu --config .\configs\preconditioning_ch1.yaml --preview
# Run on hardware
python -m smu --config .\configs\preconditioning_ch1.yaml --execute
# Run on hardware, then analyze the finished run
python -m smu --config .\configs\preconditioning_ch1.yaml --execute --analyze
# Analyze an existing run (pass the run folder name inside output.root_directory)
python -m smu --config .\configs\preconditioning_ch1.yaml --analyze 20261110_2230_channel1
# Two channels of one instrument: pass both profiles
python -m smu --config .\configs\preconditioning_ch1.yaml --config .\configs\preconditioning_ch2.yaml --execute --analyze
# Development
python -m pyflakes smu.py drivers acquisition experiments recording analysis checks tests
python -m pytest tests -q
# Check that VISA can see the instrument (the address is hardcoded inside the script)
python checks\check_visa.py
```
How it behaves:
- `--execute` is the only flag that touches hardware. `--preview` and `--analyze` never connect.
- A run goes into `output.root_directory\<timestamp>_<output.file_name>`, so runs never overwrite each other.
- Analysis goes into `output.analysis_directory\<run folder name>`; it is refused if that folder already exists.
- If a run fails, analysis is skipped and the recordings are kept. There is no automatic retry or resume.
- Only flags exist. Old subcommands such as `plan`, `run` and `dual-run` are rejected.
- For two channels, use the same `visa_address` and serial, different `specimen_id` values and the same output folders. Never run two single-channel processes against one instrument.
## The YAML profile
Every profile in `configs/` has the same sections in the same order. The first nine are common to all experiments:
```yaml
schema_version: 1
experiment:
  type: preconditioning        # which experiment to run (see below)
  name: cell_preconditioning
  cycles: 1                    # how many repetitions of the experiment
dut:                           # the cell under test
  name: ...
  specimen_id: "7&8"
  category: lic                # battery | edlc | lic
  chemistry: LIC
  manufacturer: ...
  model: ...
  nominal_capacity_ah: 0.03556
  nominal_capacitance_f: 80.0
  ratings:
    minimum_voltage_v: 2.19
    maximum_voltage_v: 3.81
    maximum_continuous_charge_current_a: 0.4
    maximum_continuous_discharge_current_a: 0.4
instrument:
  visa_address: USB0::0x2A8D::0x9201::MY61391173::0::INSTR
  channel: 1                   # 1 | 2
  four_wire: true              # true = 4-wire sensing, false = 2-wire
  nplc: 1.0                    # measurement integration time in power-line cycles
acquisition:
  interval_s: 0.2              # sample interval
  maximum_sample_gap_s: 0.5    # a longer gap between samples aborts the run
charge:
  mode: cc_cv                  # constant current, then constant voltage
  current:                     # set exactly one of the three, the others null
    current_a: 0.4
    current_fraction: null     # fraction of maximum_continuous_charge_current_a
    c_rate: null               # needs nominal_capacity_ah
  target_voltage_v: 3.8
  cv_voltage_tolerance_v: 0.05
  termination:                 # when the constant-voltage stage is finished
    mode: after_current_threshold
    current_reference: configured_charge_current   # or rated_max_charge_current
    current_factor: 0.25       # threshold = factor x reference current
    hold_time_s: 5
  maximum_duration_s: 3600     # timeouts: reaching them is a failure
  maximum_cv_duration_s: 1800
rest:
  after_charge_s: 5
  after_discharge_s: 15
  mode: zero_current_logging   # outputs_off | zero_current_logging
  maximum_abs_current_a: 0.001 # fault limit for zero_current_logging
discharge:
  mode: constant_current
  current:
    basis: rated_max_discharge_fraction
    factor: 1                  # fraction of maximum_continuous_discharge_current_a
  cutoff_voltage_v: 3.4        # the discharge ends here
  maximum_duration_s: 3600
output:
  root_directory: runs
  analysis_directory: analysis_outputs
  file_name: esr_ch1  # run folder = <timestamp>_<file_name>
```
After these come six type-specific sections: `sweep`, `esr`, `leakage`, `profile`, `profile_control` and `power_control`. The sections the experiment type uses are active; the others are commented out with example values. To change the experiment type, set `experiment.type`, comment out the old type's section and uncomment the new one.
Things worth knowing:
- **Basic cycle:** charge (CC, then CV at `target_voltage_v`), rest, discharge at constant current to `cutoff_voltage_v`, rest. This is repeated `experiment.cycles` times.
- **Rest modes:** `outputs_off` switches the output off and records nothing. `zero_current_logging` keeps the output on at 0 A and logs voltage and current, with `maximum_abs_current_a` as a software fault guard.
- **Termination modes:** `current_threshold` ends the CV stage after the current stays below the threshold for `hold_time_s`. `from_cv_entry` ends it `hold_time_s` after CV is first confirmed. `after_current_threshold` ends it `hold_time_s` after the current first drops below the threshold.
- **Optional `execution` block:** `expected_serial`, `maximum_voltage_v` and `maximum_current_a`. By default the serial comes from the USB address and the limits from the DUT ratings, so most profiles omit it. The connected instrument's identity is always checked.
- **Rules:** unknown fields and duplicate keys are rejected, and the limits in a profile are the operator's, not independently verified.
## Experiments
Each experiment type is selected by `experiment.type`. Below, only the parts that differ are shown; everything else is the common profile above.
### preconditioning
Plain cycling: charge, rest, discharge, rest, repeated `experiment.cycles` times. Use it to condition a cell or as a baseline. No type-specific section; the whole experiment is set by `charge`, `rest`, `discharge` and `experiment.cycles`.
- Profiles: `preconditioning_ch1.yaml` (channel 1, specimen 7&8) and `preconditioning_ch2.yaml` (channel 2, specimen 5&6). Blank copy-and-fill template for another capacitor: `preconditioning.template.yaml`.
- Output: one recording per phase (`metadata.json`, `measurements.csv`, `COMPLETE`). Analysis writes per-phase exports plus `summary.json`, `summary.csv` and `ANALYSIS_COMPLETE`.
### charge_current_sweep
Repeats the same cycles at several charge currents to compare them.
```yaml
sweep:
  charge_current_a: [0.1, 0.2, 0.4]
  repeats: 1
  initial_discharge: true      # required
```
- One initial discharge plus rest runs once before the first condition. Then each current runs its full cycles, with repeats grouped under each current.
- The CV termination current is a fraction of the configured charge current, so the stop threshold changes with it.
- Analysis adds `cycle_comparison.csv` and `current_summary.csv`.
- Profiles: `charge_current_sweep_ch1.yaml` (channel 1, specimen 7&8) and `charge_current_sweep_ch2.yaml` (channel 2, specimen 5&6). Blank copy-and-fill template for another capacitor: `charge_current_sweep.template.yaml`.
### discharge_current_sweep
Same idea for the discharge current; charging stays fixed.
```yaml
sweep:
  discharge_current_a: [0.4, 0.35]   # positive amperes, distinct, within the discharge rating
  repeats: 1
  initial_discharge: true
```
- `discharge.current` sets only the initial preparation discharge; the sweep list sets the conditions.
- Analysis adds `discharge_current_summary.csv`.
- Profiles: `discharge_current_sweep_ch1.yaml` (channel 1, specimen 7&8) and `discharge_current_sweep_ch2.yaml` (channel 2, specimen 5&6). Blank copy-and-fill template for another capacitor: `discharge_current_sweep.template.yaml`.
### cv_hold_sweep
Compares how long the cell is held in constant voltage. The durations are a list in the termination block, not in `sweep`.
```yaml
charge:
  termination:
    mode: from_cv_entry              # or after_current_threshold
    current_reference: configured_charge_current
    current_factor: 0.1
    hold_time_s: [15, 30, 60]        # the swept durations
sweep:
  repeats: 1
  initial_discharge: true
```
- Every duration must be shorter than `maximum_cv_duration_s`. The charge current stays fixed.
- Analysis adds `hold_time_summary.csv`.
- Profiles: `cv_hold_sweep_ch1.yaml` (channel 1, specimen 7&8) and `cv_hold_sweep_ch2.yaml` (channel 2, specimen 5&6). Blank copy-and-fill template for another capacitor: `cv_hold_sweep.template.yaml`.
### termination_current_factor_sweep
Compares different CV stop thresholds. The factors are a list in the termination block.
```yaml
charge:
  termination:
    mode: after_current_threshold
    current_reference: configured_charge_current
    current_factor: [0.1, 0.5]       # the swept factors
    hold_time_s: 5
sweep:
  repeats: 1
  initial_discharge: true
```
- Profiles: `termination_factor_sweep_ch1.yaml` (channel 1, specimen 7&8) and `termination_factor_sweep_ch2.yaml` (channel 2, specimen 5&6). Blank copy-and-fill template for another capacitor: `termination_factor_sweep.template.yaml`.
### constant_power_discharge_sweep
Charges at a fixed current, then discharges at constant power instead of constant current, for each power in the list. The host computes the current from the measured voltage, so timing is not hardware-qualified.
```yaml
sweep:
  power_w: [0.4, 0.8]
  repeats: 1
  initial_discharge: true
power_control:
  maximum_current_a: 0.4
  update_interval_s: 0.2
  maximum_feedback_age_s: 2.5
  relative_tolerance: 0.05
  absolute_tolerance_w: 0.005
  startup_grace_s: 2.0
  maximum_tracking_error_s: 3.0
```
- Each power must satisfy `power_w / cutoff_voltage_v <= maximum_current_a`, and a zero cutoff is not supported. The initial preparation is a constant-current discharge from the normal `discharge` section.
- Runs on one channel, or on both channels of one instrument in one shared session. Offline `--analyze` replays the recorded evidence.
- Profiles: `constant_power_sweep_ch1.yaml` (channel 1, specimen 7&8) and `constant_power_sweep_ch2.yaml` (channel 2, specimen 5&6). Blank copy-and-fill template for another capacitor: `constant_power_sweep.template.yaml`.
### profile_discharge_test
Discharges with a stepped current or power profile instead of one value. The sequence is an initial constant-current discharge, then `experiment.cycles` repetitions of charge, rest, profile discharge, rest. The profile repeats until the cutoff voltage or `discharge.maximum_duration_s` ends it.
```yaml
profile:
  kind: power                  # current (A) | power (W)
  steps:
  - duration_s: 20             # whole seconds, at least 1
    value: 1.0                 # positive discharges, 0 is a pause
  - duration_s: 10
    value: 0.0
  - duration_s: 20
    value: 0.6
profile_control:
  maximum_current_a: 0.4
  update_interval_s: 1.0       # at most 1 s
  maximum_feedback_age_s: 2.5
  relative_tolerance: 0.05
  absolute_tolerance_w: 0.005
  startup_grace_s: 2.0
  maximum_tracking_error_s: 3.0
  zero_current_tolerance_a: 0.002
  voltage_lead: false          # optional, default false
  regular_updates: false       # optional, default false
  edge_compensation: false     # optional, default false
```
- At least one step must discharge.
- Profiles: `profile_discharge_ch1.yaml` (channel 1, specimen 7&8) and `profile_discharge_ch2.yaml` (channel 2, specimen 5&6). The current, lead, regular and edge variants are listed in the comment at the top of the profile. Blank copy-and-fill template for another capacitor: `profile_discharge.template.yaml`.
### esr_current_step_test
Measures the series resistance (ESR) of a cell or assembly with instrument-timed current steps. The channel holds a bias current (positive charges, negative discharges), then the SMU transient system outputs a short step and samples voltage, current and time with one timer. Resistance is read at fixed reference times after the step, so always quote the reference time. The common `charge`, `rest` and `discharge` sections are required by the schema but ignored.
```yaml
esr:
  bias_a: [0]                  # bias currents in A (positive charges); 0 = steps from rest
  step_a: 0.2                  # step size in A
  max_current_a: 0.2           # optional current ceiling
  repeats: 4                   # bursts per bias
  sample_us: 50                # sample period, at least 20
  pre_ms: 50                   # sampling before the step
  pulse_ms: 1000               # step duration
  post_ms: 50                  # sampling after the step
  hold_s: 5                    # hold at the bias before the bursts
  recover_s: 10                # hold between bursts
  ref_ms: [0.25, 0.5, 1, 10, 100]    # reference times, well inside pulse_ms
  fit_ref_s: [0.001, 0.01, 0.1]      # reference times for the fits
```
- A burst outputs the bias, then bias plus or minus `step_a`, then the bias again. A step that ends near 0 A is an interruption.
- Optional: `aperture_fraction` (0.8), `margin_v` (0.10), `window_v` ([LOW, HIGH] override of the safe voltage window) and `drift_hold_c_f` / `drift_cycle_c_f` (effective capacitances, 40 F and 70 F, for the voltage-drift prediction).
- Protection is the voltage window checked at every hold sample, the start-voltage check and an outputs-off shutdown on every exit. The drift prediction is only an early refusal.
- Output: `esr_bursts.csv` (raw samples), `esr_monitor.csv` (holds), `esr_metadata.json`, `esr_summary.csv` and `COMPLETE`. Analysis writes `esr_summary.csv`, `esr_by_bias.csv`, `esr_fit.csv` and `ANALYSIS_COMPLETE`, and refuses a profile that differs from the one recorded in the run. Beyond about 100 ms use `esr_fit.csv`, because the summary values include a ramp term while current still flows.
- ESR depends on state of charge. Compare charge and discharge at the same rest voltage, not the same terminal voltage.
- Two channels run one after the other, channel 1 first, in one shared session. The run folder holds `channel_1/`, `channel_2/` and `esr_dual.json`.
- Profiles: `esr_ch1.yaml` (channel 1, specimen 7&8) and `esr_ch2.yaml` (channel 2, specimen 5&6). The interruption variants are listed in the comment at the top of the profile. Blank copy-and-fill template for another capacitor: `esr.template.yaml`.
### leakage_current_test
Holds one channel at a constant voltage and logs the supply current for up to 72 h. The hold voltage is `charge.target_voltage_v` and the charge current is the compliance limit. Set the hold voltage close to the cell's present voltage to avoid a large initial current. The cell is not cycled, so `experiment.cycles` must be 1, and the `rest` and `discharge` sections are ignored. The initial charge-up transient is part of the data, so interpret only the late-time current.
```yaml
leakage:
  maximum_duration_s: 600      # at most 259200 (72 h)
  schedule:                    # 1 to 20 segments; the last until_s equals maximum_duration_s
    - {until_s: 600, interval_s: 0.5}
  early_stop:
    enabled: false             # when true also: minimum_duration_s, window_s, relative_change,
                               # check_interval_s, consecutive_checks
  report_times_s: [60, 300, 600]
  final_window_s: 120
  maximum_consecutive_read_failures: 2   # default 2, at most 10
  range_control:
    mode: step_down            # supports compliance currents up to 1 A
```
- Each `interval_s` must be at least `acquisition.interval_s`, and the whole schedule may hold at most 1,000,000 records.
- Output: `leakage_samples.csv` and `leakage_metadata.json`. With two profiles the run folder holds `channel_1/` and `channel_2/`.
- Profiles: `leakage_ch1.yaml` (channel 1, specimen 7&8) and `leakage_ch2.yaml` (channel 2, specimen 5&6). The 72 h variant is listed in the comment at the top of the profile. Blank copy-and-fill template for another capacitor: `leakage.template.yaml`.
