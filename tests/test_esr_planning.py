"""ESR planning: schema validation, limits, drift prediction, bundled profiles, public preview."""
from copy import deepcopy
import json
from pathlib import Path
import pytest
import smu
from experiments.config import load_config
from experiments.esr_planning import KIND, build_esr_plan, predicted_shifts, validate_esr_test
ROOT = Path(__file__).resolve().parents[1]
PROFILES = (
    "esr_rest_7_8_ch1.yaml",
    "esr_interrupt_discharge_7_8_ch1.yaml",
    "esr_interrupt_charge_7_8_ch1.yaml",
    "esr_interrupt_paired_7_8_ch1.yaml",
    "esr_resistor_10mohm_ch1.yaml",
)
DELETE = object()
def load(name):
    return load_config(ROOT / "configs" / name)["config"]
def changed(name, section, key, value):
    document = deepcopy(load(name))
    if value is DELETE:
        del document[section][key]
    else:
        document[section][key] = value
    return document
@pytest.mark.parametrize("name", PROFILES)
def test_bundled_profiles_validate_and_plan(name):
    document = load(name)
    assert document["experiment"]["type"] == KIND
    plan = build_esr_plan(document)
    assert plan["will_connect"] is False and plan["will_enable_output"] is False
    assert plan["bursts_total"] >= 1 and plan["points"] <= 100000
    json.dumps(plan, allow_nan=False)
    assert validate_esr_test(document)["esr"]["total"] == plan["points"]
def test_rest_profile_matches_the_fast_bench_run():
    plan = build_esr_plan(load("esr_rest_7_8_ch1.yaml"))
    assert (plan["n_pre"], plan["n_pulse"], plan["n_post"]) == (1000, 20000, 1000)
    assert plan["bursts_total"] == 8
    assert plan["ref_ms"] == [0.25, 0.5, 1.0, 10.0, 100.0]
def test_interrupt_profiles_use_the_measured_drift_model():
    plan = build_esr_plan(load("esr_interrupt_discharge_7_8_ch1.yaml"))
    assert plan["bursts_total"] == 6 and plan["points"] == 14000
    expected = -0.2 * 20 / 40 - 6 * 0.2 * 22 / 70
    assert plan["predicted_cumulative_voltage_shift_v"] == pytest.approx([expected])
    shifts = build_esr_plan(load("esr_interrupt_paired_7_8_ch1.yaml"))["predicted_cumulative_voltage_shift_v"]
    assert shifts[0] < -0.2 and shifts[1] == pytest.approx(0.0, abs=1e-12)
def test_resistor_profile_has_a_narrow_window_and_no_capacitive_drift():
    plan = build_esr_plan(load("esr_resistor_10mohm_ch1.yaml"))
    assert plan["voltage_window_v"] == [-0.05, 0.05]
    assert max(abs(x) for x in plan["predicted_cumulative_voltage_shift_v"]) < 0.001
def test_predicted_shifts_formula():
    walk = predicted_shifts([{"bias_a": -0.2, "targets_a": [0.0]}], 20.0, 6, 20.0, 2.0, 12.0, 40.0, 70.0)
    assert walk[0] == pytest.approx(-0.2 * 20.0 / 40.0 - 6 * 0.2 * 22.0 / 70.0)
    pair = predicted_shifts([{"bias_a": 0.2, "targets_a": [0.0]}, {"bias_a": -0.2, "targets_a": [0.0]}],
                            20.0, 2, 20.0, 2.0, 12.0, 40.0, 70.0)
    assert pair[0] > 0.2 and pair[1] == pytest.approx(0.0, abs=1e-12)
@pytest.mark.parametrize("section,key,value,match", [
    ("esr", "sample_us", 10, "at least 20"),
    ("esr", "repeats", 0, "repeats"),
    ("esr", "step_a", 0.5, "exceeds the current ceiling"),
    ("esr", "bias_a", [0.3], "exceeds the current ceiling"),
    ("esr", "bias_a", [], "list of 1 to"),
    ("esr", "ref_ms", [9000], "well inside"),
    ("esr", "pulse_ms", 1, "Burst too short"),
    ("esr", "window_v", [3.0, 2.0], "LOW < HIGH"),
    ("esr", "unknown_option", 1, "unknown fields"),
    ("esr", "hold_s", DELETE, "missing fields"),
    ("experiment", "cycles", 2, "cycles must be 1"),
])
def test_invalid_settings_are_rejected(section, key, value, match):
    with pytest.raises(ValueError, match=match):
        build_esr_plan(changed("esr_interrupt_discharge_7_8_ch1.yaml", section, key, value))
def test_cli_previews_through_the_public_command(capsys):
    path = str(ROOT / "configs" / "esr_interrupt_paired_7_8_ch1.yaml")
    assert smu.main(["--config", path]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["experiment_type"] == KIND and plan["bursts_total"] == 4
    assert smu.main(["--config", path, "--preview"]) == 0
@pytest.mark.parametrize("flags", [["--execute"], ["--analyze", "run1"]])
def test_cli_refuses_modes_that_are_not_wired_yet(flags, capsys):
    path = str(ROOT / "configs" / "esr_interrupt_paired_7_8_ch1.yaml")
    assert smu.main(["--config", path, *flags]) == 1
    assert "not wired" in capsys.readouterr().err
