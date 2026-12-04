"""Variants of the template profiles in configs/, built in memory for tests.
configs/ keeps one template per experiment type and channel. The variants that
tests need (ESR interruptions, profile current/lead/regular/edge, 72 h leakage)
are derived from those templates here.
"""
import atexit
import shutil
import tempfile
from pathlib import Path
import yaml
CONFIGS = Path(__file__).resolve().parents[1] / "configs"
_DIRECTORY = Path(tempfile.mkdtemp(prefix="smu_profile_variants_"))
atexit.register(shutil.rmtree, _DIRECTORY, ignore_errors=True)
ESR_BASE = dict(
    step_a=0.2, max_current_a=0.2, sample_us=1000, pre_ms=1000, pulse_ms=12000,
    post_ms=1000, hold_s=20, recover_s=20,
    ref_ms=list((100, 1000, 5000)),
    fit_ref_s=list((0.01, 0.1, 1.0, 2.0, 5.0, 8.0)),
)
ESR_KINDS = {"discharge": ((-0.2,), 6), "charge": ((0.2,), 5), "paired": ((-0.2, 0.2), 2)}
PROFILE_FLAGS = {
    "power": (False, False, False),
    "current": (False, False, False),
    "lead": (True, False, False),
    "regular": (True, True, False),
    "edge": (True, True, True),
}
def template(name):
    return yaml.safe_load((CONFIGS / f"{name}.yaml").read_text(encoding="utf-8"))
def esr_variant(kind="rest", channel=1):
    document = template(f"esr_ch{channel}")
    if kind != "rest":
        biases, repeats = ESR_KINDS[kind]
        document["esr"] = dict(ESR_BASE, bias_a=list(biases), repeats=repeats)
    return document
def profile_variant(kind="power", channel=1):
    document = template(f"profile_discharge_ch{channel}")
    if kind == "current":
        document["profile"] = {"kind": "current", "steps": [
            {"duration_s": 20, "value": 0.3},
            {"duration_s": 10, "value": 0.0},
            {"duration_s": 20, "value": 0.15},
        ]}
    lead, regular, edge = PROFILE_FLAGS[kind]
    document["profile_control"].update(voltage_lead=lead, regular_updates=regular, edge_compensation=edge)
    return document
def leakage_variant(kind="short", channel=1):
    document = template(f"leakage_ch{channel}")
    if kind == "long":
        document["leakage"] = {
            "maximum_duration_s": 259200,
            "schedule": [{"until_s": 259200, "interval_s": 0.5}],
            "early_stop": {"enabled": False},
            "report_times_s": list((3600, 36000, 86400, 172800, 259200)),
            "final_window_s": 1800,
            "maximum_consecutive_read_failures": 2,
            "range_control": {"mode": "step_down"},
        }
    return document
def _write(document, name):
    target = _DIRECTORY / name
    target.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return target
def esr_path(kind="rest", channel=1):
    return _write(esr_variant(kind, channel), f"esr_{kind}_ch{channel}.yaml")
def profile_path(kind="power", channel=1):
    return _write(profile_variant(kind, channel), f"profile_{kind}_ch{channel}.yaml")
def leakage_path(kind="short", channel=1):
    return _write(leakage_variant(kind, channel), f"leakage_{kind}_ch{channel}.yaml")
