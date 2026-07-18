"""Turn a `ReportProfile` into beginner-friendly prose.

Two layers:
  * Heuristic (always on, offline): pattern-matches common DAX / Tableau calc
    shapes into a short English gloss, and assembles a Markdown brief.
  * Claude (optional): if `ANTHROPIC_API_KEY` is set and the `anthropic` SDK is
    installed, we send the *metadata only* (never the raw file) and ask for a
    richer narrative + better calculation explanations.
"""

from __future__ import annotations

import os
import re

from .models import Measure, ReportProfile

# --------------------------------------------------------------------------- #
# Heuristic plain-English for a single calculation
# --------------------------------------------------------------------------- #
_DAX_FUNC_GLOSS = [
    (r"\bCALCULATE\b", "recalculates a value under specific filters"),
    (r"\bSUMX?\b", "adds up"),
    (r"\bAVERAGEX?\b", "averages"),
    (r"\bCOUNTROWS?\b|\bCOUNTX?\b", "counts rows"),
    (r"\bDISTINCTCOUNT\b", "counts unique values"),
    (r"\bDIVIDE\b", "divides one value by another"),
    (r"\bSAMEPERIODLASTYEAR\b|\bDATEADD\b|\bPARALLELPERIOD\b", "compares against a prior period"),
    (r"\bTOTALYTD\b|\bDATESYTD\b", "accumulates year-to-date"),
    (r"\bRANKX\b", "ranks items"),
    (r"\bFILTER\b", "keeps only rows matching a condition"),
    (r"\bIF\b|\bSWITCH\b", "returns different results based on a condition"),
    (r"\bRELATED\b", "pulls a value from a related table"),
]

_TABLEAU_FUNC_GLOSS = [
    (r"\bSUM\b", "adds up"),
    (r"\bAVG\b", "averages"),
    (r"\bCOUNTD\b", "counts unique values"),
    (r"\bCOUNT\b", "counts"),
    (r"\bWINDOW_", "runs a running/window calculation"),
    (r"\bLOOKUP\b", "compares against another row"),
    (r"\bDATEDIFF\b", "measures time between two dates"),
    (r"\bIIF\b|\bIF\b|\bCASE\b", "returns different results based on a condition"),
    (r"\bRANK\b", "ranks items"),
    (r"\bFIXED\b|\bINCLUDE\b|\bEXCLUDE\b", "aggregates at a fixed level of detail"),
]

_ALTERYX_FUNC_GLOSS = [
    (r"\bSum\b", "adds up"),
    (r"\bAvg\b|\bAverage\b", "averages"),
    (r"\bCountDistinct\b", "counts unique values"),
    (r"\bCount\b", "counts"),
    (r"\bDateTimeDiff\b", "measures time between two dates"),
    (r"\bDateTimeAdd\b|\bDateTimeParse\b", "works with dates"),
    (r"\bContains\b|\bStartsWith\b|\bEndsWith\b|\bREGEX_Match\b", "checks the text"),
    (r"\bLeft\b|\bRight\b|\bSubstring\b|\bTrim\b|\bReplace\b|\bUppercase\b|\bLowercase\b",
     "reshapes text"),
    (r"\bToNumber\b|\bToString\b|\bToDate\b", "converts the data type"),
    (r"\bIF\b|\bIIF\b|\bSWITCH\b", "returns different results based on a condition"),
    (r"\bMin\b|\bMax\b", "takes the smallest/largest value"),
    (r"[<>]=?|!=|\bAND\b|\bOR\b", "keeps only rows matching a condition"),
]


def describe_measure(measure: Measure, source_tool: str) -> str:
    """A one-line, no-jargon gloss of what a calculation does."""
    expr = measure.expression or ""
    if not expr:
        return "No formula stored (may be auto-generated)."

    if source_tool == "Power BI":
        gloss = _DAX_FUNC_GLOSS
    elif source_tool == "Alteryx":
        gloss = _ALTERYX_FUNC_GLOSS
    else:
        gloss = _TABLEAU_FUNC_GLOSS
    verbs = [phrase for pat, phrase in gloss if re.search(pat, expr, re.IGNORECASE)]

    # Mentioned column/field names give a hint about *what* is being measured
    refs = re.findall(r"\[([^\]]{1,40})\]", expr)
    subject = refs[0] if refs else ""

    if verbs:
        action = verbs[0]
        # Combine multiple recognised operations for a fuller sentence.
        if len(verbs) > 1:
            action = f"{verbs[0]} and {verbs[1]}"
        if subject:
            return f"This {action}, based on {subject}."
        return f"This {action} the underlying data."
    if subject:
        return f"This is a custom calculation based on {subject}."
    return "A custom calculation — see the formula for details."


def annotate_measures(profile: ReportProfile) -> None:
    for m in profile.measures:
        if not m.plain_english:
            m.plain_english = describe_measure(m, profile.source_tool)


# --------------------------------------------------------------------------- #
# Heuristic Markdown brief
# --------------------------------------------------------------------------- #
def build_brief(profile: ReportProfile) -> str:
    p = profile
    lines: list[str] = []
    lines.append(f"## What is this report?")
    lines.append("")
    article = "an" if p.source_tool[:1].upper() in "AEIOU" else "a"
    lines.append(
        f"This is {article} **{p.source_tool}** {_artifact_word(p)} named **{p.file_name}**."
    )
    conf = f" (confidence: {p.domain_confidence})" if p.domain_confidence else ""
    lines.append(f"It appears to focus on **{p.domain}**{conf}.")
    lines.append("")
    lines.append(f"**Complexity:** {p.complexity_label} _(score {p.complexity_score})_")
    provenance = _provenance_line(p)
    if provenance:
        lines.append("")
        lines.append(provenance)
    lines.append("")

    is_alteryx = p.source_tool == "Alteryx"
    lines.append("### At a glance")
    lines.append("")
    if is_alteryx:
        processing = [t for t in p.tools if t.category != "Documentation"]
        lines.append(f"- **Processing tools:** {len(processing)}")
        lines.append(f"- **Inputs / outputs:** {len(p.tables)} data set(s)")
        lines.append(f"- **Calculations (formulas / filters / aggregations):** {len(p.measures)}")
        lines.append(f"- **Joins between streams:** {len(p.relationships)}")
    else:
        lines.append(f"- **Tables / data sets:** {len(p.tables)}")
        lines.append(f"- **Calculations (measures / calc fields):** {len(p.measures)}")
        lines.append(f"- **Relationships between tables:** {len(p.relationships)}")
        pages_word = _pages_word(p)
        lines.append(f"- **{pages_word}:** {len(p.pages)}")
        if p.total_visuals:
            lines.append(f"- **Charts / visuals:** {p.total_visuals}")
    if p.data_sources:
        shown = [_short_source(s) for s in p.data_sources] if is_alteryx else p.data_sources
        lines.append(f"- **{'Reads / writes' if is_alteryx else 'Connects to'}:** {', '.join(shown)}")
    if p.parameters:
        lines.append(f"- **Interactive parameters:** {', '.join(p.parameters)}")
    lines.append("")

    if is_alteryx and p.tools:
        lines.append("### What the workflow does, step by step")
        lines.append("")
        for cat, count in _tool_breakdown(p):
            lines.append(f"- **{cat}:** {count} tool(s)")
        lines.append("")

    if p.connections:
        lines.append("### Where the data comes from")
        lines.append("")
        for c in p.connections[:20]:
            lines.append(f"- {_describe_connection(c)}")
        if len(p.connections) > 20:
            lines.append(f"- …and {len(p.connections) - 20} more")
        lines.append("")

    if p.health_flags:
        lines.append("### Things a beginner should watch out for")
        lines.append("")
        for flag in p.health_flags:
            lines.append(f"- ⚠️ {flag}")
        lines.append("")

    if p.pages:
        lines.append(f"### {pages_word}")
        lines.append("")
        for pg in p.pages[:25]:
            vis = f" — {len(pg.visuals)} visual(s)" if pg.visuals else ""
            lines.append(f"- **{pg.name}** ({pg.kind}){vis}")
        if len(p.pages) > 25:
            lines.append(f"- …and {len(p.pages) - 25} more")
        lines.append("")

    return "\n".join(lines)


def _short_source(s: str) -> str:
    """Trim a raw Alteryx File value (which may be a DB connection string)."""
    base = s.partition("|||")[0]
    low = base.lower()
    if low.startswith(("odbc:", "oledb:", "oci:", "aka:")) or "dsn=" in low:
        m = re.search(r"(?:database|dsn)=([^;|]+)", base, re.IGNORECASE)
        return f"{m.group(1).strip()} (database)" if m else "database"
    tail = " (output)" if s.rstrip().endswith("(output)") else ""
    clean = base.split(" (output)")[0].replace("\\", "/").rstrip("/")
    return (clean.rsplit("/", 1)[-1] or clean) + tail


def _provenance_line(p: ReportProfile) -> str:
    """A one-liner about who made it / when / with what, when known."""
    bits: list[str] = []
    if p.author:
        bits.append(f"created by **{p.author}**")
    if p.company:
        bits.append(f"at {p.company}")
    if p.modified:
        bits.append(f"last updated {p.modified}")
    elif p.created:
        bits.append(f"created {p.created}")
    if p.tool_version:
        bits.append(f"with {p.tool_version}")
    return ("**Provenance:** " + ", ".join(bits) + ".") if bits else ""


def _describe_connection(c) -> str:
    """One-line plain-English summary of a DataConnection."""
    head = f"**{c.conn_type or 'Data source'}**"
    where = ""
    if c.server and c.database:
        where = f" — `{c.server}` / `{c.database}`"
    elif c.server:
        where = f" — `{c.server}`"
    elif c.database:
        where = f" — `{c.database}`"
    schema = f", schema `{c.schema}`" if c.schema else ""
    tables = f" · tables: {', '.join(c.tables[:6])}" if c.tables else ""
    tag = " _(output)_" if getattr(c, "direction", "input") == "output" else ""
    name = f"{c.name}: " if c.name and c.name not in (c.conn_type, "") else ""
    return f"{name}{head}{where}{schema}{tables}{tag}"


def _artifact_word(p: ReportProfile) -> str:
    if p.source_tool == "Alteryx":
        return "workflow"
    if p.file_type in (".bim", ".tmdl", ".json"):
        return "semantic model"
    if p.file_type in (".twb", ".twbx"):
        return "workbook"
    return "report"


def _tool_breakdown(p: ReportProfile) -> list[tuple[str, int]]:
    """Count Alteryx tools by palette category, most-used first."""
    counts: dict[str, int] = {}
    for t in p.tools:
        cat = t.category or "Other"
        counts[cat] = counts.get(cat, 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[1], reverse=True)


def _pages_word(p: ReportProfile) -> str:
    if p.source_tool == "Tableau":
        return "Worksheets & dashboards"
    return "Report pages"


# --------------------------------------------------------------------------- #
# Optional Claude enhancement
# --------------------------------------------------------------------------- #
def claude_available() -> bool:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def enhance_with_claude(profile: ReportProfile, model: str = "claude-opus-4-8") -> str:
    """Return a richer narrative from Claude, or raise on failure.

    Only compact metadata is sent — never the uploaded file's data.
    """
    import anthropic

    client = anthropic.Anthropic()
    summary = _metadata_digest(profile)
    if profile.source_tool == "Alteryx":
        artifact = "an Alteryx data-preparation workflow"
        prompt = (
            f"You are helping a complete beginner understand {artifact}. Using "
            "ONLY the metadata below, write a friendly explanation (Markdown) "
            "with these sections:\n"
            "1. **In plain English** - what this workflow does with data, in 2-3 sentences.\n"
            "2. **The data journey** - describe how data flows from inputs, through "
            "the key transformations, to the outputs.\n"
            "3. **The important calculations** - explain the most significant "
            "formulas / filters / aggregations in everyday language.\n"
            "4. **How to start reading it** - practical advice for a novice opening "
            "this in Alteryx Designer.\n\n"
            "Do not invent tools or fields that aren't listed. Metadata:\n\n"
            f"{summary}"
        )
    else:
        prompt = (
            "You are helping a complete beginner understand a business-intelligence "
            "report. Using ONLY the metadata below, write a friendly explanation "
            "(Markdown) with these sections:\n"
            "1. **In plain English** - what this report is for, in 2-3 sentences.\n"
            "2. **Key questions it answers** - 3-5 bullet points.\n"
            "3. **The important numbers** - explain the 5 most significant "
            "calculations in everyday language.\n"
            "4. **How to start reading it** - practical advice for a novice.\n\n"
            "Do not invent fields that aren't listed. Metadata:\n\n"
            f"{summary}"
        )
    resp = client.messages.create(
        model=model,
        max_tokens=1500,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(block.text for block in resp.content if block.type == "text")


def _metadata_digest(profile: ReportProfile) -> str:
    p = profile
    lines = [
        f"Tool: {p.source_tool}",
        f"File: {p.file_name} ({p.file_type})",
        f"Guessed domain: {p.domain}",
        f"Tables: {', '.join(t.name for t in p.tables) or 'none'}",
        "",
        "Measures / calculations:",
    ]
    for m in p.measures[:40]:
        expr = m.expression.replace("\n", " ")[:300]
        lines.append(f"- {m.name}: {expr}")
    lines.append("")
    if p.tools:
        breakdown = ", ".join(f"{cat}: {n}" for cat, n in _tool_breakdown(p))
        lines.append(f"Workflow tools ({len(p.tools)} total) — {breakdown}")
    else:
        lines.append("Pages/worksheets: " + (", ".join(pg.name for pg in p.pages) or "none"))
    if p.data_sources:
        lines.append("Data sources: " + ", ".join(p.data_sources))
    if p.connections:
        lines.append("")
        lines.append("Backend connections:")
        for c in p.connections[:20]:
            parts = [c.conn_type or "source"]
            if c.server:
                parts.append(f"server={c.server}")
            if c.database:
                parts.append(f"db={c.database}")
            if c.schema:
                parts.append(f"schema={c.schema}")
            if c.tables:
                parts.append(f"tables={'/'.join(c.tables[:6])}")
            lines.append(f"- {c.name or '(unnamed)'}: {', '.join(parts)}")
    prov = ", ".join(
        b for b in [p.author, p.company, p.modified or p.created, p.tool_version] if b
    )
    if prov:
        lines.append("")
        lines.append(f"Authored/updated: {prov}")
    return "\n".join(lines)
