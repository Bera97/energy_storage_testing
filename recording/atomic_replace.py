"""Atomic file replacement that tolerates short-lived Windows file locks.
Importing this module never touches hardware.
"""
from pathlib import Path
import time
ATTEMPTS = 6
DELAY_S = 0.05
def replace_with_retry(source, target, *, attempts=ATTEMPTS, delay_s=DELAY_S, sleep=time.sleep):
    """Rename source over target, retrying briefly on PermissionError.
    On Windows, antivirus, indexing or backup tools can hold a file for a moment
    and make the rename fail. The rename itself is atomic, so a retry never leaves
    a partly written target. The last PermissionError is raised unchanged if every
    attempt fails; every other error is raised at once.
    """
    for attempt in range(attempts):
        try:
            Path(source).replace(target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            sleep(delay_s * (attempt + 1))
