"""Load deployment settings from the active azd environment (``azd env get-values``) into os.environ.

Explicit environment variables always win, so the console, scripts and evals work with azd or without it.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess


def load(cwd: str | None = None) -> dict[str, str]:
    values: dict[str, str] = {}
    azd = shutil.which("azd")
    if azd:
        try:
            out = subprocess.run([azd, "env", "get-values"], cwd=cwd, capture_output=True, text=True, timeout=30)
            if out.returncode == 0:
                for line in out.stdout.splitlines():
                    if "=" in line and not line.lstrip().startswith("#"):
                        k, v = line.split("=", 1)
                        values[k.strip()] = (shlex.split(v)[0] if v.strip() else "")
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    for k, v in values.items():
        os.environ.setdefault(k, v)
    return values
