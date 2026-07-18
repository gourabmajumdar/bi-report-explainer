"""Decide which parser handles an uploaded file, based on extension."""

from __future__ import annotations

import os

POWERBI_EXTS = {".pbix", ".pbit", ".bim", ".tmdl", ".json"}
TABLEAU_EXTS = {".twb", ".twbx"}
ALTERYX_EXTS = {".yxmd", ".yxmc", ".yxwz"}


def detect_kind(file_name: str) -> str:
    """Return 'powerbi', 'tableau', 'alteryx', or 'unknown' for a file name."""
    ext = os.path.splitext(file_name)[1].lower()
    if ext in POWERBI_EXTS:
        return "powerbi"
    if ext in TABLEAU_EXTS:
        return "tableau"
    if ext in ALTERYX_EXTS:
        return "alteryx"
    return "unknown"


def file_ext(file_name: str) -> str:
    return os.path.splitext(file_name)[1].lower()
