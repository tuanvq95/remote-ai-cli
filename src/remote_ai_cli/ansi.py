"""ANSI stripping for terminal output (M10).

Provider streams (claude stream-json, PTY fallback) may contain ANSI escape
sequences. Google Sheets cells render them as garbage, so the agent strips
them before persisting events. Stripping is lossy by design — the sidebar
(M09) shows plain text; styling info is not part of the protocol.
"""

from __future__ import annotations

import re

# CSI sequences (colors, cursor movement, erase...), OSC sequences (titles,
# hyperlinks) and other 2-byte escapes.
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
_OTHER_RE = re.compile(r"\x1b[@-Z\\-_]")
# C0 controls except \t \n \r; plus DEL.
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and stray control chars from text."""
    if not text:
        return text
    if "\x1b" not in text and not _CTRL_RE.search(text):
        return text  # fast path: overwhelming majority of chunks
    text = _OSC_RE.sub("", text)
    text = _CSI_RE.sub("", text)
    text = _OTHER_RE.sub("", text)
    return _CTRL_RE.sub("", text)
