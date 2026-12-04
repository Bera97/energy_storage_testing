"""Single-channel ESR must refuse --execute --analyze before touching hardware when analysis is not configured."""
from pathlib import Path
import yaml
import experiments.esr_execution as esr_execution
import smu
PROFILE = Path(__file__).resolve().parents[1] / "configs" / "esr_rest_7_8_ch1.yaml"
def write_profile(tmp_path, *, analysis_directory):
    document = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    document["output"]["root_directory"] = str(tmp_path / "runs")
    if analysis_directory:
        document["output"]["analysis_directory"] = str(tmp_path / "analysis")
    else:
        document["output"].pop("analysis_directory", None)
    path = tmp_path / "esr.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return str(path)
def fake_run(calls):
    def run(document, run_name):
        calls.append((document, run_name))
        return 0
    return run
def test_execute_and_analyze_is_refused_before_hardware_without_analysis_directory(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(esr_execution, "run_configured_esr", fake_run(calls))
    status = smu.main(["--config", write_profile(tmp_path, analysis_directory=False), "--execute", "--analyze"])
    assert status == 1
    assert calls == []
    assert "output.analysis_directory" in capsys.readouterr().err
def test_execute_alone_still_runs_without_analysis_directory(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(esr_execution, "run_configured_esr", fake_run(calls))
    status = smu.main(["--config", write_profile(tmp_path, analysis_directory=False), "--execute"])
    assert status == 0
    assert len(calls) == 1
def test_execute_and_analyze_runs_and_analyzes_the_same_run_when_configured(tmp_path, monkeypatch):
    calls, analyzed = [], []
    monkeypatch.setattr(esr_execution, "run_configured_esr", fake_run(calls))
    monkeypatch.setattr(smu, "_unified_esr_analyze", lambda document, run_name: analyzed.append(run_name) or 0)
    status = smu.main(["--config", write_profile(tmp_path, analysis_directory=True), "--execute", "--analyze"])
    assert status == 0
    assert len(calls) == 1 and analyzed == [calls[0][1]]
