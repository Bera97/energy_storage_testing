"""Sweep planning and supervised sequential execution.
Planning is hardware-free and creates no recording directories.
execute_charge_current_sweep is OUTPUT-CAPABLE through execute_live.
No automatic retry, resume, parallel execution, or supply control.
"""
from copy import deepcopy
import json
from experiments.config import _mapping, _number, validate_config
from recording.atomic_replace import replace_with_retry

def validate_charge_current_sweep(document):
    """Expand one supported sweep axis into validated scalar profiles."""
    _mapping(
        document, "config",
        required=(
            "schema_version", "experiment", "dut", "instrument",
            "acquisition", "charge", "rest", "discharge", "output", "sweep",
        ),
        optional=("execution",),
    )
    experiment = _mapping(
        document["experiment"], "experiment",
        required=("type", "name", "cycles"),
    )
    kind = experiment["type"]
    if kind not in (
        "charge_current_sweep", "cv_hold_sweep", "termination_current_factor_sweep",
        "discharge_current_sweep"
    ):
        raise ValueError("Expected a supported current, CV-hold, or termination-factor sweep.")
    is_hold = kind == "cv_hold_sweep"
    is_factor = kind == "termination_current_factor_sweep"
    is_discharge = kind == "discharge_current_sweep"
    required = (
        ("discharge_current_a", "repeats", "initial_discharge")
        if is_discharge else
        ("repeats", "initial_discharge")
        if is_hold or is_factor else
        ("charge_current_a", "repeats", "initial_discharge")
    )
    sweep = _mapping(document["sweep"], "sweep", required=required)
    if sweep["initial_discharge"] is not True:
        raise ValueError("sweep.initial_discharge must be true.")
    if is_discharge:
        values = sweep["discharge_current_a"]
        value_path = "sweep.discharge_current_a"
    elif is_hold or is_factor:
        charge = document["charge"]
        if not isinstance(charge, dict) or not isinstance(charge.get("termination"), dict):
            raise ValueError("CV hold sweep requires charge.termination.")
        termination = charge["termination"]
        if "cv_hold" in charge:
            raise ValueError("Use only charge.termination for CV hold selection.")
        if is_factor:
            if termination.get("mode") != "after_current_threshold":
                raise ValueError("Termination-factor sweep requires after_current_threshold.")
            if termination.get("current_reference") != "configured_charge_current":
                raise ValueError("Termination-factor sweep requires configured_charge_current.")
            values = termination.get("current_factor")
            value_path = "charge.termination.current_factor"
        else:
            if termination.get("mode") not in ("from_cv_entry", "after_current_threshold"):
                raise ValueError(
                    "CV hold sweep requires from_cv_entry or after_current_threshold."
                )
            values = termination.get("hold_time_s")
            value_path = "charge.termination.hold_time_s"
    else:
        values = sweep["charge_current_a"]
        value_path = "sweep.charge_current_a"
    if not isinstance(values, list) or not values:
        raise ValueError(f"{value_path} must be a nonempty list.")
    repeats = sweep["repeats"]
    if type(repeats) is not int or repeats < 1:
        raise ValueError("sweep.repeats must be a positive integer.")
    if len(values) * repeats > 1000:
        raise ValueError("A sweep may contain at most 1000 condition/repeat entries.")
    values = [
        _number(value, f"{value_path}[{index}]")
        for index, value in enumerate(values)
    ]
    if len(set(values)) != len(values):
        raise ValueError(
            "Duplicate discharging-current values; use sweep.repeats instead."
            if is_discharge else
            "Duplicate termination-current factors; use sweep.repeats instead."
            if is_factor else
            "Duplicate CV-hold durations; use sweep.repeats instead."
            if is_hold else
            "Duplicate charging-current values; use sweep.repeats instead."
        )
    base = deepcopy(document)
    del base["sweep"]
    base["experiment"]["type"] = "preconditioning"
    initial_config = validate_config(base)["config"] if is_discharge else None
    conditions = []
    for index, value in enumerate(values, 1):
        condition = deepcopy(base)
        if is_factor:
            condition["charge"]["termination"]["current_factor"] = value
        elif is_hold:
            condition["charge"]["termination"]["hold_time_s"] = value
        elif is_discharge:
            maximum = _number(
                condition["dut"]["ratings"]["maximum_continuous_discharge_current_a"],
                "dut.ratings.maximum_continuous_discharge_current_a",
            )
            if value > maximum:
                raise ValueError(
                    f"Sweep condition {index} ({value:g} A): discharge current exceeds supplied rating."
                )
            condition["discharge"]["current"] = {
                "basis": "rated_max_discharge_fraction", "factor": value / maximum,
            }
        else:
            condition["charge"]["current"] = {"current_a": value}
        try:
            validated = validate_config(condition)
        except ValueError as error:
            unit = "factor" if is_factor else "s" if is_hold else "A"
            raise ValueError(f"Sweep condition {index} ({value:g} {unit}): {error}") from error
        current = validated["resolved_currents"]["charge_current_a"]
        for repeat in range(1, repeats + 1):
            entry = {
                "condition_id": f"condition_{index:04d}_repeat_{repeat:04d}",
                "condition_index": index,
                "repeat_index": repeat,
                "charge_current_a": current,
                "config": deepcopy(validated["config"]),
            }
            if is_discharge:
                entry["discharge_current_a"] = validated["resolved_currents"]["discharge_current_a"]
            if is_hold or is_factor:
                entry.update(
                    cv_hold_time_s=condition["charge"]["termination"]["hold_time_s"],
                    cv_hold_mode=condition["charge"]["termination"]["mode"],
                )
            if is_factor:
                entry.update(
                    termination_current_factor=value,
                    termination_current_a=validated["resolved_currents"][
                        "charge_termination_current_a"
                    ],
                )
            conditions.append(entry)
    return {
        "config": deepcopy(document),
        "condition_count": len(conditions),
        "sweep_conditions": conditions,
        **({"initial_config": initial_config} if is_discharge else {}),
    }

def build_charge_current_sweep_plan(document, *, maximum_records=100000):
    """Validate every condition, monitoring setting, ceiling, and budget."""
    from experiments.run_live import execution_preview
    from experiments.settings import require_ceilings, settings_for
    validated = validate_charge_current_sweep(document)
    conditions = []
    for entry in validated["sweep_conditions"]:
        config = entry["config"]
        try:
            preview = execution_preview(config, maximum_records=maximum_records)
            settings = settings_for(config)
            require_ceilings(settings, preview)
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError(
                f"Sweep {entry['condition_id']}: {error}"
            ) from error
        conditions.append({
            **deepcopy(entry),
            "execution_settings": settings,
            "preview": preview,
        })
    initial_entry = conditions[0]
    if "initial_config" in validated:
        initial_config = validated["initial_config"]
        initial_preview = execution_preview(initial_config, maximum_records=maximum_records)
        initial_settings = settings_for(initial_config)
        require_ceilings(initial_settings, initial_preview)
        initial_entry = {
            "config": deepcopy(initial_config),
            "preview": initial_preview,
            "execution_settings": initial_settings,
        }
    initial_config = initial_entry["config"]
    initial_phases = deepcopy(
        initial_entry["preview"]["acquisition_plan"]["phases"][2:4]
    )
    initial_discharge = {
        "stage_id": "initial_discharge",
        "state": "planned",
        "phase_count": 2,
        "current_a": initial_phases[0]["current_magnitude_a"],
        "cutoff_voltage_v": initial_phases[0]["cutoff_voltage_v"],
        "maximum_duration_s": initial_phases[0]["maximum_duration_s"],
        "rest_after_s": initial_config["rest"]["after_discharge_s"],
        "phases": initial_phases,
        "phase_identity_policy": (
            "Canonical preconditioning phase identities retained; "
            "this separate stage executes only discharge and following rest."
        ),
    }

    plan = {
        "sweep_plan_schema_version": 1,
        "experiment_type": document["experiment"]["type"],
        "experiment_name": document["experiment"]["name"],
        "state": "preview",
        "execution_enabled": False,
        "execution_available": True,
        "will_connect": False,
        "will_enable_output": False,
        "parameter": (
            "sweep.discharge_current_a"
            if document["experiment"]["type"] == "discharge_current_sweep"
            else "charge.termination.current_factor"
            if document["experiment"]["type"] == "termination_current_factor_sweep"
            else "charge.termination.hold_time_s"
            if document["experiment"]["type"] == "cv_hold_sweep"
            else "charge.current.current_a"
        ),
        "unit": ("1" if document["experiment"]["type"] == "termination_current_factor_sweep"
                 else "s" if document["experiment"]["type"] == "cv_hold_sweep" else "A"),
        "ordering": (
            "initial_discharge_then_supplied_discharge_current_order_then_repeat"
            if document["experiment"]["type"] == "discharge_current_sweep"
            else "initial_discharge_then_supplied_factor_order_then_repeat"
            if document["experiment"]["type"] == "termination_current_factor_sweep"
            else "initial_discharge_then_supplied_hold_time_order_then_repeat"
            if document["experiment"]["type"] == "cv_hold_sweep"
            else "initial_discharge_then_supplied_current_order_then_repeat"
        ),
        "repeats_per_current": document["sweep"]["repeats"],
        "condition_count": len(conditions),
        "condition_phase_count": sum(
            item["preview"]["acquisition_plan"]["phase_count"]
            for item in conditions
        ),
        "initial_discharge": initial_discharge,
        **({"initial_preparation": initial_entry} if "initial_config" in validated else {}),
        "total_phase_count": 2 + sum(
            item["preview"]["acquisition_plan"]["phase_count"]
            for item in conditions
        ),
        "starting_state_policy": (
            "Initial discharge to configured cutoff, followed by configured "
            "post-discharge rest, once before the first condition. "
            "No charging condition may start unless both initial phases succeed."
        ),
        "limitations": [
            "Preview performs no execution; --execute is required. "
            "Completed sweeps can be exported with --analyze RUN_NAME.",
            "Each condition retains the configured preconditioning cycle sequence.",
            "Termination-reference rules remain unchanged; inspect the resolved "
            "termination current for every condition.",
            "Condition IDs are planned namespaces; no recording folders are created.",
            "A valid plan does not verify physical ratings, wiring, or protection.",
        ],
        "conditions": conditions,
    }
    json.dumps(plan, allow_nan=False)
    return plan
def _sweep_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
def _write_sweep_manifest(directory, document):
    """Atomic replacement; not a power-loss durability guarantee."""
    from uuid import uuid4
    text = json.dumps(document, indent=2, allow_nan=False) + "\n"
    temporary = directory / f"sweep_{uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(text)
        replace_with_retry(temporary, directory / "sweep.json")
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
def _check_sweep_stage(
    directory, configuration, initial_discharge_only, runner_report
):
    """Require consistent recordings, canonical plan, and closed session."""
    from analysis.validate_preconditioning_experiment import (
        _read_json, validate_experiment,
    )
    from experiments.preconditioning_runner import _execution_plan
    from experiments.settings import settings_for
    validation = validate_experiment(
        directory,
        phase_root=directory,
        initial_discharge_only=initial_discharge_only,
    )
    if (
        validation.get("valid") is not True
        or validation.get("state") != "completed"
    ):
        raise RuntimeError(
            "Stage recordings failed validation: "
            + "; ".join(validation.get("errors", []))
        )
    manifest = _read_json(directory / "experiment.json")
    expected_plan = _execution_plan(
        configuration,
        initial_discharge_only=initial_discharge_only,
    )
    metadata = manifest.get("metadata", {})
    if (
        manifest.get("plan") != expected_plan
        or metadata.get("configuration") != configuration
        or manifest.get("experiment_report") != runner_report
    ):
        raise RuntimeError(
            "Stage manifest, returned report, or configuration differs."
        )
    expected_serial = settings_for(configuration)["expected_serial"]
    session = manifest.get("session_outcome", {})
    for field in (
        "serial_verified", "shutdown_attempted", "shutdown_verified",
        "close_attempted", "close_succeeded",
    ):
        if session.get(field) is not True:
            raise RuntimeError(f"Stage session lacks verified {field}.")
    if (
        session.get("shutdown_error") is not None
        or session.get("close_error") is not None
        or metadata.get("expected_instrument_serial") != expected_serial
    ):
        raise RuntimeError("Stage session contains inconsistent final evidence.")
    identity = session.get("identity")
    fields = (
        [field.strip() for field in identity.split(",")]
        if isinstance(identity, str) else []
    )
    if (
        len(fields) != 4
        or fields[1].upper() != "B2902B"
        or fields[2] != expected_serial
    ):
        raise RuntimeError("Stage session identity does not match the profile.")
    return validation
def execute_charge_current_sweep(document, *, sweep_id):
    """Run initial preparation and conditions, returning (manifest, directory).
    Each stage uses execute_live's existing session and cleanup boundary.
    All conditions are planned before reserving files or connecting.
    Persisted validation and session-close checks gate the next stage.
    Existing sweep destinations are never overwritten or resumed.
    """
    from pathlib import Path
    import re
    from experiments.run_live import execute_live
    plan = build_charge_current_sweep_plan(deepcopy(document))
    if (
        not isinstance(sweep_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sweep_id) is None
    ):
        raise ValueError(
            "sweep_id must contain 1-80 ASCII letters, digits, '_' or '-'."
        )
    for condition in plan["conditions"]:
        serial = condition["execution_settings"].get("expected_serial")
        if not isinstance(serial, str) or not serial.strip():
            raise ValueError(
                f"{condition['condition_id']}: execution.expected_serial "
                "must be provided or derived from the VISA address."
            )
    directory = (
        Path(document["output"]["root_directory"]) / sweep_id
    ).resolve()
    specifications = [
        ("initial_discharge", plan.get("initial_preparation", plan["conditions"][0]), True),
        *[
            (entry["condition_id"], entry, False)
            for entry in plan["conditions"]
        ],
    ]
    stages = []
    for stage_id, condition, initial_only in specifications:
        configuration = deepcopy(condition["config"])
        configuration["output"]["root_directory"] = str(directory)
        stages.append({
            "stage_id": stage_id,
            "kind": (
                "initial_discharge" if initial_only else "condition"
            ),
            "state": "pending",
            "initial_discharge_only": initial_only,
            "condition_index": (
                None if initial_only else condition["condition_index"]
            ),
            "repeat_index": (
                None if initial_only else condition["repeat_index"]
            ),
            "charge_current_a": (
                None if initial_only else condition["charge_current_a"]
            ),
            **{
                key: condition[key]
                for key in ("cv_hold_time_s", "cv_hold_mode",
                            "termination_current_factor", "termination_current_a")
                if key in condition and (not initial_only or key not in
                    ("termination_current_factor", "termination_current_a"))
            },
            **({"discharge_current_a": condition["discharge_current_a"]}
               if not initial_only and "discharge_current_a" in condition else {}),
            "configuration": configuration,
            "execution_settings": deepcopy(condition["execution_settings"]),
            "experiment_directory": str(directory / stage_id),
            "completed_phase_count": 0,
            "validation": None,
            "error": None,
        })
    manifest = {
        "sweep_manifest_schema_version": 1,
        "sweep_id": sweep_id,
        "created_at_utc": _sweep_now(),
        "state": "running",
        "configuration": deepcopy(document),
        "plan": plan,
        "session_policy": "one_verified_closed_session_per_stage",
        "active_stage_id": None,
        "completed_stage_count": 0,
        "stages": stages,
        "error": None,
    }
    initial_text = json.dumps(manifest, indent=2, allow_nan=False) + "\n"
    directory.mkdir(parents=True, exist_ok=False)
    with (directory / "sweep.json").open("x", encoding="utf-8") as handle:
        handle.write(initial_text)
    active = None
    try:
        for stage in stages:
            active = stage
            stage["state"] = "running"
            stage["started_at_utc"] = _sweep_now()
            manifest["active_stage_id"] = stage["stage_id"]
            _write_sweep_manifest(directory, manifest)
            options = {
                "experiment_id": stage["stage_id"],
                **stage["execution_settings"],
            }
            if stage["initial_discharge_only"]:
                options["initial_discharge_only"] = True
            report, recorded_directory = execute_live(
                deepcopy(stage["configuration"]), **options
            )
            recorded_directory = Path(recorded_directory).resolve()
            if recorded_directory != directory / stage["stage_id"]:
                raise RuntimeError("Executor returned an unexpected stage path.")
            stage["validation"] = _check_sweep_stage(
                recorded_directory,
                stage["configuration"],
                stage["initial_discharge_only"],
                report,
            )
            stage["completed_phase_count"] = report["completed_phase_count"]
            stage["state"] = "completed"
            stage["finished_at_utc"] = _sweep_now()
            manifest["completed_stage_count"] += 1
            manifest["active_stage_id"] = None
            _write_sweep_manifest(directory, manifest)
            active = None
        completed_phases = sum(
            stage["completed_phase_count"] for stage in stages
        )
        if completed_phases != plan["total_phase_count"]:
            raise RuntimeError("Completed sweep phase count differs from its plan.")
        manifest["state"] = "completed"
        manifest["finished_at_utc"] = _sweep_now()
        _write_sweep_manifest(directory, manifest)
        return deepcopy(manifest), directory
    except BaseException as error:
        failure = {
            "type": type(error).__name__,
            "message": str(error),
            "notes": list(getattr(error, "__notes__", ())),
        }
        manifest["state"] = (
            "interrupted" if isinstance(error, KeyboardInterrupt) else "raised"
        )
        manifest["error"] = failure
        manifest["finished_at_utc"] = _sweep_now()
        if active is not None:
            active["state"] = "raised"
            active["error"] = failure
        for stage in stages:
            if stage["state"] == "pending":
                stage["state"] = "not_started"
        error.sweep_directory = directory
        try:
            _write_sweep_manifest(directory, manifest)
        except BaseException as recording_error:
            error.add_note(
                "Sweep failure manifest could not be saved: "
                f"{type(recording_error).__name__}: {recording_error}"
            )
        raise
def run_configured_sweep(document, *, sweep_id):
    """CLI adapter; no command parsing, retry, resume, or automatic analysis."""
    import sys
    try:
        manifest, directory = execute_charge_current_sweep(
            document, sweep_id=sweep_id
        )
        print(json.dumps({
            "state": manifest["state"],
            "sweep_directory": str(directory),
            "condition_count": manifest["plan"]["condition_count"],
            "completed_stage_count": manifest["completed_stage_count"],
            "completed_phase_count": sum(
                stage["completed_phase_count"] for stage in manifest["stages"]
            ),
        }, indent=2, allow_nan=False))
        return 0
    except BaseException as error:
        print(json.dumps({
            "state": (
                "interrupted" if isinstance(error, KeyboardInterrupt)
                else "raised"
            ),
            "error_type": type(error).__name__,
            "error_message": str(error),
            "notes": list(getattr(error, "__notes__", ())),
            "sweep_directory": (
                str(error.sweep_directory)
                if hasattr(error, "sweep_directory") else None
            ),
        }, indent=2, allow_nan=False), file=sys.stderr)
        return 130 if isinstance(error, KeyboardInterrupt) else 1
def build_dual_charge_current_sweep_plan(documents, *, maximum_records=100000):
    """Two independent sweeps in one validated shared-session dual plan."""
    from pathlib import Path
    from experiments.dual_preconditioning import build_dual_plan
    if not isinstance(documents, (list, tuple)) or len(documents) != 2:
        raise ValueError("Exactly two sweep profiles are required.")
    snapshots = deepcopy(list(documents))
    if any(
        document.get("experiment", {}).get("type") not in ('charge_current_sweep', 'cv_hold_sweep', 'termination_current_factor_sweep', 'discharge_current_sweep')
        for document in snapshots
    ):
        raise ValueError("Both profiles must be charging-current sweeps.")
    if len({document["experiment"]["type"] for document in snapshots}) != 1:
        raise ValueError("Both channels must use the same sweep experiment type.")
    sweeps = [
        build_charge_current_sweep_plan(
            document, maximum_records=maximum_records
        )
        for document in snapshots
    ]
    # Standard dual planning checks channels, resource, and distinct specimens.
    plan = build_dual_plan(
        [sweep.get("initial_preparation", sweep["conditions"][0])["config"] for sweep in sweeps],
        maximum_records=maximum_records,
    )
    roots = [
        Path(document["output"]["root_directory"]).resolve()
        for document in snapshots
    ]
    if roots[0] != roots[1]:
        raise ValueError("Use the same output root in both sweep profiles.")
    analysis_roots = [
        document["output"].get("analysis_directory")
        for document in snapshots
    ]
    if (
        (analysis_roots[0] is None) != (analysis_roots[1] is None)
        or (
            analysis_roots[0] is not None
            and Path(analysis_roots[0]).resolve()
            != Path(analysis_roots[1]).resolve()
        )
    ):
        raise ValueError("Use the same analysis directory in both sweep profiles.")
    serials = [
        sweep["conditions"][0]["execution_settings"]["expected_serial"]
        for sweep in sweeps
    ]
    if serials[0] != serials[1]:
        raise ValueError("Both sweep profiles must use the same expected serial.")
    by_channel = {
        document["instrument"]["channel"]: (document, sweep)
        for document, sweep in zip(snapshots, sweeps)
    }
    for preview in plan["channels"]:
        document, sweep = by_channel[preview["channel"]]
        phases = []
        def append_phase(phase, stage_id, condition=None):
            item = deepcopy(phase)
            item["condition_phase_index"] = item["phase_index"]
            item["phase_index"] = len(phases)
            item["sweep_stage_id"] = stage_id
            item["sweep_condition_index"] = (
                None if condition is None else condition["condition_index"]
            )
            item["sweep_repeat_index"] = (
                None if condition is None else condition["repeat_index"]
            )
            item["sweep_charge_current_a"] = (
                None if condition is None else condition["charge_current_a"]
            )
            if condition is not None and "discharge_current_a" in condition:
                item["sweep_discharge_current_a"] = condition["discharge_current_a"]
            if condition is not None and "cv_hold_time_s" in condition:
                item["sweep_cv_hold_time_s"] = condition["cv_hold_time_s"]
                item["sweep_cv_hold_mode"] = condition["cv_hold_mode"]
            if condition is not None and "termination_current_factor" in condition:
                item["sweep_termination_current_factor"] = condition["termination_current_factor"]
                item["sweep_termination_current_a"] = condition["termination_current_a"]
            phases.append(item)
        for phase in sweep["initial_discharge"]["phases"]:
            append_phase(phase, "initial_discharge")
        for condition in sweep["conditions"]:
            for phase in condition["preview"]["acquisition_plan"]["phases"]:
                append_phase(phase, condition["condition_id"], condition)
        preview["sweep_plan"] = deepcopy(sweep)
        preview["required_preflight_ceiling_a"] = max(
            [condition["preview"]["required_preflight_ceiling_a"]
             for condition in sweep["conditions"]]
            + [sweep.get("initial_preparation", sweep["conditions"][0])
               ["preview"]["required_preflight_ceiling_a"]]
        )
        preview["required_preflight_ceiling_v"] = max(
            [condition["preview"]["required_preflight_ceiling_v"]
             for condition in sweep["conditions"]]
            + [sweep.get("initial_preparation", sweep["conditions"][0])
               ["preview"]["required_preflight_ceiling_v"]]
        )
        preview["acquisition_plan"].update(
            experiment_type=document["experiment"]["type"],
            configuration=deepcopy(document),
            phase_count=len(phases),
            phases=phases,
        )
    plan.update(
        experiment_type=(
            "dual_discharge_current_sweep"
            if snapshots[0]["experiment"]["type"] == "discharge_current_sweep"
            else "dual_termination_current_factor_sweep"
            if snapshots[0]["experiment"]["type"] == "termination_current_factor_sweep"
            else "dual_cv_hold_sweep"
            if snapshots[0]["experiment"]["type"] == "cv_hold_sweep"
            else "dual_charge_current_sweep"
        ),
        live_backend_available=True,
        execution_available=True,
        initial_preparation_barrier=True,
        total_phase_count=sum(
            preview["acquisition_plan"]["phase_count"]
            for preview in plan["channels"]
        ),
        limitations=[
            "Preview performs no hardware execution.",
            "One shared session owns both channels; do not use two processes.",
            "Both initial discharge/rest sequences must complete before charging.",
            "After initial preparation, channels progress independently.",
            "Current lists, repeats, and cycle counts may differ between channels.",
            "A fault stops both channels; no automatic retry or resume.",
            "Physical wiring and the joint operating envelope require qualification.",
        ],
    )
    json.dumps(plan, allow_nan=False)
    return plan
