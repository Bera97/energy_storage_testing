"""Shipped configs share one form per experiment type."""
from collections import defaultdict
from pathlib import Path
import re
import yaml
CONFIGS = Path(__file__).resolve().parents[1] / "configs"
EXCLUDED = {"esr_resistor_10mohm_ch1.yaml"}  # bench check with extra analysis keys
OPTIONAL = {"execution", "execution.expected_serial", "execution.maximum_current_a",
            "execution.maximum_voltage_v", "rest.maximum_abs_current_a"}
ALL = sorted(CONFIGS.glob("*.yaml"))
UNIFORM = [path for path in ALL if path.name not in EXCLUDED]
def document(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))
def paths(node, prefix=""):
    found = set()
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{prefix}.{key}" if prefix else str(key)
            found.add(here)
            found |= paths(value, here)
    return found
def test_every_config_states_its_rest_mode():
    problems = {}
    for path in ALL:
        rest = document(path)["rest"]
        mode = rest.get("mode")
        guarded = "maximum_abs_current_a" in rest
        if mode not in ("outputs_off", "zero_current_logging") or guarded != (mode == "zero_current_logging"):
            problems[path.name] = rest
    assert not problems, problems
def test_files_of_one_type_share_one_key_set():
    groups = defaultdict(dict)
    for path in UNIFORM:
        doc = document(path)
        groups[doc["experiment"]["type"]][path.name] = paths(doc) - OPTIONAL
    for kind, members in groups.items():
        union = set().union(*members.values())
        differences = {name: sorted(union - keys) for name, keys in members.items() if keys != union}
        assert not differences, f"{kind}: {differences}"
def test_output_names_do_not_contradict_channel_or_specimen():
    wrong = {}
    for path in UNIFORM:
        doc = document(path)
        name = doc["output"].get("file_name", "")
        channel = doc["instrument"]["channel"]
        specimen = str(doc["dut"]["specimen_id"]).replace("&", "_")
        channels = {int(tag) for tag in re.findall(r"ch([12])", name)}
        specimens = set(re.findall(r"(?<![0-9])[0-9]_[0-9](?![0-9])", name))
        if channels - {channel} or specimens - {specimen}:
            wrong[path.name] = name
    assert not wrong, wrong
