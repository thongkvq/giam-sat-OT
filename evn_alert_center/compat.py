"""Compatibility shims for third-party packages on newer Python versions."""
from __future__ import annotations

import importlib.util
import pkgutil


def patch_python314() -> None:
    """Restore pkgutil.find_loader expected by vbuild/NiceGUI on Python 3.14."""
    if hasattr(pkgutil, "find_loader"):
        return

    def find_loader(fullname: str, path=None):
        spec = importlib.util.find_spec(fullname)
        return spec.loader if spec else None

    pkgutil.find_loader = find_loader  # type: ignore[attr-defined]
