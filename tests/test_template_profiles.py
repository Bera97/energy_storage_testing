"""Blank template profiles: copy, fill in the cell data, and they equal the channel 1 profile."""
from copy import deepcopy
from pathlib import Path
import pytest
import yaml
from experiments.config import load_config
CONFIGS = Path(__file__).resolve().parents[1] / "configs"
STEMS = ("preconditioning", "charge_current_sweep", "discharge_current_sweep", "cv_hold_sweep",
         "termination_factor_sweep", "constant_power_sweep", "profile_discharge", "esr", "leakage")
def read(name):
    return yaml.safe_load((CONFIGS / name).read_text(encoding="utf-8"))
def fill_in(template, source):
    filled = deepcopy(template)
    filled["experiment"]["name"] = source["experiment"]["name"]
    filled["output"]["file_name"] = source["output"]["file_name"]
    filled["dut"] = deepcopy(source["dut"])
    filled["charge"]["target_voltage_v"] = source["charge"]["target_voltage_v"]
    filled["charge"]["cv_voltage_tolerance_v"] = source["charge"]["cv_voltage_tolerance_v"]
    filled["discharge"]["cutoff_voltage_v"] = source["discharge"]["cutoff_voltage_v"]
    return filled
@pytest.mark.parametrize("stem", STEMS)
def test_template_is_blank_and_not_runnable_as_is(stem):
    template = read(f"{stem}.template.yaml")
    assert template["dut"]["specimen_id"] is None
    assert template["output"]["file_name"] == "REPLACE_WITH_A_NAME"
    with pytest.raises(ValueError):
        load_config(CONFIGS / f"{stem}.template.yaml")
@pytest.mark.parametrize("stem", STEMS)
def test_filled_template_equals_the_channel_one_profile_and_validates(stem, tmp_path):
    source = read(f"{stem}_ch1.yaml")
    filled = fill_in(read(f"{stem}.template.yaml"), source)
    assert filled == source
    path = tmp_path / f"{stem}.yaml"
    path.write_text(yaml.safe_dump(filled, sort_keys=False), encoding="utf-8")
    assert load_config(path)["config"]["experiment"]["type"] == source["experiment"]["type"]
