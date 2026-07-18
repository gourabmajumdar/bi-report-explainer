"""BI Report Explainer - understand a Power BI or Tableau file at a glance."""

from __future__ import annotations

from . import alteryx, classify, narrative, powerbi, tableau
from .detect import detect_kind
from .models import ReportProfile


def analyze(path: str, file_name: str) -> ReportProfile:
    """Parse a file, classify it, and attach plain-English calc descriptions.

    Does NOT call Claude — the UI decides whether to request that enhancement.
    """
    kind = detect_kind(file_name)
    if kind == "powerbi":
        profile = powerbi.parse(path, file_name)
    elif kind == "tableau":
        profile = tableau.parse(path, file_name)
    elif kind == "alteryx":
        profile = alteryx.parse(path, file_name)
    else:
        profile = ReportProfile(file_name=file_name, source_tool="Unknown", file_type="")
        profile.parser_notes.append(
            "Unrecognised file type. Supported: .pbix, .pbit, .bim, .tmdl, .json "
            "(Power BI), .twb, .twbx (Tableau), and .yxmd, .yxmc, .yxwz (Alteryx)."
        )
        return profile

    classify.classify(profile)
    narrative.annotate_measures(profile)
    return profile


__all__ = ["analyze", "ReportProfile", "classify", "narrative", "powerbi", "tableau", "alteryx"]
