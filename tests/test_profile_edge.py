"""Edge compensation: learned first-sample shortfall at step edges (opt-in, off by default)."""
import pathlib
import pytest
from experiments.constant_power import PowerSample
from experiments.profile_control import ProfileController, ProfileLimits
CONFIGS = pathlib.Path(__file__).resolve().parents[1] / "configs"
def limits(steps=((2, 0.4), (2, 0.0)), **changes):
    values = dict(power_w=0.8, cutoff_voltage_v=3.4, minimum_voltage_v=2.19, maximum_voltage_v=3.81,
                  maximum_current_a=0.4, maximum_duration_s=3600.0, update_interval_s=1.0,
                  maximum_feedback_age_s=2.5, relative_tolerance=0.05, absolute_tolerance_w=0.005,
                  startup_grace_s=1.0, maximum_tracking_error_s=2.0, profile_kind="power",
                  profile_steps=steps, zero_current_tolerance_a=0.002)
    values.update(changes)
    return ProfileLimits(**values)
def drive_plant(controller, ticks, voc=3.7, resistance=0.2):
    controller.arm_zero_current_probe(now_s=0.0, outputs_verified_off=True, current_source_verified=True,
                                      zero_current_setpoint_a=0.0, maximum_probe_current_a=0.001)
    controller.confirm_zero_current_probe_enabled(now_s=0.125, output_reported_on=True)
    command, decisions, t = 0.0, [], 0.5
    for _ in range(ticks):
        probing = controller.state == "probing"
        current = 0.0 if probing else command
        sample = PowerSample(t, voc + resistance * current, current)
        method = controller.start_from_zero_current_probe if probing else controller.update
        decision = method(now_s=t + 0.25, sample=sample)
        decisions.append(decision)
        if decision.action == "stop":
            break
        if decision.action == "set_current":
            command = decision.current_setpoint_a
            controller.acknowledge_setpoint(now_s=t + 0.5, readback_current_a=command)
        t += 1.0
    return decisions
def test_learns_the_first_edge_and_applies_it_to_the_next_rising_edge():
    edge = drive_plant(ProfileController(limits(edge_compensation=True)), 7)
    plain = drive_plant(ProfileController(limits()), 7)
    assert edge[0].current_setpoint_a == plain[0].current_setpoint_a
    first_error, repeat_error = edge[1].power_error_w, edge[5].power_error_w
    assert first_error < -0.002
    assert abs(repeat_error) < 0.25 * abs(first_error)
    assert plain[5].power_error_w == pytest.approx(plain[1].power_error_w)
def test_learned_factor_is_clamped_to_two_percent():
    edge = drive_plant(ProfileController(limits(edge_compensation=True)), 7, resistance=1.5)
    plain = drive_plant(ProfileController(limits()), 7, resistance=1.5)
    assert edge[4].current_setpoint_a == pytest.approx(plain[4].current_setpoint_a * 1.02)
def test_a_falling_edge_does_not_borrow_a_rising_factor():
    steps = ((2, 0.4), (2, 0.2))
    edge = drive_plant(ProfileController(limits(steps, edge_compensation=True)), 4)
    plain = drive_plant(ProfileController(limits(steps)), 4)
    assert edge[2].current_setpoint_a == pytest.approx(plain[2].current_setpoint_a)
def test_flag_defaults_validates_and_planning_passes_it_through():
    assert limits().edge_compensation is False
    with pytest.raises(ValueError):
        limits(edge_compensation=1)
    yaml = pytest.importorskip("yaml")
    from experiments.profile_planning import validate_profile_discharge_test
    document = yaml.safe_load((CONFIGS / "profile_power_edge_7_8_ch1.yaml").read_text(encoding="utf-8"))
    assert validate_profile_discharge_test(document)["profile_limits"]["edge_compensation"] is True
    document["profile_control"]["edge_compensation"] = "yes"
    with pytest.raises(ValueError):
        validate_profile_discharge_test(document)
