"""Checks shared by the charge and discharge setup modules."""
from types import SimpleNamespace
import pytest
from experiments.setup_common import (
    fail_preparation, finite_readback, require_fresh_writer, source_checks,
)
class Boom(RuntimeError):
    pass
@pytest.mark.parametrize("value", [True, "1", None, float("nan"), float("inf"), 10 ** 400])
def test_finite_readback_rejects_non_finite_values(value):
    with pytest.raises(Boom, match="voltage readback must be a finite number"):
        finite_readback(value, "voltage", Boom)
def test_finite_readback_returns_a_float():
    assert finite_readback(3, "x", Boom) == 3.0
    assert isinstance(finite_readback(3, "x", Boom), float)
def writer(**changes):
    return SimpleNamespace(**{"closed": False, "failed": False, "records_flushed": 0, **changes})
def test_fresh_writer_is_accepted():
    require_fresh_writer(writer())
@pytest.mark.parametrize("changes,message", [
    ({"closed": True}, "must be open"),
    ({"failed": True}, "must not be failed"),
    ({"records_flushed": 1}, "must be fresh"),
    ({"records_flushed": True}, "must be fresh"),
])
def test_unusable_writers_are_refused(changes, message):
    with pytest.raises(ValueError, match=message):
        require_fresh_writer(writer(**changes))
class Channel:
    def __init__(self, number, state):
        self.channel = number
        self._state = state
    def get_output_state(self):
        return self._state
class FakeSmu:
    def __init__(self, states, reply="DC", fail_shutdown=False):
        self.chan1, self.chan2 = Channel(1, states[0]), Channel(2, states[1])
        self.reply = reply
        self.fail_shutdown = fail_shutdown
        self.error_polls = 0
        self.shutdowns = 0
    def check_errors(self):
        self.error_polls += 1
    def _query(self, command):
        return self.reply
    def shutdown(self):
        self.shutdowns += 1
        if self.fail_shutdown:
            raise OSError("no close")
def test_source_checks_pass_and_poll_instrument_errors():
    smu = FakeSmu((False, False), reply="dc ")
    checked, require_outputs_off, require_text = source_checks(smu, Boom)
    require_outputs_off()
    require_text(":SOUR1:FUNC:SHAP?", "DC")
    assert checked(lambda value: value + 1, 1) == 2
    assert smu.error_polls == 4
def test_source_checks_refuse_an_output_that_is_not_off():
    _, require_outputs_off, _ = source_checks(FakeSmu((False, None)), Boom)
    with pytest.raises(Boom, match="Channel 2 must explicitly report output OFF"):
        require_outputs_off()
def test_source_checks_refuse_an_unexpected_text_reply():
    _, _, require_text = source_checks(FakeSmu((False, False), reply="AC"), Boom)
    with pytest.raises(Boom, match="expected 'DC', received 'AC'"):
        require_text(":SOUR1:FUNC:SHAP?", "DC")
def test_fail_preparation_records_verified_shutdown_and_report():
    smu = FakeSmu((False, False))
    evidence = {"state": "preparing", "error": None, "cleanup_error": None, "shutdown_verified": None}
    error = ValueError("bad")
    fail_preparation(smu, evidence, error, "Charge")
    assert smu.shutdowns == 1
    assert evidence["state"] == "raised" and evidence["shutdown_verified"] is True
    assert evidence["error"] == {"type": "ValueError", "message": "bad"}
    assert error.charge_preparation_report == evidence
    assert error.charge_preparation_report is not evidence
def test_fail_preparation_notes_a_failed_shutdown():
    smu = FakeSmu((False, False), fail_shutdown=True)
    evidence = {"state": "preparing", "error": None, "cleanup_error": None, "shutdown_verified": None}
    error = ValueError("bad")
    fail_preparation(smu, evidence, error, "Discharge")
    assert evidence["shutdown_verified"] is False
    assert evidence["cleanup_error"] == {"type": "OSError", "message": "no close"}
    assert any("Discharge preparation cleanup could not verify shutdown" in note for note in error.__notes__)
    assert error.discharge_preparation_report == evidence
def test_both_setup_modules_use_the_shared_helpers():
    import experiments.charge_setup as charge
    import experiments.discharge_setup as discharge
    assert charge._require_fresh_writer is discharge._require_fresh_writer is require_fresh_writer
