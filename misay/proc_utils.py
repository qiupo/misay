"""Subprocess helpers that never flash console/CMD windows on Windows."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _inject_hidden_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    out = dict(kwargs)
    if sys.platform == "win32":
        out["creationflags"] = int(out.get("creationflags", 0)) | NO_WINDOW
        if "stdin" not in out:
            out["stdin"] = subprocess.DEVNULL
    return out


def run_hidden(args, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, **_inject_hidden_kwargs(kwargs))


def check_output_hidden(args, **kwargs):
    return subprocess.check_output(args, **_inject_hidden_kwargs(kwargs))


def popen_hidden(args, **kwargs) -> subprocess.Popen:
    return subprocess.Popen(args, **_inject_hidden_kwargs(kwargs))
