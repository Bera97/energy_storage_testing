"""Profile accuracy options: voltage_lead and regular_updates (both opt-in, off by default)."""
import json
import pathlib
import pytest
from experiments.constant_power import PowerSample
from experiments.profile_control import ProfileController, ProfileLimits
CONFIGS = pathlib.Path(__file__).resolve().parents[1] / "configs"
def limits(kind="power", steps=((100, 0.4),), **changes):
    values = dict(power_w=0.8, cutoff_voltage_v=3.4, minimum_voltage_v=2.19, maximum_voltage_v=3.81,
                  maximum_current_a=0.4, maximum_duration_s=3600.0, update_interval_s=1.0,
                  maximum_feedback_age_s=2.5, relative_tolerance=0.05, absolute_tolerance_w=0.005,
                  startup_grace_s=1.0, maximum_tracking_error_s=2.0, profile_kind=kind,
                  profile_steps=steps, zero_current_tolerance_a=0.002)
    values.update(changes)
    return ProfileLimits(**values)
def drive(controller, ticks, voltage, dt=1.0):
    controller.arm_zero_current_probe(now_s=0.0, outputs_verified_off=True, current_source_verified=True,
                                      zero_current_setpoint_a=0.0, maximum_probe_current_a=0.001)
    controller.confirm_zero_current_probe_enabled(now_s=0.125, output_reported_on=True)
    command, decisions, t = 0.0, [], 0.5
    for _ in range(ticks):
        probing = controller.state == "probing"
        sample = PowerSample(t, voltage(t), 0.0 if probing else command)
        method = controller.start_from_zero_current_probe if probing else controller.update
        decision = method(now_s=t + 0.25, sample=sample)
        decisions.append(decision)
        if decision.action == "stop":
            break
        if decision.action == "set_current":
            command = decision.current_setpoint_a
            controller.acknowledge_setpoint(now_s=t + 0.5, readback_current_a=command)
        t += dt
    return decisions
def falling(rate):
    return lambda t: 3.7 - rate * t
def setpoints(decisions):
    return [d.current_setpoint_a for d in decisions]
def test_flags_default_off_validate_and_round_trip():
    plain = limits()
    assert plain.voltage_lead is False and plain.regular_updates is False
    flagged = limits(voltage_lead=True, regular_updates=True)
    assert ProfileLimits(**json.loads(json.dumps(flagged.to_dict()))) == flagged
    for changes in (dict(voltage_lead=1), dict(regular_updates="yes")):
        with pytest.raises(ValueError):
            limits(**changes)
def test_lead_extrapolates_a_steady_falling_voltage_by_decision_lag_plus_half_an_interval():
    plain = drive(ProfileController(limits()), 4, falling(0.01))
    lead = drive(ProfileController(limits(voltage_lead=True)), 4, falling(0.01))
    assert setpoints(lead[:2]) == setpoints(plain[:2])
    v2 = 3.7 - 0.01 * 2.5
    assert plain[2].current_setpoint_a == pytest.approx(-0.4 / v2)
    assert lead[2].current_setpoint_a == pytest.approx(-0.4 / (v2 - 0.01 * 0.75))
def test_lead_is_inactive_at_step_edges_and_for_zero_steps():
    steps = ((2, 0.4), (2, 0.2), (2, 0.0))
    plain = drive(ProfileController(limits(steps=steps)), 6, falling(0.01))
    lead = drive(ProfileController(limits(steps=steps, voltage_lead=True)), 6, falling(0.01))
    assert setpoints(lead) == setpoints(plain)
def test_lead_correction_is_clamped_to_half_a_percent_of_the_voltage():
    lead = drive(ProfileController(limits(steps=((100, 0.3),), voltage_lead=True)), 3, falling(0.03))
    v2 = 3.7 - 0.03 * 2.5
    assert lead[2].current_setpoint_a == pytest.approx(-0.3 / (v2 * 0.995))
def test_default_updates_skip_decisions_that_arrive_slightly_early():
    decisions = drive(ProfileController(limits()), 8, lambda t: 3.7, dt=0.995)
    assert "hold" in [d.action for d in decisions[1:]]
def test_regular_updates_send_a_setpoint_every_interval():
    decisions = drive(ProfileController(limits(regular_updates=True)), 8, lambda t: 3.7, dt=0.995)
    assert {d.action for d in decisions} == {"set_current"}
def test_flags_do_not_change_current_profiles():
    steps = ((2, 0.1), (3, 0.0))
    plain = [d.to_dict() for d in drive(ProfileController(limits("current", steps)), 8, falling(0.01))]
    flagged = limits("current", steps, voltage_lead=True, regular_updates=True)
    assert plain == [d.to_dict() for d in drive(ProfileController(flagged), 8, falling(0.01))]
def _document(name):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load((CONFIGS / name).read_text(encoding="utf-8"))
def test_planning_passes_the_flags_through_and_rejects_non_booleans():
    from experiments.profile_planning import validate_profile_discharge_test
    plain = validate_profile_discharge_test(_document("profile_power_trial_7_8_ch1.yaml"))["profile_limits"]
    flagged = validate_profile_discharge_test(_document("profile_power_regular_7_8_ch1.yaml"))["profile_limits"]
    assert (plain["voltage_lead"], plain["regular_updates"]) == (False, False)
    assert (flagged["voltage_lead"], flagged["regular_updates"]) == (True, True)
    bad = _document("profile_power_regular_7_8_ch1.yaml")
    bad["profile_control"]["regular_updates"] = "yes"
    with pytest.raises(ValueError):
        validate_profile_discharge_test(bad)
