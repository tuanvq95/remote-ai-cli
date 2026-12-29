"""Path safety (S1-3): directory-aware containment checks.

A naive ``resolved.startswith(root)`` accepts sibling directories whose names
share a prefix (root ``C:\\work`` would accept ``C:\\work-secret``). All
whitelist checks must go through ``path_under_root``.
"""

from __future__ import annotations

import os


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(os.path.normpath(path)))


def path_under_root(path: str, root: str) -> bool:
    """True when `path` is `root` itself or inside it (directory-aware)."""
    resolved = _norm(path)
    base = _norm(root)
    if not base:
        return False
    if resolved == base:
        return True
    # A drive root already ends with the separator.
    return resolved.startswith(base.rstrip(os.sep) + os.sep)
