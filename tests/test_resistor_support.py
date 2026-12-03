"""Helpers shared by the three resistor commissioning checks."""
import json
from types import SimpleNamespace
import pytest
from checks.resistor_load import (
    _report_failure, _require_readbacks, _require_sample_gaps, _run_in_session,
)
def records(*times):
    return [SimpleNamespace(timestamp_s=t) for t in times]
def test_sample_gaps_within_the_limit_pass():
    _require_sample_gaps(records(0.0, 0.1, 0.2), 0.25, "resistor-test")
@pytest.mark.parametrize("times", [(0.0, 0.0), (0.0, 0.5), (1.0, 0.5)])
def test_sample_gaps_outside_the_limit_raise(times):
    with pytest.raises(RuntimeError, match="Unexpected resistor-test sample gap"):
        _require_sample_gaps(records(*times), 0.25, "resistor-test")
def test_readbacks_within_tolerance_pass():
    _require_readbacks({"a": 1.0000001, "b": 2.0}, (("a", 1.0), ("b", 2.0)))
def test_readback_mismatch_names_the_key():
    with pytest.raises(RuntimeError, match="Configuration readback mismatch: b"):
        _require_readbacks({"a": 1.0, "b": 3.0}, (("a", 1.0), ("b", 2.0)))
@pytest.mark.parametrize("error,status", [(ValueError("bad"), 1), (KeyboardInterrupt(), 130)])
def test_report_failure_prints_json_and_returns_status(error, status, capsys):
    assert _report_failure(error, None) == status
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "raised" and report["run_directory"] is None
    assert report["error_type"] == type(error).__name__
def test_report_failure_prefers_the_error_run_directory(capsys, tmp_path):
    error = RuntimeError("boom")
    error.run_directory = tmp_path / "run"
    error.add_note("a note")
    _report_failure(error, "ignored")
    report = json.loads(capsys.readouterr().out)
    assert report["run_directory"] == str(tmp_path / "run") and report["error_notes"] == ["a note"]
ARGUMENTS = SimpleNamespace(resource="R", visa_library=None, base_directory="base")
class Session:
    is_connected = True
    def __init__(self, calls, fail_shutdown=False):
        self.calls = calls
        self.fail_shutdown = fail_shutdown
    def connect(self):
        self.calls.append("connect")
    def shutdown(self):
        self.calls.append("shutdown")
        if self.fail_shutdown:
            raise OSError("no shutdown")
    def close(self):
        self.calls.append("close")
def failing(smu, base_directory, run_id):
    raise RuntimeError("boom")
def test_session_returns_the_result_of_a_successful_run():
    calls = []
    outcome = _run_in_session(ARGUMENTS, "id", lambda smu, base, run_id: ("result", "dir"),
                              lambda resource, timeout, library: Session(calls))
    assert outcome == (None, "result", "dir")
    assert calls == ["connect", "shutdown", "close"]
def test_session_always_shuts_down_and_closes_after_a_failure():
    calls = []
    error, result, directory = _run_in_session(ARGUMENTS, "id", failing,
                                               lambda resource, timeout, library: Session(calls))
    assert isinstance(error, RuntimeError) and result is None and directory is None
    assert calls == ["connect", "shutdown", "close"]
def test_session_notes_a_failed_final_shutdown_on_the_primary_error():
    calls = []
    error, _, _ = _run_in_session(ARGUMENTS, "id", failing,
                                  lambda resource, timeout, library: Session(calls, fail_shutdown=True))
    assert str(error) == "boom"
    assert any("Final session shutdown also failed" in note for note in error.__notes__)
    assert calls[-1] == "close"
