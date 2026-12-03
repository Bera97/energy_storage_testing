"""Run-folder policy and failure reporting shared by the supervised execution modules.
Importing this module never touches hardware.
"""
import json
from pathlib import Path
import re
import sys
RUN_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")
def require_run_name(run_name):
    """Refuse run names that are not a single short, plain folder name."""
    if not isinstance(run_name, str) or RUN_NAME.fullmatch(run_name) is None:
        raise ValueError("Run name requires 1-80 ASCII letters, digits, underscores or hyphens.")
def check_run_destination(destination):
    """Refuse symlinked or traversing recording roots and existing run folders."""
    destination = Path(destination).absolute()
    root = destination.parent
    if any(p.is_symlink() for p in (root, *root.parents)) or ".." in root.parts:
        raise ValueError("Recording root must not contain symlinks or parent traversal.")
    if destination.exists():
        raise ValueError("Run destination already exists; no retry, resume or overwrite.")
def report_failure(error, directory, **extra):
    """Print a structured failure report to stderr; return 130 for Ctrl+C, else 1."""
    print(json.dumps({
        "state": "raised", "error_type": type(error).__name__,
        "error_message": str(error), "notes": list(getattr(error, "__notes__", ())),
        "directory": None if directory is None else str(directory), **extra,
    }, indent=2), file=sys.stderr)
    return 130 if isinstance(error, KeyboardInterrupt) else 1
