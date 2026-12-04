"""Single public CLI. Importing this module does not connect to hardware."""
import argparse
import json
from datetime import datetime
from importlib import import_module
from pathlib import Path
import sys
from analysis.export_experiment import export_experiment
from analysis.export_experiment import analyze_and_print
_SWEEP_TYPES = (
    "charge_current_sweep", "cv_hold_sweep",
    "termination_current_factor_sweep", "discharge_current_sweep",
)
_POWER_TYPES = ("constant_power_discharge_sweep", "profile_discharge_test")
def _analyze_single(directory, output_directory, *, phase_root=None):
    """Export and print single-run analysis without parsing arguments."""
    return analyze_and_print(
        export_experiment,
        directory,
        output_directory,
        phase_root=phase_root,
    )
def _unified_config_paths(documents, paths):
    """Return validated (document, path) pairs for one or two profiles."""
    if not 1 <= len(documents) <= 2:
        raise SystemExit(
            "Pass --config once for one channel or twice for "
            "both channels of one instrument."
        )
    return list(zip(documents, paths))
def _unified_run_name(document):
    """Build the timestamped run-folder name from output.file_name."""
    name = document["output"].get("file_name")
    if name is None:
        raise ValueError(
            "Set output.file_name in the YAML profile; the run "
            "folder becomes <timestamp>_<file_name> inside "
            "output.root_directory."
        )
    if name.startswith("REPLACE_"):
        raise ValueError(
            "Replace output.file_name with a real name for your run."
        )
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{stamp}_{name}"
def _check_run_name(run_name, message="RUN_NAME must be a single recorded run-folder name."):
    """Refuse anything that is not one plain run-folder name."""
    if (
        not isinstance(run_name, str)
        or not run_name
        or run_name in (".", "..")
        or "/" in run_name
        or chr(92) in run_name
    ):
        raise ValueError(message)
def _analysis_paths(documents, run_name, kind, directory_message):
    """Validate RUN_NAME and the output folders; return (source, destination)."""
    _check_run_name(run_name)
    if any("analysis_directory" not in doc["output"] for doc in documents):
        raise ValueError(directory_message)
    source = Path(documents[0]["output"]["root_directory"]) / run_name
    destination = Path(documents[0]["output"]["analysis_directory"]) / run_name
    if not source.is_dir():
        raise ValueError(
            f"No recorded {kind} run named {run_name!r} inside {source.parent.resolve()}."
        )
    return source, destination
def _report_analysis(label, run, succeeded=lambda result: result["valid"]):
    """Run an offline analysis, print its JSON result and return a process status."""
    try:
        result = run()
    except (OSError, ValueError, RuntimeError) as error:
        print(f"{label} analysis failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if succeeded(result) else 1
def _run_modes(parsed, run_name_document, preview, execute, analyze):
    """Shared preview / execute / analyze flow for every experiment family."""
    if parsed.execute:
        run_name = _unified_run_name(run_name_document)
        status = execute(run_name)
        if status != 0:
            if parsed.analyze is not None:
                print("Run did not complete; analysis skipped.", file=sys.stderr)
            return status
        if parsed.analyze is not None:
            return analyze(run_name)
        return 0
    if parsed.analyze is not None:
        return analyze(parsed.analyze)
    return preview()
def _unified_analyze(document, run_name):
    """Analyze one recorded run; folder names come from YAML only."""
    _check_run_name(run_name, "RUN_NAME must be a single run-folder name.")
    output = document["output"]
    if "analysis_directory" not in output:
        raise ValueError(
            "Set output.analysis_directory in the YAML profile "
            "to use --analyze."
        )
    root = Path(output["root_directory"])
    source = root / run_name
    if not source.is_dir():
        raise ValueError(
            f"No recorded run named {run_name!r} inside "
            f"{root.resolve()}."
        )
    destination = Path(output["analysis_directory"]) / run_name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if (source / "sweep.json").is_file():
        return import_module("analysis.export_experiment").analyze_sweep(
            str(source), str(destination)
        )
    if (source / "dual_experiment.json").is_file():
        if document["experiment"]["type"] in _SWEEP_TYPES:
            return import_module(
                "analysis.dual_experiment"
            ).analyze_dual_sweep(str(source), str(destination))
        return import_module(
            "analysis.dual_experiment"
        ).analyze_run(str(source), str(destination))
    if (source / "experiment.json").is_file():
        return _analyze_single(str(source), str(destination))
    raise ValueError(
        f"{source.resolve()} contains no experiment manifest; "
        "pass the folder name of a recorded single run or dual "
        "batch inside output.root_directory."
    )
def _unified_power_analyze(documents, run_name):
    """Offline single/dual CP analysis; never opens an instrument."""
    source, destination = _analysis_paths(
        documents, run_name, "CP", "Set output.analysis_directory in every CP profile."
    )
    def run():
        if len(documents) == 2:
            return import_module("analysis.export_shared_power").export_shared_power_analysis(
                source, destination, expected_documents=documents
            )
        contract = import_module("experiments.power_sweep_contract")
        stored = contract.read_json(source / "power_sweep.json")
        contract.same(stored["configuration"], documents[0], "CLI profile differs from recorded single CP profile.")
        checked = import_module("analysis.power_sweep").validate_power_sweep(source)
        if checked["valid"] is not True:
            raise ValueError("Single CP replay failed: " + "; ".join(checked["errors"]))
        destination.parent.mkdir(parents=True, exist_ok=True)
        return import_module("analysis.export_power_sweep").export_power_sweep_analysis(source, destination)
    return _report_analysis("CP", run, succeeded=lambda result: True)
def _unified_esr_analyze(document, run_name):
    """Offline ESR analysis; never opens an instrument."""
    source, destination = _analysis_paths(
        [document], run_name, "ESR",
        "Set output.analysis_directory in the ESR profile to use --analyze.",
    )
    return _report_analysis("ESR", lambda: import_module("analysis.esr_analysis").analyze_esr_run(
        source, destination, expected_document=document
    ))
def _unified_dual_esr_analyze(documents, run_name):
    """Offline analysis of a two-channel ESR run; never opens an instrument."""
    source, destination = _analysis_paths(
        documents, run_name, "dual ESR",
        "Set output.analysis_directory in both ESR profiles to use --analyze.",
    )
    return _report_analysis("ESR", lambda: import_module("analysis.esr_analysis").analyze_dual_esr_run(
        source, destination, expected_documents=documents
    ))
def _unified_esr_dual(parsed, documents):
    """Preview, execute and analyze two ESR profiles (channel 1 and channel 2)."""
    planning = import_module("experiments.esr_planning")
    ordered = planning.validate_dual_esr(documents)
    if parsed.execute and parsed.analyze is not None and any(
            "analysis_directory" not in doc["output"] for doc in ordered):
        raise ValueError("Set output.analysis_directory in both ESR profiles to use --analyze.")
    def preview():
        print(json.dumps(planning.build_dual_esr_plan(ordered), indent=2, allow_nan=False))
        return 0
    def execute(run_name):
        return import_module("experiments.esr_dual_execution").run_configured_dual_esr(ordered, run_name)
    return _run_modes(parsed, ordered[0], preview, execute,
                      lambda name: _unified_dual_esr_analyze(ordered, name))
def _unified_leakage_analyze(document, run_name):
    """Offline leakage analysis; never opens an instrument."""
    source, destination = _analysis_paths(
        [document], run_name, "leakage",
        "Set output.analysis_directory in the leakage profile to use --analyze.",
    )
    return _report_analysis("Leakage", lambda: import_module("analysis.leakage_analysis").analyze_leakage_run(
        source, destination, expected_document=document
    ))
def _unified_dual_leakage_analyze(documents, run_name):
    """Offline analysis of a two-channel leakage run; never opens an instrument."""
    _check_run_name(run_name)
    ordered = sorted(documents, key=lambda doc: doc["instrument"]["channel"])
    source, destination = _analysis_paths(
        ordered, run_name, "dual leakage",
        "Set output.analysis_directory in both leakage profiles to use --analyze.",
    )
    analyze = import_module("analysis.leakage_analysis").analyze_leakage_run
    def run():
        results = {}
        for doc in ordered:
            channel = doc["instrument"]["channel"]
            results[f"channel_{channel}"] = analyze(
                source / f"channel_{channel}", destination / f"channel_{channel}",
                expected_document=doc)
        return results
    return _report_analysis("Leakage", run,
                            succeeded=lambda results: all(item["valid"] for item in results.values()))
def _unified_dual_leakage(parsed, documents):
    """Preview, execute and analyze two leakage profiles (channel 1 and channel 2)."""
    ordered, _ = import_module("experiments.leakage_dual_runner").validate_dual_documents(documents)
    planner = import_module("experiments.leakage_planning")
    if parsed.execute:
        if parsed.analyze is not None and any(
                "analysis_directory" not in doc["output"] for doc in ordered):
            raise ValueError("Set output.analysis_directory in both leakage profiles to use --analyze.")
        for document in ordered:
            planner.build_leakage_plan(document)
    def preview():
        plans = [planner.build_leakage_plan(document) for document in ordered]
        print(json.dumps({"dual_leakage_preview_schema_version": 1, "will_connect": False,
                          "will_enable_output": False, "channels": plans}, indent=2, allow_nan=False))
        return 0
    def execute(run_name):
        return import_module(
            "experiments.leakage_dual_execution").run_configured_dual_leakage(ordered, run_name)
    return _run_modes(parsed, documents[0], preview, execute,
                      lambda name: _unified_dual_leakage_analyze(ordered, name))
def _leakage_main(parsed, documents):
    if not all(doc["experiment"]["type"] == "leakage_current_test" for doc in documents):
        raise ValueError("Do not mix leakage-current profiles with other experiment types.")
    if len(documents) == 2:
        return _unified_dual_leakage(parsed, documents)
    document = documents[0]
    def plan():
        return import_module("experiments.leakage_planning").build_leakage_plan(document)
    def preview():
        print(json.dumps(plan(), indent=2, allow_nan=False))
        return 0
    def execute(run_name):
        return import_module("experiments.leakage_execution").run_configured_leakage(document, run_name)
    if parsed.execute:
        if parsed.analyze is not None and "analysis_directory" not in document["output"]:
            raise ValueError("Set output.analysis_directory in the leakage profile to use --analyze.")
        plan()
    return _run_modes(parsed, document, preview, execute,
                      lambda name: _unified_leakage_analyze(document, name))
def _esr_main(parsed, documents):
    if len(documents) == 2:
        return _unified_esr_dual(parsed, documents)
    document = documents[0]

    if parsed.execute and parsed.analyze is not None and "analysis_directory" not in document["output"]:
        raise ValueError("Set output.analysis_directory in the ESR profile to use --analyze.")
    def preview():
        print(json.dumps(
            import_module("experiments.esr_planning").build_esr_plan(document),
            indent=2, allow_nan=False,
        ))
        return 0
    def execute(run_name):
        return import_module("experiments.esr_execution").run_configured_esr(document, run_name)
    return _run_modes(parsed, document, preview, execute,
                      lambda name: _unified_esr_analyze(document, name))
def _power_main(parsed, documents):
    if len({doc["experiment"]["type"] for doc in documents}) != 1:
        raise ValueError("Use one or two constant-power profiles; do not mix experiment types.")
    if parsed.execute and parsed.analyze is not None and any(
            "analysis_directory" not in doc["output"] for doc in documents):
        raise ValueError("Set output.analysis_directory in every CP profile to use --analyze.")
    planner = import_module("experiments.power_planning")
    single_channel = len(documents) == 1
    plan = (
        planner.build_constant_power_sweep_plan(documents[0])
        if single_channel else
        planner.build_dual_constant_power_sweep_plan(documents)
    )
    def preview():
        for item in (plan, *plan.get("channels", [])):
            item["offline_analysis_available"] = True
            item["execution_available"] = True
            item["limitations"] = [
                (
                    "Supervised experimental single-channel execution via --execute; "
                    "physical qualification is not established."
                    if single_channel else
                    "Supervised experimental dual-channel execution via --execute; "
                    "native acquisition and joint timing are not qualified; use --analyze afterwards."
                ),
                "Offline --analyze replays recorded evidence; it does not qualify physical hardware.",
                "Preview does not connect or enable outputs.",
            ]
        print(json.dumps(plan, indent=2, allow_nan=False))
        return 0
    def execute(run_name):
        if single_channel:
            return import_module("experiments.power_execution").run_configured_power_sweep(
                documents[0], run_name)
        return import_module("experiments.power_dual_execution").run_configured_dual_power_sweep(
            documents, run_name)
    return _run_modes(parsed, documents[0], preview, execute,
                      lambda name: _unified_power_analyze(documents, name))
def _sweep_main(parsed, documents):
    dual = len(documents) == 2
    if dual:
        if any(doc["experiment"]["type"] not in _SWEEP_TYPES for doc in documents):
            raise ValueError("Use two sweep profiles or two preconditioning profiles.")
        missing = any("analysis_directory" not in doc["output"] for doc in documents)
        message = "Set output.analysis_directory in both profiles."
    else:
        missing = "analysis_directory" not in documents[0]["output"]
        message = "Set output.analysis_directory in the YAML profile to use --analyze."
    if parsed.analyze is not None and missing:
        raise ValueError(message)
    planner = import_module("experiments.sweeps")
    if dual:
        plan = planner.build_dual_charge_current_sweep_plan(documents)
        def build():
            return plan
        def execute(run_name):
            return import_module("experiments.dual_live").run_configured(
                documents, execute_requested=True, batch_id=run_name)
    else:
        def build():
            return planner.build_charge_current_sweep_plan(documents[0])
        def execute(run_name):
            return planner.run_configured_sweep(documents[0], sweep_id=run_name)
    def preview():
        print(json.dumps(build(), indent=2, allow_nan=False))
        return 0
    return _run_modes(parsed, documents[0], preview, execute,
                      lambda name: _unified_analyze(documents[0], name))
def _preconditioning_main(parsed, documents):
    dual = len(documents) == 2
    def preview():
        if dual:
            return import_module("experiments.dual_preconditioning").preview_configured(documents)
        return import_module("experiments.run_live").run_configured(documents[0])
    def execute(run_name):
        if dual:
            return import_module("experiments.dual_live").run_configured(
                documents, execute_requested=True, batch_id=run_name)
        return import_module("experiments.run_live").run_configured(
            documents[0], execute=True, experiment_id=run_name)
    return _run_modes(parsed, documents[0], preview, execute,
                      lambda name: _unified_analyze(documents[0], name))
_FAMILIES = (
    (("leakage_current_test",), _leakage_main),
    (("esr_current_step_test",), _esr_main),
    (_POWER_TYPES, _power_main),
    (_SWEEP_TYPES, _sweep_main),
)
def _unified_main(arguments):
    parser = argparse.ArgumentParser(
        prog="python -m smu",
        description=(
            "One-command experiment interface: preview, execute, "
            "and analyze from one YAML profile. One --config runs "
            "one channel; two --config arguments run both channels "
            "of one instrument. Without mode flags, preview only."
        ),
        epilog=(
            "--execute is the explicit instruction to run hardware. "
            "--execute --analyze analyzes the run when it is over."
        ),
    )
    parser.add_argument(
        "--config",
        action="append",
        required=True,
        help="YAML profile; pass twice for dual channel",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Validate and print the plan; no hardware (default)",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Run the configured experiment on hardware",
    )
    parser.add_argument(
        "--analyze",
        nargs="?",
        const="",
        default=None,
        metavar="RUN_NAME",
        help=(
            "Analyze a recorded run. With --execute, analyze the "
            "run just recorded; without --execute, RUN_NAME is the "
            "folder inside output.root_directory"
        ),
    )
    parsed = parser.parse_args(arguments)
    if parsed.preview and parsed.execute:
        parser.error("--preview and --execute are exclusive.")
    if parsed.preview and parsed.analyze is not None:
        parser.error("--preview cannot be combined with --analyze.")
    if parsed.execute and parsed.analyze not in (None, ""):
        parser.error(
            "--execute --analyze does not take a run name; the "
            "run just recorded is analyzed."
        )
    if parsed.analyze is not None and parsed.analyze == "" and not parsed.execute:
        parser.error(
            "--analyze without --execute requires the run folder "
            "name inside output.root_directory."
        )
    config_loader = import_module("experiments.config")
    documents = []
    paths = []
    for path in parsed.config:
        documents.append(config_loader.load_config(path)["config"])
        paths.append(path)
    try:
        _unified_config_paths(documents, paths)
        types = {doc["experiment"]["type"] for doc in documents}
        for family_types, handler in _FAMILIES:
            if types & set(family_types):
                return handler(parsed, documents)
        return _preconditioning_main(parsed, documents)
    except ValueError as error:
        print(f"Command failed: {error}", file=sys.stderr)
        return 1
def main(argv=None):
    """Run the public preview/execute/analyze flag interface."""
    arguments = list(
        sys.argv[1:] if argv is None else argv
    )
    if not arguments:
        print(
            "usage: python -m smu --config PROFILE "
            "[--preview | --execute [--analyze] | "
            "--analyze RUN_NAME]",
            file=sys.stderr,
        )
        return 2
    try:
        return _unified_main(arguments)
    except SystemExit as error:
        if error.code == 0:
            return 0
        raise
if __name__ == "__main__":
    raise SystemExit(main())
