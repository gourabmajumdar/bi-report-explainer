"""BI Report Explainer — Streamlit frontend.

Upload a Power BI (.pbix / .pbit / .bim / .tmdl / .json), Tableau
(.twb / .twbx), or Alteryx (.yxmd / .yxmc / .yxwz) file and get a
beginner-friendly explanation of what it is, what it measures or does, and
what to watch out for.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import os
import tempfile

import pandas as pd
import streamlit as st

from explainer import analyze, narrative

st.set_page_config(page_title="BI Report Explainer", page_icon="📊", layout="wide")

ACCEPTED = ["pbix", "pbit", "bim", "tmdl", "json", "twb", "twbx", "yxmd", "yxmc", "yxwz"]


def _save_upload(uploaded) -> str:
    """Persist the uploaded file to a temp path the parsers can open."""
    suffix = os.path.splitext(uploaded.name)[1]
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp.write(uploaded.getbuffer())
    tmp.close()
    return tmp.name


def _metric_row(profile) -> None:
    c1, c2, c3, c4, c5 = st.columns(5)
    if profile.source_tool == "Alteryx":
        c1.metric("Inputs / outputs", len(profile.tables))
        c2.metric("Calculations", len(profile.measures))
        c3.metric("Joins", len(profile.relationships))
        c4.metric("Tools", len(profile.tools))
        processing = sum(1 for t in profile.tools if t.category != "Documentation")
        c5.metric("Processing steps", processing)
        return
    c1.metric("Tables", len(profile.tables))
    c2.metric("Calculations", len(profile.measures))
    c3.metric("Relationships", len(profile.relationships))
    c4.metric(
        "Worksheets" if profile.source_tool == "Tableau" else "Pages",
        len(profile.pages),
    )
    c5.metric("Visuals", profile.total_visuals)


def main() -> None:
    st.title("📊 BI Report Explainer")
    st.caption(
        "Drop in a Power BI, Tableau, or Alteryx file and find out — in plain "
        "English — what kind of report or workflow it is."
    )

    with st.sidebar:
        st.header("How it works")
        st.markdown(
            "1. Upload a file\n"
            "2. We unpack the data model & layout\n"
            "3. You get a beginner-friendly brief\n\n"
            "**Supported**\n\n"
            "- Power BI: `.pbix`, `.pbit`, `.bim`, `.tmdl`, `.json`\n"
            "- Tableau: `.twb`, `.twbx`\n"
            "- Alteryx: `.yxmd`, `.yxmc`, `.yxwz`"
        )
        st.divider()
        use_claude = st.toggle(
            "Enhance with Claude",
            value=False,
            help="Sends only metadata (never your data) to Claude for a richer, "
            "novice-friendly narrative. Requires ANTHROPIC_API_KEY.",
        )
        if use_claude and not narrative.claude_available():
            st.warning(
                "Set the ANTHROPIC_API_KEY environment variable and "
                "`pip install anthropic` to enable this."
            )

    uploaded = st.file_uploader(
        "Upload a report or semantic model file",
        type=ACCEPTED,
        accept_multiple_files=False,
    )

    if uploaded is None:
        st.info("⬆️ Upload a file to begin.")
        return

    path = _save_upload(uploaded)
    try:
        with st.spinner(f"Analysing {uploaded.name}…"):
            profile = analyze(path, uploaded.name)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    if profile.source_tool == "Unknown":
        st.error(profile.parser_notes[0] if profile.parser_notes else "Could not read file.")
        return

    # ---- headline ----
    st.success(f"**{profile.source_tool}** {profile.file_type} · domain: **{profile.domain}**")
    _provenance_caption(profile)
    _metric_row(profile)

    if profile.parser_notes:
        with st.expander("⚙️ Parser notes", expanded=False):
            for note in profile.parser_notes:
                st.write("•", note)

    is_alteryx = profile.source_tool == "Alteryx"
    last_tab = "🧩 Workflow" if is_alteryx else "📄 Pages"
    rel_tab = "🔗 Joins" if is_alteryx else "🔗 Relationships"
    tabs = st.tabs(
        ["📝 Overview", "🧮 Calculations", "🗂️ Tables", rel_tab, last_tab, "🔌 Connections"]
    )

    # ---- Overview ----
    with tabs[0]:
        st.markdown(narrative.build_brief(profile))
        if use_claude and narrative.claude_available():
            with st.spinner("Asking Claude for a richer explanation…"):
                try:
                    st.divider()
                    st.markdown("## 🤖 Claude's explanation")
                    st.markdown(narrative.enhance_with_claude(profile))
                except Exception as exc:  # noqa: BLE001
                    st.error(f"Claude enhancement failed: {exc}")

    # ---- Calculations ----
    with tabs[1]:
        if not profile.measures:
            st.info("No measures or calculated fields were found in this file.")
        else:
            st.caption(f"{len(profile.measures)} calculation(s). Plain-English gloss + formula.")
            for m in profile.measures:
                with st.expander(f"🧮 {m.name}" + (f"  ·  {m.table}" if m.table else "")):
                    st.markdown(f"**In plain English:** {m.plain_english}")
                    if m.expression:
                        st.code(m.expression, language="dax" if profile.source_tool == "Power BI" else "text")

    # ---- Tables ----
    with tabs[2]:
        if not profile.tables:
            st.info("No tables were found.")
        else:
            rows = [
                {
                    "Table": t.name,
                    "Columns": t.column_count,
                    "Rows": t.row_count if t.row_count is not None else "—",
                }
                for t in profile.tables
            ]
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            for t in profile.tables:
                if t.columns:
                    with st.expander(f"🗂️ {t.name} — columns"):
                        st.dataframe(
                            pd.DataFrame(
                                [{"Column": c.name, "Type": c.data_type} for c in t.columns]
                            ),
                            use_container_width=True,
                            hide_index=True,
                        )

    # ---- Relationships / Joins ----
    with tabs[3]:
        if not profile.relationships:
            msg = (
                "No joins were found — the data streams may run independently."
                if is_alteryx
                else "No relationships were found (or none are defined)."
            )
            st.info(msg)
        else:
            if is_alteryx:
                rows = [
                    {
                        "Left stream": f"{r.from_table}[{r.from_column}]",
                        "Right stream": f"{r.to_table}[{r.to_column}]",
                        "Joined on": r.from_column or r.to_column or "—",
                    }
                    for r in profile.relationships
                ]
            else:
                rows = [
                    {
                        "From": f"{r.from_table}[{r.from_column}]",
                        "To": f"{r.to_table}[{r.to_column}]",
                        "Cardinality": r.cardinality or "—",
                        "Bi-directional": "⚠️ yes" if r.is_bidirectional else "no",
                    }
                    for r in profile.relationships
                ]
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            st.markdown(_mermaid_relationships(profile))

    # ---- Pages / Workflow ----
    with tabs[4]:
        if is_alteryx:
            _render_workflow(profile)
        elif not profile.pages:
            st.info("No pages, worksheets, or dashboards were found.")
        else:
            for pg in profile.pages:
                vis = f" — {len(pg.visuals)} visual(s)" if pg.visuals else ""
                st.markdown(f"- **{pg.name}**  _({pg.kind})_{vis}")

    # ---- Connections ----
    with tabs[5]:
        _render_connections(profile)


def _provenance_caption(profile) -> None:
    """Show author / company / dates / tool version under the headline."""
    bits = []
    if profile.author:
        who = f"👤 {profile.author}"
        if profile.company:
            who += f" · {profile.company}"
        bits.append(who)
    if profile.modified:
        bits.append(f"🕑 updated {profile.modified}")
    elif profile.created:
        bits.append(f"🕑 created {profile.created}")
    if profile.tool_version:
        bits.append(f"🛠️ {profile.tool_version}")
    if bits:
        st.caption("  |  ".join(bits))


def _render_connections(profile) -> None:
    """Backend data connections: server, database, schema, tables, query."""
    if not profile.connections:
        st.info(
            "No backend data connections were detected. The file may embed its "
            "data, use a live extract, or store connections in a way we can't read."
        )
        return

    st.caption(
        f"{len(profile.connections)} connection(s). Only connection *metadata* is "
        "shown — no credentials or data values are read."
    )
    rows = [
        {
            "Name": c.name or "—",
            "Type": c.conn_type or "—",
            "Server / host": c.server or "—",
            "Database": c.database or "—",
            "Schema": c.schema or "—",
            "Tables": ", ".join(c.tables) if c.tables else "—",
            "Direction": c.direction,
        }
        for c in profile.connections
    ]
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    queries = [c for c in profile.connections if c.query]
    if queries:
        st.markdown("#### Custom SQL / queries")
        for c in queries:
            with st.expander(f"🔎 {c.name or c.conn_type or 'Query'}"):
                st.code(c.query, language="sql")


def _render_workflow(profile) -> None:
    """Show the Alteryx tool inventory: a per-category count and a full list."""
    if not profile.tools:
        st.info("No workflow tools were found.")
        return

    st.caption(f"{len(profile.tools)} tool(s) make up this workflow.")

    by_cat: dict[str, list] = {}
    for t in profile.tools:
        by_cat.setdefault(t.category or "Other", []).append(t)

    # Palette order roughly follows the flow of data through Alteryx.
    order = ["In/Out", "Preparation", "Join", "Transform", "Macro", "Other", "Documentation"]
    for cat in sorted(by_cat, key=lambda c: (order.index(c) if c in order else 99, c)):
        tools = by_cat[cat]
        with st.expander(f"{cat} — {len(tools)} tool(s)", expanded=cat != "Documentation"):
            rows = [
                {
                    "ID": t.tool_id,
                    "Tool": t.kind,
                    "Author's note": t.annotation or "—",
                }
                for t in tools
            ]
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _mermaid_relationships(profile) -> str:
    """Render the table relationships as a Mermaid diagram code block."""
    if not profile.relationships:
        return ""
    lines = ["```mermaid", "graph LR"]
    for r in profile.relationships:
        arrow = "<-->" if r.is_bidirectional else "-->"
        a = r.from_table.replace(" ", "_") or "src"
        b = r.to_table.replace(" ", "_") or "dst"
        lines.append(f'    {a}["{r.from_table}"] {arrow} {b}["{r.to_table}"]')
    lines.append("```")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
