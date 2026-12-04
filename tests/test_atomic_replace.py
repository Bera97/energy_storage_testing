"""Retrying atomic replacement."""
import os
import pytest
from experiments.dual_live import write_manifest
from recording.atomic_replace import ATTEMPTS, replace_with_retry
def flaky(failures, error=PermissionError(13, "locked")):
    real = os.replace
    state = {"calls": 0}
    def replace(source, target):
        state["calls"] += 1
        if state["calls"] <= failures:
            raise error
        return real(source, target)
    return replace, state
def pair(tmp_path):
    source, target = tmp_path / "new.tmp", tmp_path / "final.json"
    source.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    return source, target
def test_replaces_the_target(tmp_path):
    source, target = pair(tmp_path)
    replace_with_retry(source, target)
    assert target.read_text(encoding="utf-8") == "new" and not source.exists()
def test_retries_a_transient_permission_error(tmp_path, monkeypatch):
    source, target = pair(tmp_path)
    replace, state = flaky(2)
    monkeypatch.setattr(os, "replace", replace)
    sleeps = []
    replace_with_retry(source, target, sleep=sleeps.append)
    assert target.read_text(encoding="utf-8") == "new"
    assert state["calls"] == 3 and sleeps == [0.05, 0.1]
def test_gives_up_after_the_last_attempt_and_keeps_the_target(tmp_path, monkeypatch):
    source, target = pair(tmp_path)
    replace, state = flaky(10 ** 6)
    monkeypatch.setattr(os, "replace", replace)
    sleeps = []
    with pytest.raises(PermissionError):
        replace_with_retry(source, target, sleep=sleeps.append)
    assert state["calls"] == ATTEMPTS and len(sleeps) == ATTEMPTS - 1
    assert target.read_text(encoding="utf-8") == "old" and source.exists()
def test_does_not_retry_a_missing_source(tmp_path):
    sleeps = []
    with pytest.raises(FileNotFoundError):
        replace_with_retry(tmp_path / "absent.tmp", tmp_path / "final.json", sleep=sleeps.append)
    assert sleeps == []
def test_does_not_retry_other_os_errors(tmp_path, monkeypatch):
    source, target = pair(tmp_path)
    replace, state = flaky(10 ** 6, error=OSError("disk failure"))
    monkeypatch.setattr(os, "replace", replace)
    sleeps = []
    with pytest.raises(OSError, match="disk failure"):
        replace_with_retry(source, target, sleep=sleeps.append)
    assert state["calls"] == 1 and sleeps == []
def test_dual_manifest_write_survives_one_transient_lock(tmp_path, monkeypatch):
    replace, state = flaky(1)
    monkeypatch.setattr(os, "replace", replace)
    write_manifest(tmp_path, {"state": "running"})
    assert (tmp_path / "dual_experiment.json").read_text(encoding="utf-8").count("running") == 1
    assert state["calls"] == 2
