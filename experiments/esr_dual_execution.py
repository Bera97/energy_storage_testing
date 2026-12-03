"""Supervised two-channel ESR execution for ``python -m smu``.
Experimental: every result keeps hardware_qualified false. The channels run one after the other,
channel 1 first, in one shared instrument session; a failure stops the batch and channel 2 is not
started. Importing this module never connects to hardware.
"""
import json
from pathlib import Path
import sys
import time
from experiments import esr_execution
MANIFEST = "esr_dual.json"
MARKER = "ESR_DUAL_COMPLETE"
class SharedSession:
    """One instrument session lent to successive single-channel runs; the owner closes it."""
    def __init__(self, smu):
        self._smu = smu
        self._connected = False
    def connect(self):
        if not self._connected:
            self._smu.connect()
            self._connected = True
        return self
    def close(self):
        """Called by each single-channel run; the session stays open until release()."""
    def release(self):
        self._smu.close()
    def __getattr__(self, name):
        return getattr(self._smu, name)
def _write(path, document):
    path.write_text(json.dumps(document, indent=2, allow_nan=False, default=str), encoding="utf-8")
def run_configured_dual_esr(documents, run_name, *, smu_factory=None, clock=time.monotonic, sleep=time.sleep):
    """Run one recorded two-channel ESR test. Returns a process status."""
    destination = None
    try:
        if not isinstance(run_name, str) or esr_execution._RUN_NAME.fullmatch(run_name) is None:
            raise ValueError("Run name requires 1-80 ASCII letters, digits, underscores or hyphens.")
        from experiments.esr_planning import build_dual_esr_plan, validate_dual_esr
        from experiments.esr_runner import run_execute
        ordered = validate_dual_esr(documents)
        plans = build_dual_esr_plan(ordered)["channels"]
        root = Path(plans[0]["run_root"]).absolute()
        destination = root / run_name
        if any(p.is_symlink() for p in (root, *root.parents)) or ".." in root.parts:
            raise ValueError("Recording root must not contain symlinks or parent traversal.")
        if destination.exists():
            raise ValueError("Run destination already exists; no retry, resume or overwrite.")
        print(f"Dual ESR run starting in {destination}. Ctrl+C stops the run; "
              "outputs of both channels are shut down on every exit.", file=sys.stderr)
        destination.mkdir(parents=True, exist_ok=False)
        manifest = {
            "esr_dual_schema_version": 1, "state": "running", "run_name": run_name,
            "execution_order": "channel 1, then channel 2, one shared session",
            "channels": [{"channel": plan["channel"], "specimen_id": document["dut"]["specimen_id"],
                          "directory": f"channel_{plan['channel']}", "state": "not_started"}
                         for plan, document in zip(plans, ordered)],
            "error": None, "hardware_qualified": False,
        }
        _write(destination / MANIFEST, manifest)
        factory = smu_factory or esr_execution.default_factory
        shared = None
        primary = None
        try:
            shared = SharedSession(factory(plans[0]["resource"]))
            for entry, document, plan in zip(manifest["channels"], ordered, plans):
                entry["state"] = "running"
                _write(destination / MANIFEST, manifest)
                try:
                    run_execute(document, plan, lambda resource: shared, root=destination,
                                sleep=sleep, clock=clock, run_name=entry["directory"])
                except BaseException:
                    entry["state"] = "raised"
                    raise
                entry["state"] = "completed"
                _write(destination / MANIFEST, manifest)
        except BaseException as error:
            primary = error
        if shared is not None:
            try:
                shared.release()
            except BaseException as cleanup:
                manifest["close_error"] = f"{type(cleanup).__name__}: {cleanup}"
                if primary is None:
                    primary = cleanup
        if primary is None:
            manifest["state"] = "completed"
        else:
            manifest["state"] = "raised"
            manifest["error"] = {"type": type(primary).__name__, "message": str(primary)}
        _write(destination / MANIFEST, manifest)
        if primary is not None:
            raise primary
        (destination / MARKER).write_text("Completed two-channel ESR run.\n", encoding="utf-8")
        details = []
        for entry in manifest["channels"]:
            meta = json.loads((destination / entry["directory"] / "esr_metadata.json").read_text(encoding="utf-8"))
            details.append({**entry, "bursts_recorded": meta["bursts_recorded"],
                            "shutdown_verified": meta["shutdown_verified"]})
        print(json.dumps({
            "state": "completed",
            "directory": str(destination),
            "channels": details,
            "hardware_qualified": False,
            "execution_mode": "supervised_experimental_bench",
        }, indent=2, allow_nan=False))
        return 0
    except BaseException as error:
        if isinstance(error, SystemExit):
            raise
        print(json.dumps({
            "state": "raised", "error_type": type(error).__name__,
            "error_message": str(error), "notes": list(getattr(error, "__notes__", ())),
            "directory": None if destination is None else str(destination),
        }, indent=2), file=sys.stderr)
        return 130 if isinstance(error, KeyboardInterrupt) else 1
