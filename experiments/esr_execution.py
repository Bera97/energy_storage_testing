"""Supervised single-channel ESR execution for ``python -m smu``.
Experimental: every result keeps hardware_qualified false. Importing this module never
connects to hardware; the instrument is opened only inside run_configured_esr, which the
public CLI calls for --execute.
"""
import json
from pathlib import Path
import re
import sys
import time
_RUN_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")
def default_factory(resource):
    from drivers.keysight_b2902b import KeysightB2902B
    return KeysightB2902B(resource)
def run_configured_esr(document, run_name, *, smu_factory=None, clock=time.monotonic, sleep=time.sleep):
    """Run one recorded ESR test. Returns a process status."""
    destination = None
    try:
        if not isinstance(run_name, str) or _RUN_NAME.fullmatch(run_name) is None:
            raise ValueError("Run name requires 1-80 ASCII letters, digits, underscores or hyphens.")
        from experiments.esr_planning import build_esr_plan
        from experiments.esr_runner import run_execute
        plan = build_esr_plan(document)
        root = Path(plan["run_root"]).absolute()
        destination = root / run_name
        if any(p.is_symlink() for p in (root, *root.parents)) or ".." in root.parts:
            raise ValueError("Recording root must not contain symlinks or parent traversal.")
        if destination.exists():
            raise ValueError("Run destination already exists; no retry, resume or overwrite.")
        print(f"ESR run starting in {destination}. Ctrl+C stops the run; "
              "outputs are shut down on every exit.", file=sys.stderr)
        directory = run_execute(document, plan, smu_factory or default_factory, root=root,
                                sleep=sleep, clock=clock, run_name=run_name)
        meta = json.loads((directory / "esr_metadata.json").read_text(encoding="utf-8"))
        print(json.dumps({
            "state": meta["state"],
            "directory": str(directory),
            "bursts_recorded": meta["bursts_recorded"],
            "bursts_planned": plan["bursts_total"],
            "shutdown_verified": meta["shutdown_verified"],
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
