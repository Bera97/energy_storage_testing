"""Two-channel ESR: planning rules, shared session, failure policy, analysis and the public command."""
import json
import re
from pathlib import Path
import pytest
import yaml
import smu
from analysis.esr_analysis import analyze_dual_esr_run
from esr_simulation import iter_clock
from experiments import esr_dual_execution, esr_execution
from experiments.config import load_config
from experiments.esr_dual_execution import run_configured_dual_esr
from experiments.esr_planning import build_dual_esr_plan, validate_dual_esr
from test_esr_runner import Sim, recording, sim_document
ROOT = Path(__file__).resolve().parents[1]
NAME = "20261203_120000_esr_dual"
KINDS = ("rest", "interrupt_discharge", "interrupt_charge", "interrupt_paired")
class DualSim(Sim):
    def __init__(self, resource):
        super().__init__(resource)
        self.connects = self.closes = self.shutdowns = 0
    def connect(self):
        self.connects += 1
        return super().connect()
    def close(self):
        self.closes += 1
        super().close()
    def shutdown(self):
        self.shutdowns += 1
        super().shutdown()
    @staticmethod
    def as_channel_one(command):
        text = re.sub(r"(SOUR|ARM|TRIG|TRAC|OUTP|SENS)2", lambda match: match.group(1) + "1", command)
        return text.replace("(@2)", "(@1)")
    def _write(self, command):
        if command.strip().startswith(":OUTP2 ON"):
            self.on[2] = True
            return
        super()._write(self.as_channel_one(command))
    def _query(self, command):
        if command.strip().startswith(":STAT:OPER:COND?"):
            return str((1 << 4) | (1 << 10))
        return super()._query(self.as_channel_one(command))
class HighDualSim(DualSim):
    def __init__(self, resource):
        super().__init__(resource)
        self.cell.vc = 3.9
class FaultOnChannelTwo(DualSim):
    def _query(self, command):
        if command.strip().startswith(":MEAS:VOLT?") and "(@2)" in command:
            raise RuntimeError("synthetic channel 2 fault")
        return super()._query(command)
class InterruptedDual(DualSim):
    def connect(self):
        raise KeyboardInterrupt()
def pair(tmp_path):
    first, second = sim_document(), sim_document()
    second["instrument"]["channel"] = 2
    second["dut"]["specimen_id"] = "5&6"
    second["experiment"]["name"] = "esr_rest_5_6_ch2"
    second["output"]["file_name"] = "esr_rest_5_6_ch2"
    for document in (first, second):
        document["output"].update(root_directory=str(tmp_path / "runs"), analysis_directory=str(tmp_path / "out"))
    return first, second
def run(tmp_path, factory, documents=None, name=NAME):
    return run_configured_dual_esr(list(documents or pair(tmp_path)), name, smu_factory=factory,
                                   sleep=lambda s: None, clock=iter_clock())
def batch_of(tmp_path):
    destination = (tmp_path / "runs").absolute() / NAME
    return destination, json.loads((destination / "esr_dual.json").read_text(encoding="utf-8"))
def profile_files(tmp_path):
    paths = []
    for number, document in enumerate(pair(tmp_path), 1):
        path = tmp_path / f"esr_ch{number}.yaml"
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        paths.append(str(path))
    return paths
def load(name):
    return load_config(ROOT / "configs" / name)["config"]
@pytest.mark.parametrize("kind", KINDS)
def test_bundled_channel_pairs_plan(kind):
    plan = build_dual_esr_plan([load(f"esr_{kind}_5_6_ch2.yaml"), load(f"esr_{kind}_7_8_ch1.yaml")])
    assert plan["dual"] is True and [item["channel"] for item in plan["channels"]] == [1, 2]
    assert plan["bursts_total"] == sum(item["bursts_total"] for item in plan["channels"])
    json.dumps(plan, allow_nan=False)
@pytest.mark.parametrize("change,match", [
    (lambda a, b: b["instrument"].update(channel=1), "channel 1 and one for channel 2"),
    (lambda a, b: b["dut"].update(specimen_id="7&8"), "different, non-placeholder"),
    (lambda a, b: b["instrument"].update(visa_address="USB0::0x2A8D::0x9201::OTHER::0::INSTR"),
     "same VISA resource"),
    (lambda a, b: b.update(execution={"expected_serial": "OTHER", "maximum_voltage_v": 3.81, "maximum_current_a": 0.4}), "same expected serial"),
    (lambda a, b: b["output"].update(root_directory="elsewhere"), "same output"),
    (lambda a, b: b["experiment"].update(type="preconditioning"), "experiment.type"),
])
def test_invalid_pairs_are_rejected(tmp_path, change, match):
    first, second = pair(tmp_path)
    change(first, second)
    with pytest.raises(ValueError, match=match):
        validate_dual_esr([first, second])
def test_both_channels_run_in_one_shared_session(tmp_path, capsys):
    made = []
    assert run(tmp_path, recording(DualSim, made)) == 0
    destination, batch = batch_of(tmp_path)
    assert batch["state"] == "completed" and (destination / "ESR_DUAL_COMPLETE").is_file()
    assert [item["state"] for item in batch["channels"]] == ["completed", "completed"]
    for number in (1, 2):
        assert (destination / f"channel_{number}" / "COMPLETE").is_file()
        meta = json.loads((destination / f"channel_{number}" / "esr_metadata.json").read_text(encoding="utf-8"))
        assert meta["plan"]["channel"] == number and meta["configuration"]["instrument"]["channel"] == number
    sim = made[0]
    assert len(made) == 1 and sim.connects == 1 and sim.closes == 1 and sim.shutdowns == 2
    assert sim.on == {1: False, 2: False}
    assert '"hardware_qualified": false' in capsys.readouterr().out
@pytest.mark.parametrize("cls,code,states", [
    (HighDualSim, 1, ["raised", "not_started"]),
    (FaultOnChannelTwo, 1, ["completed", "raised"]),
    (InterruptedDual, 130, ["raised", "not_started"]),
])
def test_failures_stop_the_batch_and_close_the_session(tmp_path, cls, code, states):
    made = []
    assert run(tmp_path, recording(cls, made)) == code
    destination, batch = batch_of(tmp_path)
    assert batch["state"] == "raised" and [item["state"] for item in batch["channels"]] == states
    assert not (destination / "ESR_DUAL_COMPLETE").exists()
    assert (destination / "channel_2").exists() == (states[1] != "not_started")
    assert made[0].closes == 1 and made[0].on == {1: False, 2: False}
def test_bad_names_and_existing_destinations_are_refused_before_connecting(tmp_path):
    made = []
    for name in ("../x", "a b", "", "x" * 81):
        assert run(tmp_path, recording(DualSim, made), name=name) == 1
    (tmp_path / "runs" / NAME).mkdir(parents=True)
    assert run(tmp_path, recording(DualSim, made)) == 1
    assert made == []
def test_dual_run_replays_per_channel_and_checks_profiles(tmp_path):
    first, second = pair(tmp_path)
    assert run(tmp_path, recording(DualSim, []), (first, second)) == 0
    destination, _ = batch_of(tmp_path)
    result = analyze_dual_esr_run(destination, tmp_path / "out" / NAME, expected_documents=[second, first])
    assert result["valid"] is True and result["state"] == "completed"
    for key in ("channel_1", "channel_2"):
        assert result["channels"][key]["valid"] is True and result["channels"][key]["configuration_checked"] is True
        assert (tmp_path / "out" / NAME / key / "esr_fit.csv").is_file()
    second["esr"]["repeats"] = 3
    with pytest.raises(ValueError, match="differs from the recorded"):
        analyze_dual_esr_run(destination, tmp_path / "out2", expected_documents=[first, second])
def test_failed_channel_is_not_analyzed_and_the_batch_is_invalid(tmp_path):
    assert run(tmp_path, recording(FaultOnChannelTwo, [])) == 1
    destination, _ = batch_of(tmp_path)
    result = analyze_dual_esr_run(destination, tmp_path / "out")
    assert result["valid"] is False and result["state"] == "raised"
    assert result["channels"]["channel_1"]["valid"] is True
    assert result["channels"]["channel_2"] == {"valid": False, "analyzed": False, "state": "raised"}
    with pytest.raises(ValueError, match="not a recorded dual ESR run"):
        analyze_dual_esr_run(tmp_path, tmp_path.parent / "elsewhere")
def test_cli_previews_and_dispatches_two_profiles(tmp_path, capsys, monkeypatch):
    first, second = profile_files(tmp_path)
    assert smu.main(["--config", second, "--config", first]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dual"] is True and plan["will_connect"] is False
    seen = []
    monkeypatch.setattr(esr_dual_execution, "run_configured_dual_esr",
                        lambda documents, run_name: seen.append((documents[0]["instrument"]["channel"], run_name)) or 0)
    assert smu.main(["--config", second, "--config", first, "--execute"]) == 0
    assert seen[0][0] == 1 and re.fullmatch(r"\d{8}_\d{6}_esr_rest_7_8_ch1", seen[0][1])
def test_cli_failed_run_skips_analysis(tmp_path, monkeypatch, capsys):
    first, second = profile_files(tmp_path)
    monkeypatch.setattr(esr_dual_execution, "run_configured_dual_esr", lambda documents, run_name: 1)
    assert smu.main(["--config", first, "--config", second, "--execute", "--analyze"]) == 1
    assert "analysis skipped" in capsys.readouterr().err
def test_cli_errors(tmp_path, capsys):
    first, second = profile_files(tmp_path)
    assert smu.main(["--config", first, "--config", second, "--analyze", "missing"]) == 1
    assert "No recorded dual ESR run" in capsys.readouterr().err
    assert smu.main(["--config", first, "--config", first]) == 1
    assert "channel 1 and one for channel 2" in capsys.readouterr().err
def test_public_command_runs_and_analyzes_both_channels_on_the_simulator(tmp_path, monkeypatch, capsys):
    first, second = profile_files(tmp_path)
    monkeypatch.setattr(esr_execution, "default_factory", DualSim)
    assert smu.main(["--config", first, "--config", second, "--execute", "--analyze"]) == 0
    runs = [p for p in (tmp_path / "runs").iterdir() if p.is_dir()]
    assert len(runs) == 1
    for number in (1, 2):
        assert (runs[0] / f"channel_{number}" / "COMPLETE").is_file()
        assert (tmp_path / "out" / runs[0].name / f"channel_{number}" / "esr_fit.csv").is_file()
    assert '"valid": true' in capsys.readouterr().out
