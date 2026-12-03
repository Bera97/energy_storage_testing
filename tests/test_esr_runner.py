"""ESR runner on the simulated instrument: recording, safety stops and shutdown."""
from copy import deepcopy
import csv
import json
import math
from pathlib import Path
import pytest
from analysis.esr_analysis import analyze_esr_run
from esr_simulation import SimSMU, iter_clock
from experiments.config import load_config
from experiments.esr_planning import build_esr_plan
from experiments.esr_runner import run_execute
ROOT = Path(__file__).resolve().parents[1]
ESR = {"bias_a": [0.2], "step_a": 0.2, "max_current_a": 0.4, "repeats": 2, "sample_us": 100,
       "pre_ms": 20, "pulse_ms": 50, "post_ms": 30, "hold_s": 0.2, "recover_s": 0.2,
       "ref_ms": [1, 10], "fit_ref_s": [0.001, 0.01]}
class Sim(SimSMU):
    serial = "MY61391173"
    def __init__(self, resource):
        super().__init__(resource)
        self.identity = f"Keysight Technologies,B2902B,{self.serial},1.0"
class WrongSerial(Sim):
    serial = "OTHERSERIAL"
class HighVoltage(Sim):
    def __init__(self, resource):
        super().__init__(resource)
        self.cell.vc = 3.9
class Interrupted(Sim):
    def connect(self):
        raise KeyboardInterrupt()
def model(ms):
    return 0.010 + 0.005 * (1 - math.exp(-ms * 1e-3 / 0.02))
def sim_document(**esr):
    document = deepcopy(load_config(ROOT / "configs" / "esr_rest_7_8_ch1.yaml")["config"])
    document["esr"] = {**ESR, **esr}
    return document
def recording(cls, made):
    def factory(resource):
        made.append(cls(resource))
        return made[-1]
    return factory
def run(document, root, factory=Sim, name="run1"):
    plan = build_esr_plan(document)
    return run_execute(document, plan, factory, root=root, sleep=lambda s: None,
                       clock=iter_clock(), run_name=name)
def metadata(root, name="run1"):
    return json.loads((root / name / "esr_metadata.json").read_text(encoding="utf-8"))
def test_simulated_run_is_recorded_and_replays(tmp_path):
    document = sim_document()
    directory = run(document, tmp_path)
    assert directory == tmp_path / "run1" and (directory / "COMPLETE").is_file()
    meta = metadata(tmp_path)
    assert meta["state"] == "completed" and meta["run_name"] == "run1"
    assert meta["configuration"] == document and meta["shutdown_verified"] is True
    assert meta["bursts_recorded"] == 4 == meta["plan"]["bursts_total"]
    result = analyze_esr_run(directory, tmp_path / "out", expected_document=document)
    assert result["valid"] is True and result["configuration_checked"] is True
    with open(tmp_path / "out" / "esr_fit.csv", newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    stops = [r for r in rows if r["kind"] == "interrupt"]
    assert len(stops) == 2
    assert all(float(r["r_10ms_ohm"]) == pytest.approx(model(10), abs=0.001) for r in stops)
def test_serial_mismatch_stops_before_any_burst_and_shuts_down(tmp_path):
    made = []
    with pytest.raises(RuntimeError, match="serial"):
        run(sim_document(), tmp_path, recording(WrongSerial, made))
    meta = metadata(tmp_path)
    assert meta["state"] == "raised" and meta["shutdown_verified"] is True
    assert meta["bursts_recorded"] == 0 and not (tmp_path / "run1" / "COMPLETE").exists()
    assert made[0].on == {1: False, 2: False}
def test_start_voltage_outside_the_window_is_refused(tmp_path):
    made = []
    with pytest.raises(RuntimeError, match="outside"):
        run(sim_document(), tmp_path, recording(HighVoltage, made))
    assert metadata(tmp_path)["bursts_recorded"] == 0
    assert made[0].on == {1: False, 2: False}
def test_predicted_drift_outside_the_window_is_refused(tmp_path):
    made = []
    with pytest.raises(RuntimeError, match="Predicted voltage drift"):
        run(sim_document(hold_s=1000), tmp_path, recording(Sim, made))
    assert metadata(tmp_path)["bursts_recorded"] == 0
    assert made[0].on == {1: False, 2: False}
def test_existing_run_folder_is_never_reused(tmp_path):
    run(sim_document(), tmp_path)
    made = []
    with pytest.raises(FileExistsError):
        run(sim_document(), tmp_path, recording(Sim, made))
    assert made == []
def test_interrupt_during_connect_is_recorded_and_shut_down(tmp_path):
    made = []
    with pytest.raises(KeyboardInterrupt):
        run(sim_document(), tmp_path, recording(Interrupted, made))
    meta = metadata(tmp_path)
    assert meta["state"] == "raised" and meta["shutdown_verified"] is True
    assert made[0].on == {1: False, 2: False}
