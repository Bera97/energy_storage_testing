"""Shared run-folder policy and failure reporting."""
import json
import pytest
from experiments.run_support import check_run_destination, report_failure, require_run_name
@pytest.mark.parametrize("name", ["a", "run_1-2", "x" * 80])
def test_valid_run_names(name):
    require_run_name(name)
@pytest.mark.parametrize("name", ["", "a b", "../x", "x" * 81, None, 5])
def test_invalid_run_names(name):
    with pytest.raises(ValueError, match="Run name requires"):
        require_run_name(name)
def test_new_destination_is_accepted(tmp_path):
    check_run_destination(tmp_path / "runs" / "new_run")
def test_existing_destination_is_refused(tmp_path):
    (tmp_path / "taken").mkdir()
    with pytest.raises(ValueError, match="already exists"):
        check_run_destination(tmp_path / "taken")
def test_parent_traversal_is_refused(tmp_path):
    with pytest.raises(ValueError, match="symlinks or parent traversal"):
        check_run_destination(tmp_path / "a" / ".." / "run")
@pytest.mark.parametrize("error,status", [(ValueError("bad"), 1), (KeyboardInterrupt(), 130)])
def test_report_failure_prints_json_and_returns_status(error, status, capsys):
    assert report_failure(error, None, outputs_reported_off=True) == status
    report = json.loads(capsys.readouterr().err)
    assert report["state"] == "raised" and report["directory"] is None
    assert report["error_type"] == type(error).__name__ and report["outputs_reported_off"] is True
def test_report_failure_includes_notes_and_directory(capsys, tmp_path):
    error = RuntimeError("boom")
    error.add_note("cleanup failed")
    report_failure(error, tmp_path)
    report = json.loads(capsys.readouterr().err)
    assert report["notes"] == ["cleanup failed"] and report["directory"] == str(tmp_path)
