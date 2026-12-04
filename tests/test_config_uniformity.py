"""Shipped configs share one form: same sections in one order, unused ones commented out."""
from collections import defaultdict
from pathlib import Path
import re
import yaml
CONFIGS = Path(__file__).resolve().parent.parent / "configs"
EXCLUDED = {"esr_resistor_10mohm_ch1.yaml"}  # bench check kept as recorded
OPTIONAL = {"rest.maximum_abs_current_a"}
SECTIONS = ("sweep", "esr", "leakage", "profile", "profile_control", "power_control")
BASE = ["schema_version", "experiment", "dut", "instrument", "acquisition",
        "charge", "rest", "discharge", "output"]
USED = {
    "esr_current_step_test": {"esr"},
    "leakage_current_test": {"leakage"},
    "profile_discharge_test": {"profile", "profile_control"},
    "constant_power_discharge_sweep": {"sweep", "power_control"},
    "charge_current_sweep": {"sweep"},
    "cv_hold_sweep": {"sweep"},
    "termination_current_factor_sweep": {"sweep"},
    "discharge_current_sweep": {"sweep"},
    "preconditioning": set(),
}
LISTED = re.compile(r"^#? ?(" + "|".join(SECTIONS) + r"):\s*$")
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
def test_shipped_configs_carry_no_execution_block():
    with_block = [path.name for path in UNIFORM if "execution" in document(path)]
    assert not with_block, with_block
def test_every_config_lists_all_sections_in_one_order():
    bad = {}
    for path in UNIFORM:
        text = path.read_text(encoding="utf-8")
        doc = yaml.safe_load(text)
        kind = doc["experiment"]["type"]
        listed = [match.group(1) for match in map(LISTED.match, text.splitlines()) if match]
        expected_keys = BASE + [name for name in SECTIONS if name in USED[kind]]
        if listed != list(SECTIONS) or list(doc) != expected_keys:
            bad[path.name] = {"listed": listed, "keys": list(doc)}
    assert not bad, bad
