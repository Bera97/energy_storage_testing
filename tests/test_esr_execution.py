"""ESR execution wiring: run names, destination policy, exit codes, reporting and the public command."""
import json
import re
import pytest
import yaml
import smu
from analysis import esr_analysis
from esr_simulation import iter_clock
from experiments import esr_execution
from test_esr_analysis import good_bursts, profile_file, write_run
from test_esr_runner import Interrupted, Sim, WrongSerial, recording, sim_document
NAME = "20261203_120000_esr"
def prepared(tmp_path):
    document = sim_document()
    document["output"]["root_directory"] = str(tmp_path / "runs")
    return document
def execute(document, name, factory):
    return esr_execution.run_configured_esr(
        document, name, smu_factory=factory, sleep=lambda s: None, clock=iter_clock())
def test_success_reports_a_summary(tmp_path, capsys):
    made = []
    assert execute(prepared(tmp_path), NAME, recording(Sim, made)) == 0
    destination = (tmp_path / "runs").absolute() / NAME
    out = capsys.readouterr().out
    report = json.loads(out[out.rindex("{"):])
    assert report["state"] == "completed" and report["hardware_qualified"] is False
    assert report["directory"] == str(destination) and report["bursts_recorded"] == 4
    assert (destination / "COMPLETE").is_file()
@pytest.mark.parametrize("name", ["../x", "a b", "", "x" * 81])
def test_bad_run_names_are_refused_before_connecting(tmp_path, name):
    made = []
    assert execute(prepared(tmp_path), name, recording(Sim, made)) == 1
    assert made == []
def test_existing_destination_is_refused_before_connecting(tmp_path, capsys):
    (tmp_path / "runs" / NAME).mkdir(parents=True)
    made = []
    assert execute(prepared(tmp_path), NAME, recording(Sim, made)) == 1
    assert made == [] and "already exists" in capsys.readouterr().err
def test_invalid_profile_is_refused_before_connecting(tmp_path):
    document = prepared(tmp_path)
    del document["esr"]
    made = []
    assert execute(document, NAME, recording(Sim, made)) == 1
    assert made == []
def test_identity_mismatch_returns_1_reports_the_directory_and_shuts_down(tmp_path, capsys):
    made = []
    assert execute(prepared(tmp_path), NAME, recording(WrongSerial, made)) == 1
    err = capsys.readouterr().err
    report = json.loads(err[err.index("{"):])
    assert report["error_type"] == "RuntimeError" and "serial" in report["error_message"]
    assert report["directory"] == str((tmp_path / "runs").absolute() / NAME)
    assert made[0].on == {1: False, 2: False}
def test_keyboard_interrupt_returns_130_and_shuts_down(tmp_path):
    made = []
    assert execute(prepared(tmp_path), NAME, recording(Interrupted, made)) == 130
    assert made[0].on == {1: False, 2: False}
def test_cli_execute_dispatches_with_a_timestamped_run_name(tmp_path, monkeypatch):
    path = profile_file(tmp_path)
    seen = []
    monkeypatch.setattr(esr_execution, "run_configured_esr",
                        lambda document, run_name: seen.append(run_name) or 0)
    assert smu.main(["--config", path, "--execute"]) == 0
    assert re.fullmatch(r"\d{8}_\d{6}_esr_test", seen[0])
def test_cli_execute_then_analyze_uses_the_recorded_run(tmp_path, monkeypatch):
    path = profile_file(tmp_path)
    names = []
    def runner(document, run_name):
        write_run(tmp_path / "runs" / run_name, good_bursts())
        names.append(run_name)
        return 0
    monkeypatch.setattr(esr_execution, "run_configured_esr", runner)
    assert smu.main(["--config", path, "--execute", "--analyze"]) == 0
    assert (tmp_path / "out" / names[0] / "esr_fit.csv").is_file()
def test_cli_failed_run_skips_analysis(tmp_path, monkeypatch, capsys):
    path = profile_file(tmp_path)
    monkeypatch.setattr(esr_execution, "run_configured_esr", lambda document, run_name: 1)
    monkeypatch.setattr(esr_analysis, "analyze_esr_run",
                        lambda *a, **k: pytest.fail("analysis must be skipped"))
    assert smu.main(["--config", path, "--execute", "--analyze"]) == 1
    assert "analysis skipped" in capsys.readouterr().err
def test_public_command_runs_and_analyzes_on_the_simulator(tmp_path, monkeypatch, capsys):
    document = prepared(tmp_path)
    document["output"].update(analysis_directory=str(tmp_path / "out"), file_name="esr_test")
    path = tmp_path / "esr.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(esr_execution, "default_factory", Sim)
    assert smu.main(["--config", str(path), "--execute", "--analyze"]) == 0
    runs = [p for p in (tmp_path / "runs").iterdir() if p.is_dir()]
    assert len(runs) == 1 and (runs[0] / "COMPLETE").is_file()
    assert (tmp_path / "out" / runs[0].name / "esr_fit.csv").is_file()
    assert '"hardware_qualified": false' in capsys.readouterr().out
