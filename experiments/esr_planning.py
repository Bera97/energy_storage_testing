"""ESR current-step test planning only: validation, burst schedule, drift prediction and preview.
One channel is held at each bias current while the SMU transient system outputs a short
current step and samples V, I and time with the same timer. Resistance is extracted at
fixed times after the step. This module has no execution, recording or connection API.
"""
from copy import deepcopy
import json
import math
from pathlib import Path
from experiments.settings import settings_for
KIND = "esr_current_step_test"
SCHEMA = 1
MAX_POINTS = 100000
MAXIMUM_REPEATS = 50
MAXIMUM_LIST = 20
DEFAULT_FIT_REF_S = (0.01, 0.1, 1.0, 2.0, 5.0, 8.0)
DEFAULT_HOLD_C_F = 40.0
DEFAULT_CYCLE_C_F = 70.0
REQUIRED = ("bias_a", "step_a", "repeats", "sample_us", "pre_ms", "pulse_ms",
            "post_ms", "hold_s", "recover_s", "ref_ms")
OPTIONAL = ("max_current_a", "aperture_fraction", "margin_v", "window_v", "fit_ref_s",
            "drift_hold_c_f", "drift_cycle_c_f")
def predicted_shifts(sequence, hold_s, repeats, recover_s, edge_s, pulse_s, hold_c, cycle_c):
    """Cumulative terminal-voltage shift at the end of each bias group.
    hold_c: effective capacitance for the first bias hold; cycle_c: net capacitance per
    burst cycle (includes relaxation during the step). Both are well below the nominal
    value near 3.0-3.5 V (measured about 35-45 F and 70 F on the 80 F pair).
    """
    shift = 0.0
    out = []
    for item in sequence:
        i0 = item["bias_a"]
        shift += i0 * hold_s / hold_c
        for _ in range(repeats):
            for target in item["targets_a"]:
                shift += (i0 * (recover_s + edge_s) + target * pulse_s) / cycle_c
        out.append(shift)
    return out
def _numbers(value, name, *, signed=False):
    from experiments.config import _number
    if not isinstance(value, list) or not 1 <= len(value) <= MAXIMUM_LIST:
        raise ValueError(f"{name} must be a list of 1 to {MAXIMUM_LIST} numbers.")
    result = []
    for index, item in enumerate(value, 1):
        label = f"{name}[{index}]"
        if signed:
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
                raise ValueError(f"{label} must be a finite number.")
            result.append(float(item))
        else:
            result.append(_number(item, label))
    return result
def _parse(document):
    from experiments.config import _mapping, _number, validate_config
    _mapping(document, "config", required=(
        "schema_version", "experiment", "dut", "instrument", "acquisition",
        "charge", "rest", "discharge", "output", "esr"), optional=("execution",))
    experiment = _mapping(document["experiment"], "experiment", required=("type", "name", "cycles"))
    if experiment["type"] != KIND:
        raise ValueError(f"Expected experiment.type={KIND}.")
    if type(experiment["cycles"]) is not int or experiment["cycles"] != 1:
        raise ValueError("experiment.cycles must be 1 for an ESR test.")
    esr = _mapping(document["esr"], "esr", required=REQUIRED, optional=OPTIONAL)
    base = deepcopy(document)
    del base["esr"]
    base["experiment"]["type"] = "preconditioning"
    config = validate_config(base)["config"]
    dut = config["dut"]
    ratings = dut["ratings"]
    execution = settings_for(config)
    capacitance = dut.get("nominal_capacitance_f")
    if capacitance is None:
        raise ValueError("dut.nominal_capacitance_f is required for an ESR test.")
    capacitance = _number(capacitance, "dut.nominal_capacitance_f")
    for key in ("expected_serial", "maximum_voltage_v", "maximum_current_a"):
        if execution.get(key) is None:
            raise ValueError(
                f"execution.{key} is required for an ESR test: "
                "set it, or use a concrete USB visa_address and DUT ratings.")
    ts = _number(esr["sample_us"], "esr.sample_us") * 1e-6
    if ts < 20e-6 - 1e-12:
        raise ValueError("esr.sample_us must be at least 20 (B2902B timer limit).")
    fraction = _number(esr.get("aperture_fraction", 0.8), "esr.aperture_fraction")
    if not 0.1 <= fraction <= 0.95:
        raise ValueError("esr.aperture_fraction must be between 0.1 and 0.95.")
    pre_ms = _number(esr["pre_ms"], "esr.pre_ms")
    pulse_ms = _number(esr["pulse_ms"], "esr.pulse_ms")
    post_ms = _number(esr["post_ms"], "esr.post_ms")
    step = _number(esr["step_a"], "esr.step_a")
    hold_s = _number(esr["hold_s"], "esr.hold_s")
    recover_s = _number(esr["recover_s"], "esr.recover_s")
    margin_v = _number(esr.get("margin_v", 0.10), "esr.margin_v")
    repeats = esr["repeats"]
    if type(repeats) is not int or not 1 <= repeats <= MAXIMUM_REPEATS:
        raise ValueError(f"esr.repeats must be an integer from 1 to {MAXIMUM_REPEATS}.")
    ref_ms = _numbers(esr["ref_ms"], "esr.ref_ms")
    fit_ref_s = _numbers(esr.get("fit_ref_s", list(DEFAULT_FIT_REF_S)), "esr.fit_ref_s")
    biases = _numbers(esr["bias_a"], "esr.bias_a", signed=True)
    hold_c = min(capacitance, _number(esr.get("drift_hold_c_f", DEFAULT_HOLD_C_F), "esr.drift_hold_c_f"))
    cycle_c = min(capacitance, _number(esr.get("drift_cycle_c_f", DEFAULT_CYCLE_C_F), "esr.drift_cycle_c_f"))
    n_pre = round(pre_ms * 1e-3 / ts)
    n_pulse = round(pulse_ms * 1e-3 / ts)
    n_post = round(post_ms * 1e-3 / ts)
    total = n_pre + n_pulse + n_post
    if n_pre < 20 or n_pulse < 20 or n_post < 5:
        raise ValueError("Burst too short: need >=20 pre, >=20 pulse and >=5 post samples.")
    if total > MAX_POINTS:
        raise ValueError(f"Burst needs {total} points; the buffer holds {MAX_POINTS}.")
    if max(ref_ms) * 1e-3 * 1.5 > pulse_ms * 1e-3 * 0.8:
        raise ValueError("esr.ref_ms values must be well inside esr.pulse_ms.")
    ceiling = min(
        _number(ratings["maximum_continuous_charge_current_a"], "dut.ratings.maximum_continuous_charge_current_a"),
        _number(ratings["maximum_continuous_discharge_current_a"], "dut.ratings.maximum_continuous_discharge_current_a"),
        _number(execution["maximum_current_a"], "execution.maximum_current_a"),
    )
    if esr.get("max_current_a") is not None:
        ceiling = min(ceiling, _number(esr["max_current_a"], "esr.max_current_a"))
    if step > ceiling:
        raise ValueError(f"esr.step_a {step} exceeds the current ceiling {ceiling} A.")
    v_min = _number(ratings["minimum_voltage_v"], "dut.ratings.minimum_voltage_v")
    v_max = min(_number(ratings["maximum_voltage_v"], "dut.ratings.maximum_voltage_v"),
                _number(execution["maximum_voltage_v"], "execution.maximum_voltage_v"))
    if v_min + margin_v >= v_max - margin_v:
        raise ValueError("esr.margin_v leaves no usable voltage window.")
    window = [v_min + margin_v, v_max - margin_v]
    if esr.get("window_v") is not None:
        window = _numbers(esr["window_v"], "esr.window_v", signed=True)
        if len(window) != 2 or window[0] >= window[1] or window[1] > v_max:
            raise ValueError("esr.window_v must be [LOW, HIGH] with LOW < HIGH <= maximum voltage.")
    sequence = []
    for bias in biases:
        if abs(bias) > ceiling + 1e-12:
            raise ValueError(f"Bias {bias} A exceeds the current ceiling {ceiling} A.")
        targets = [t for t in (bias + step, bias - step) if abs(t) <= ceiling + 1e-12]
        if not targets:
            raise ValueError(f"No step target stays inside {ceiling} A for bias {bias} A.")
        sequence.append({"bias_a": bias, "targets_a": targets})
    shifts = predicted_shifts(sequence, hold_s, repeats, recover_s, (n_pre + n_post) * ts,
                              n_pulse * ts, hold_c, cycle_c)
    return config, {
        "capacitance": capacitance, "hold_c": hold_c, "cycle_c": cycle_c, "ts": ts,
        "fraction": fraction, "n_pre": n_pre, "n_pulse": n_pulse, "n_post": n_post,
        "total": total, "step": step, "ceiling": ceiling, "hold_s": hold_s,
        "recover_s": recover_s, "repeats": repeats, "ref_ms": ref_ms, "fit_ref_s": fit_ref_s,
        "window": window, "compliance_v": v_max, "sequence": sequence, "shifts": shifts,
        "expected_serial": execution["expected_serial"],
    }
def validate_esr_test(document):
    config, parsed = _parse(document)
    return {"config": deepcopy(document), "preparation_config": config, "esr": parsed}
def build_esr_plan(document):
    config, p = _parse(document)
    output = config["output"]
    instrument = config["instrument"]
    plan = {
        "esr_probe_schema_version": SCHEMA,
        "experiment_type": KIND,
        "experiment_name": document["experiment"]["name"],
        "state": "preview",
        "will_connect": False,
        "will_enable_output": False,
        "channel": instrument["channel"],
        "resource": instrument["visa_address"],
        "expected_serial": p["expected_serial"],
        "four_wire": bool(instrument.get("four_wire", True)),
        "capacitance_f": p["capacitance"],
        "drift_hold_c_f": p["hold_c"],
        "drift_cycle_c_f": p["cycle_c"],
        "sample_interval_s": p["ts"],
        "aperture_s": p["ts"] * p["fraction"],
        "n_pre": p["n_pre"], "n_pulse": p["n_pulse"], "n_post": p["n_post"], "points": p["total"],
        "burst_duration_s": p["total"] * p["ts"],
        "step_a": p["step"], "current_ceiling_a": p["ceiling"],
        "hold_s": p["hold_s"], "recover_s": p["recover_s"], "repeats": p["repeats"],
        "ref_ms": p["ref_ms"],
        "fit_ref_s": p["fit_ref_s"],
        "voltage_window_v": p["window"],
        "compliance_v": p["compliance_v"],
        "sequence": p["sequence"],
        "predicted_cumulative_voltage_shift_v": p["shifts"],
        "bursts_total": sum(len(i["targets_a"]) for i in p["sequence"]) * p["repeats"],
        "run_root": str(Path(output["root_directory"])),
        "file_name": output.get("file_name", "esr"),
        "analysis_directory": output.get("analysis_directory"),
        "limitations": [
            "Not hardware-qualified; supervised bench use only.",
            "Preview does not connect or enable output.",
            "ESR depends on the reference time; always quote it.",
        ],
    }
    json.dumps(plan, allow_nan=False)
    return plan


def validate_dual_esr(documents):
    """Return the two ESR profiles ordered by channel after checking they can share one session."""
    if not isinstance(documents, (list, tuple)) or len(documents) != 2:
        raise ValueError("Dual ESR needs exactly two profiles.")
    for document in documents:
        experiment = document.get("experiment") if isinstance(document, dict) else None
        if not isinstance(experiment, dict) or experiment.get("type") != KIND:
            raise ValueError(f"Dual ESR needs two experiment.type={KIND} profiles.")
    ordered = sorted(documents, key=lambda document: document["instrument"]["channel"])
    if [document["instrument"]["channel"] for document in ordered] != [1, 2]:
        raise ValueError("Dual ESR needs one profile for channel 1 and one for channel 2.")
    specimens = [document["dut"]["specimen_id"] for document in ordered]
    if specimens[0] == specimens[1] or any(str(item).startswith("REPLACE") for item in specimens):
        raise ValueError("Dual ESR needs two different, non-placeholder specimen IDs.")
    first, second = ordered
    if first["instrument"]["visa_address"] != second["instrument"]["visa_address"]:
        raise ValueError("Both ESR profiles must use the same VISA resource.")
    if settings_for(first)["expected_serial"] != settings_for(second)["expected_serial"]:
        raise ValueError("Both ESR profiles must specify the same expected serial.")
    roots = [Path(document["output"]["root_directory"]).resolve() for document in ordered]
    analysis = [document["output"].get("analysis_directory") for document in ordered]
    if (roots[0] != roots[1] or (analysis[0] is None) != (analysis[1] is None)
            or (analysis[0] is not None and Path(analysis[0]).resolve() != Path(analysis[1]).resolve())):
        raise ValueError("Use the same output root and analysis directory in both ESR profiles.")
    for document in ordered:
        _parse(document)
    return ordered
def build_dual_esr_plan(documents):
    ordered = validate_dual_esr(documents)
    plans = [build_esr_plan(document) for document in ordered]
    plan = {
        "esr_probe_schema_version": SCHEMA,
        "experiment_type": KIND,
        "dual": True,
        "state": "preview",
        "will_connect": False,
        "will_enable_output": False,
        "execution_order": "channel 1, then channel 2, in one shared instrument session",
        "resource": plans[0]["resource"],
        "expected_serial": plans[0]["expected_serial"],
        "run_root": plans[0]["run_root"],
        "analysis_directory": plans[0]["analysis_directory"],
        "bursts_total": sum(item["bursts_total"] for item in plans),
        "channels": plans,
        "limitations": [
            "Not hardware-qualified; supervised bench use only.",
            "Preview does not connect or enable output.",
            "The channels run one after the other, not at the same time.",
            "A failure on channel 1 means channel 2 is not started; there is no retry or resume.",
        ],
    }
    json.dumps(plan, allow_nan=False)
    return plan
