"""Heuristic classification + complexity scoring for a `ReportProfile`.

This is deliberately rule-based (no model call) so it runs instantly and
offline. The optional Claude narrative layer (narrative.py) can add richer
prose on top of these signals.
"""

from __future__ import annotations

import re

from .models import ReportProfile

# Domain -> keywords we look for in table / column / measure names.
DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "Sales & Revenue": [
        "sales", "revenue", "order", "invoice", "quota", "pipeline", "opportunity",
        "deal", "discount", "margin", "gross", "net sales", "bookings",
    ],
    "Finance & Accounting": [
        "ledger", "gl", "account", "budget", "actual", "forecast", "expense",
        "cost", "profit", "ebitda", "cash", "balance", "p&l", "fiscal",
    ],
    "Marketing": [
        "campaign", "lead", "click", "impression", "conversion", "ctr", "seo",
        "channel", "email", "spend", "roas", "engagement", "funnel",
    ],
    "HR & People": [
        "employee", "headcount", "attrition", "hire", "salary", "payroll",
        "tenure", "recruit", "absence", "department", "fte",
    ],
    "Operations & Supply Chain": [
        "inventory", "stock", "warehouse", "shipment", "supplier", "logistics",
        "production", "throughput", "sku", "fulfilment", "fulfillment", "lead time",
    ],
    "Customer & Support": [
        "customer", "ticket", "support", "churn", "satisfaction", "nps", "csat",
        "retention", "case", "complaint", "service",
    ],
    "Healthcare": [
        "patient", "diagnosis", "admission", "claim", "provider", "clinical",
        "encounter", "mortality", "readmission",
    ],
    "Web & Product Analytics": [
        "session", "pageview", "user", "event", "bounce", "dau", "mau",
        "feature", "active user", "retention",
    ],
}


def classify(profile: ReportProfile) -> None:
    """Mutate the profile in place with domain + complexity + health flags."""
    _classify_domain(profile)
    _score_complexity(profile)
    _flag_health(profile)


def _corpus(profile: ReportProfile) -> str:
    parts: list[str] = []
    for t in profile.tables:
        parts.append(t.name)
        parts.extend(c.name for c in t.columns)
    parts.extend(m.name for m in profile.measures)
    parts.extend(p.name for p in profile.pages)
    parts.extend(t.annotation for t in profile.tools if t.annotation)
    parts.extend(profile.data_sources)
    return " ".join(parts).lower()


def _classify_domain(profile: ReportProfile) -> None:
    corpus = _corpus(profile)
    scores: dict[str, int] = {}
    for domain, keywords in DOMAIN_KEYWORDS.items():
        hits = sum(corpus.count(kw) for kw in keywords)
        if hits:
            scores[domain] = hits

    if not scores:
        profile.domain = "General / Mixed"
        profile.domain_confidence = "low"
        return

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_domain, top_score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0

    profile.domain = top_domain
    # Confidence: clear leader vs close second
    if top_score >= 5 and top_score >= 2 * max(runner_up, 1):
        profile.domain_confidence = "high"
    elif top_score >= 3:
        profile.domain_confidence = "medium"
    else:
        profile.domain_confidence = "low"


def _score_complexity(profile: ReportProfile) -> None:
    score = 0
    score += len(profile.tables)
    score += len(profile.measures) * 2  # measures drive most of the difficulty
    score += len(profile.relationships)
    score += profile.total_visuals
    score += len(profile.pages)
    # Each processing step in an Alteryx workflow adds to the story to follow;
    # comments and containers (Documentation) don't.
    score += sum(1 for t in profile.tools if t.category != "Documentation")
    # Long DAX/calc expressions add cognitive load
    score += sum(1 for m in profile.measures if len(m.expression) > 200)

    profile.complexity_score = score
    if score <= 15:
        profile.complexity_label = "Simple — friendly for a beginner"
    elif score <= 50:
        profile.complexity_label = "Moderate — some study needed"
    elif score <= 120:
        profile.complexity_label = "Advanced — many moving parts"
    else:
        profile.complexity_label = "Very complex — expert-level model"


def _flag_health(profile: ReportProfile) -> None:
    if profile.source_tool == "Alteryx":
        profile.health_flags = _flag_health_alteryx(profile)
        return

    flags: list[str] = []

    bidi = [r for r in profile.relationships if r.is_bidirectional]
    if bidi:
        flags.append(
            f"{len(bidi)} bi-directional relationship(s) — these can cause "
            "ambiguous or surprising filtering; double-check the numbers."
        )

    has_date = any(
        "date" in t.name.lower() or "calendar" in t.name.lower() for t in profile.tables
    )
    if profile.tables and not has_date and profile.relationships:
        flags.append(
            "No obvious Date/Calendar table — time-intelligence (YoY, MTD) may be unreliable."
        )

    if profile.tables and not profile.relationships and len(profile.tables) > 1:
        flags.append(
            f"{len(profile.tables)} tables but no relationships defined — "
            "they may not be joined, so cross-table totals could be wrong."
        )

    long_measures = [m for m in profile.measures if len(m.expression) > 400]
    if long_measures:
        flags.append(
            f"{len(long_measures)} very long calculation(s) — hard to read; "
            "ask the author to explain these first."
        )

    if not profile.measures and profile.tables:
        flags.append(
            "No measures/calculations found — this looks like raw data or a "
            "simple listing rather than an analytical report."
        )

    profile.health_flags = flags


def _flag_health_alteryx(profile: ReportProfile) -> list[str]:
    flags: list[str] = []

    kinds = [t.kind for t in profile.tools]
    if not any(k.startswith(("Output Data", "Browse")) for k in kinds):
        flags.append(
            "No Output or Browse tool — this workflow doesn't appear to save or "
            "show its results anywhere. Check whether it's finished."
        )

    # Absolute local paths make a workflow hard for someone else to run.
    local_paths = [
        s for s in profile.data_sources if _is_absolute_local(s)
    ]
    if local_paths:
        flags.append(
            f"{len(local_paths)} hard-coded local file path(s) — the workflow "
            "may fail on another machine unless those files exist at the same location."
        )

    if any(t.kind.startswith("Macro") for t in profile.tools):
        flags.append(
            "Uses one or more macros — the full logic lives in separate .yxmc "
            "files you'd need to open to understand it completely."
        )

    if not profile.measures and profile.tools:
        flags.append(
            "No formulas, filters, or aggregations found — this looks like a "
            "straight move/copy of data rather than a transformation."
        )

    processing = [t for t in profile.tools if t.category != "Documentation"]
    if len(processing) > 60:
        flags.append(
            f"{len(processing)} processing tools — a large workflow; consider "
            "asking the author which containers do the important work."
        )

    return flags


def _is_absolute_local(src: str) -> bool:
    s = src.split(" (output)")[0]
    return bool(re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith("\\\\") or s.startswith("/"))
