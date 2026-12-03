"""Checks shared by the outputs-off charge and discharge setup modules.
Importing this module never touches hardware.
"""
from copy import deepcopy
import math
def finite_readback(value, name, error):
    """Return a readback as a float, or raise ``error`` unless it is a finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise error(f"{name} readback must be a finite number.")
    try:
        result = float(value)
    except (ValueError, OverflowError) as cause:
        raise error(f"{name} readback must be a finite number.") from cause
    if not math.isfinite(result):
        raise error(f"{name} readback must be a finite number.")
    return result
def require_fresh_writer(writer):
    """Require an open, unfailed CSV writer that has not flushed any record."""
    if writer.closed:
        raise ValueError("CSV writer must be open.")
    if writer.failed:
        raise ValueError("CSV writer must not be failed.")
    if type(writer.records_flushed) is not int or writer.records_flushed != 0:
        raise ValueError("CSV writer must be fresh.")
def source_checks(smu, error):
    """Return (checked, require_outputs_off, require_text) bound to one instrument."""
    def checked(operation, *arguments):
        result = operation(*arguments)
        smu.check_errors()
        return result
    def require_outputs_off():
        for channel in (smu.chan1, smu.chan2):
            state = checked(channel.get_output_state)
            if state is not False:
                raise error(f"Channel {channel.channel} must explicitly report output OFF.")
    def require_text(command, expected):
        response = checked(smu._query, command)
        if response.strip().upper() != expected:
            raise error(f"{command}: expected {expected!r}, received {response!r}.")
    return checked, require_outputs_off, require_text
def fail_preparation(smu, evidence, original_error, label):
    """Record a failed preparation, attempt shutdown and attach the report.
    The caller re-raises ``original_error``; label is "Charge" or "Discharge".
    """
    evidence["state"] = "raised"
    evidence["error"] = {
        "type": type(original_error).__name__,
        "message": str(original_error),
    }
    try:
        smu.shutdown()
    except BaseException as cleanup_error:
        evidence["shutdown_verified"] = False
        evidence["cleanup_error"] = {
            "type": type(cleanup_error).__name__,
            "message": str(cleanup_error),
        }
        original_error.add_note(
            f"{label} preparation cleanup could not verify shutdown: "
            f"{type(cleanup_error).__name__}: {cleanup_error}"
        )
    else:
        evidence["shutdown_verified"] = True
    setattr(original_error, f"{label.lower()}_preparation_report", deepcopy(evidence))
