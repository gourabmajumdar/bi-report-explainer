"""Parse Alteryx workflows (.yxmd / .yxmc / .yxwz) into a `ReportProfile`.

An Alteryx workflow is an XML `AlteryxDocument`: a set of `<Node>` tools wired
together by `<Connection>` edges. Unlike a BI report it has no "pages" — it's a
data-prep pipeline — so we map its parts onto the shared profile like this:

  * Input / Output / Text-Input tools -> `tables` + `data_sources`
  * Formula fields, custom Filter tests, Summarize aggregations -> `measures`
  * Join tools -> `relationships` (traced back to the upstream tools they join)
  * every node -> `tools` (the workflow inventory shown in the UI)

Everything is read with the stdlib ElementTree - no third-party dependency.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET

from .models import (
    ColumnInfo,
    DataConnection,
    Measure,
    Relationship,
    ReportProfile,
    TableInfo,
    Tool,
)

# Internal Alteryx tool name (last segment of the GuiSettings Plugin) mapped to
# a friendly display name + palette category. Anything not listed falls back to
# a CamelCase-split of the internal name.
_TOOL_NAMES: dict[str, tuple[str, str]] = {
    "DbFileInput": ("Input Data", "In/Out"),
    "DbFileOutput": ("Output Data", "In/Out"),
    "TextInput": ("Text Input", "In/Out"),
    "BrowseV2": ("Browse", "In/Out"),
    "MongoDbInput": ("Input Data", "In/Out"),
    "Filter": ("Filter", "Preparation"),
    "Formula": ("Formula", "Preparation"),
    "MultiFieldFormula": ("Multi-Field Formula", "Preparation"),
    "MultiRowFormula": ("Multi-Row Formula", "Preparation"),
    "Select": ("Select", "Preparation"),
    "Sort": ("Sort", "Preparation"),
    "Sample": ("Sample", "Preparation"),
    "Unique": ("Unique", "Preparation"),
    "RandomRecords": ("Random % Sample", "Preparation"),
    "Join": ("Join", "Join"),
    "JoinMultiple": ("Join Multiple", "Join"),
    "Union": ("Union", "Join"),
    "AppendFields": ("Append Fields", "Join"),
    "FindReplace": ("Find Replace", "Join"),
    "Summarize": ("Summarize", "Transform"),
    "CrossTab": ("Cross Tab", "Transform"),
    "Transpose": ("Transpose", "Transform"),
    "RunningTotal": ("Running Total", "Transform"),
    "ToolContainer": ("Tool Container", "Documentation"),
    "TextBox": ("Comment", "Documentation"),
}

def _parse_metadata(root: ET.Element, profile: ReportProfile) -> None:
    meta = root.find("Properties/MetaInfo")
    if meta is None:
        return
    for tag, attr in (("Author", "author"), ("Company", "company")):
        el = meta.find(tag)
        if el is not None and (el.text or "").strip():
            setattr(profile, attr, el.text.strip())
    ver = root.get("yxmdVer")
    if ver:
        profile.tool_version = f"Alteryx {ver}"


def parse(path: str, file_name: str) -> ReportProfile:
    ext = os.path.splitext(file_name)[1].lower()
    profile = ReportProfile(file_name=file_name, source_tool="Alteryx", file_type=ext)

    try:
        with open(path, "rb") as fh:
            root = ET.fromstring(fh.read())
    except (OSError, ET.ParseError) as exc:
        profile.parser_notes.append(f"Could not read workbook XML: {exc}")
        return profile

    nodes = list(root.iter("Node"))
    if not nodes:
        profile.parser_notes.append("No workflow tools found in this Alteryx document.")
        return profile

    _parse_metadata(root, profile)
    labels = _build_labels(nodes)
    connections = _parse_connections(root)

    for node in nodes:
        _parse_node(node, profile)
    _parse_joins(nodes, connections, labels, profile)

    # De-duplicate data source names, preserve order.
    seen: set[str] = set()
    profile.data_sources = [s for s in profile.data_sources if not (s in seen or seen.add(s))]
    return profile


# --------------------------------------------------------------------------- #
# Node identification
# --------------------------------------------------------------------------- #
def _plugin_name(node: ET.Element) -> str:
    """Internal tool name (last dotted segment of the Plugin attribute)."""
    gui = node.find("GuiSettings")
    plugin = gui.get("Plugin", "") if gui is not None else ""
    if plugin:
        return plugin.rsplit(".", 1)[-1]
    # Macro nodes have no Plugin — they reference an external .yxmc.
    engine = node.find("EngineSettings")
    if engine is not None and engine.get("Macro"):
        return "Macro"
    return ""


def _friendly(internal: str) -> tuple[str, str]:
    if internal in _TOOL_NAMES:
        return _TOOL_NAMES[internal]
    if internal == "Macro":
        return ("Macro", "Macro")
    if not internal:
        return ("Unknown tool", "Other")
    # Split CamelCase for a readable fallback, e.g. "RecordId" -> "Record Id".
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", internal)
    return (spaced, "Other")


def _annotation(node: ET.Element) -> str:
    ann = node.find("Properties/Annotation")
    if ann is None:
        return ""
    for tag in ("Name", "DefaultAnnotationText"):
        el = ann.find(tag)
        if el is not None and el.text and el.text.strip():
            return " ".join(el.text.split())
    return ""


def _build_labels(nodes: list[ET.Element]) -> dict[str, str]:
    """Map ToolID -> a human label (annotation if present, else 'Tool <id>')."""
    labels: dict[str, str] = {}
    for node in nodes:
        tool_id = node.get("ToolID", "")
        internal = _plugin_name(node)
        name, _ = _friendly(internal)
        ann = _annotation(node)
        labels[tool_id] = ann or f"{name} (#{tool_id})"
    return labels


# --------------------------------------------------------------------------- #
# Per-node parsing
# --------------------------------------------------------------------------- #
def _parse_node(node: ET.Element, profile: ReportProfile) -> None:
    tool_id = node.get("ToolID", "")
    internal = _plugin_name(node)
    name, category = _friendly(internal)

    if internal == "Macro":
        engine = node.find("EngineSettings")
        macro = engine.get("Macro", "") if engine is not None else ""
        name = f"Macro: {os.path.basename(macro)}" if macro else "Macro"

    profile.tools.append(
        Tool(tool_id=tool_id, kind=name, category=category, annotation=_annotation(node))
    )

    config = node.find("Properties/Configuration")
    if config is None:
        return

    if internal in ("DbFileInput", "MongoDbInput"):
        _parse_input(config, profile)
    elif internal == "DbFileOutput":
        _parse_output(config, profile)
    elif internal == "TextInput":
        _parse_text_input(config, tool_id, profile)
    elif internal == "Formula":
        _parse_formula(config, tool_id, profile)
    elif internal in ("MultiFieldFormula", "MultiRowFormula"):
        _parse_formula(config, tool_id, profile)
    elif internal == "Filter":
        _parse_filter(config, tool_id, profile)
    elif internal == "Summarize":
        _parse_summarize(config, tool_id, profile)


def _parse_input(config: ET.Element, profile: ReportProfile) -> None:
    file_el = config.find("File")
    src = (file_el.text or "").strip() if file_el is not None else ""
    query_el = config.find("Query")
    query = (query_el.text or "").strip() if query_el is not None else ""
    if not src and query:
        src = query
    if src:
        profile.data_sources.append(src)
        profile.tables.append(TableInfo(name=_source_label(src)))
        profile.connections.append(_connection_from_source(src, query, "input"))


def _parse_output(config: ET.Element, profile: ReportProfile) -> None:
    file_el = config.find("File")
    dest = (file_el.text or "").strip() if file_el is not None else ""
    if dest:
        profile.data_sources.append(f"{_source_label(dest)} (output)")
        profile.connections.append(_connection_from_source(dest, "", "output"))


# --------------------------------------------------------------------------- #
# Connection details
# --------------------------------------------------------------------------- #
_ODBC_DSN_RE = re.compile(r'(?:dsn|driver)=([^;|]+)', re.IGNORECASE)
_ODBC_SERVER_RE = re.compile(r'(?:server|data source|host)=([^;|]+)', re.IGNORECASE)
_ODBC_DB_RE = re.compile(r'(?:database|initial catalog)=([^;|]+)', re.IGNORECASE)
_ALX_FROM_RE = re.compile(r'\bFROM\s+\[?(\w+)\]?\.\[?(\w+)\]?', re.IGNORECASE)

_FILE_TYPES = {
    ".csv": "CSV file",
    ".txt": "Text file",
    ".xlsx": "Excel",
    ".xls": "Excel",
    ".yxdb": "Alteryx database (.yxdb)",
    ".json": "JSON file",
    ".parquet": "Parquet file",
}


def _connection_from_source(src: str, query: str, direction: str) -> DataConnection:
    """Turn an Input/Output File value into a structured DataConnection.

    Alteryx overloads the File field: it may be a plain path, or a DB string
    like ``odbc:DSN=Warehouse;...|||SELECT * FROM dbo.Orders``.
    """
    conn_part, _, tail = src.partition("|||")
    sql = query or (tail.strip() if tail else "")
    lowered = conn_part.lower()

    conn = DataConnection(direction=direction, query=sql[:500])

    if lowered.startswith(("odbc:", "oledb:", "oci:", "aka:")) or "dsn=" in lowered:
        conn.conn_type = "ODBC / database"
        dsn = _ODBC_DSN_RE.search(conn_part)
        server = _ODBC_SERVER_RE.search(conn_part)
        db = _ODBC_DB_RE.search(conn_part)
        conn.server = (server.group(1) if server else (dsn.group(1) if dsn else "")).strip()
        conn.database = db.group(1).strip() if db else ""
        # Prefer a readable name over the raw connection string.
        conn.name = (dsn.group(1).strip() if dsn else "") or conn.database or conn.server or "Database"
    else:
        ext = os.path.splitext(conn_part)[1].lower()
        conn.conn_type = _FILE_TYPES.get(ext, "File")
        conn.name = _source_label(conn_part)

    if sql:
        schema, table = "", ""
        m = _ALX_FROM_RE.search(sql)
        if m:
            schema, table = m.group(1), m.group(2)
        else:
            m2 = re.search(r'\bFROM\s+\[?(\w+)\]?', sql, re.IGNORECASE)
            table = m2.group(1) if m2 else ""
        conn.schema = schema
        if table:
            conn.tables = [table]
    return conn


def _parse_text_input(config: ET.Element, tool_id: str, profile: ReportProfile) -> None:
    cols = [
        ColumnInfo(name=f.get("name", ""))
        for f in config.iter("Field")
        if f.get("name")
    ]
    profile.tables.append(TableInfo(name=f"Typed input (#{tool_id})", columns=cols))


def _parse_formula(config: ET.Element, tool_id: str, profile: ReportProfile) -> None:
    for f in config.iter("FormulaField"):
        expr = (f.get("expression") or "").strip()
        field = f.get("field") or "New field"
        if expr:
            profile.measures.append(Measure(name=field, expression=expr, table=f"Formula (#{tool_id})"))


def _parse_filter(config: ET.Element, tool_id: str, profile: ReportProfile) -> None:
    expr_el = config.find("Expression")
    expr = (expr_el.text or "").strip() if expr_el is not None else ""
    if expr:
        profile.measures.append(
            Measure(name=f"Filter test (#{tool_id})", expression=expr, table="Filter")
        )


def _parse_summarize(config: ET.Element, tool_id: str, profile: ReportProfile) -> None:
    for f in config.iter("SummarizeField"):
        action = f.get("action", "")
        field = f.get("field", "")
        if not action or action == "GroupBy" or not field:
            continue
        rename = f.get("rename") or f"{action}_{field}"
        profile.measures.append(
            Measure(name=rename, expression=f"{action} of [{field}]", table=f"Summarize (#{tool_id})")
        )


# --------------------------------------------------------------------------- #
# Connections + joins
# --------------------------------------------------------------------------- #
def _parse_connections(root: ET.Element) -> list[dict[str, str]]:
    conns: list[dict[str, str]] = []
    for c in root.iter("Connection"):
        origin = c.find("Origin")
        dest = c.find("Destination")
        if origin is None or dest is None:
            continue
        conns.append(
            {
                "origin_id": origin.get("ToolID", ""),
                "dest_id": dest.get("ToolID", ""),
                "dest_conn": dest.get("Connection", ""),
            }
        )
    return conns


def _parse_joins(
    nodes: list[ET.Element],
    connections: list[dict[str, str]],
    labels: dict[str, str],
    profile: ReportProfile,
) -> None:
    """Turn each Join tool into a Relationship between its two upstream tools."""
    for node in nodes:
        if _plugin_name(node) != "Join":
            continue
        join_id = node.get("ToolID", "")
        config = node.find("Properties/Configuration")

        left_field = _join_field(config, "Left")
        right_field = _join_field(config, "Right")
        left_src = _upstream(connections, join_id, "Left")
        right_src = _upstream(connections, join_id, "Right")

        profile.relationships.append(
            Relationship(
                from_table=labels.get(left_src, "Left input"),
                from_column=left_field,
                to_table=labels.get(right_src, "Right input"),
                to_column=right_field,
                cardinality="join",
            )
        )


def _join_field(config: ET.Element | None, side: str) -> str:
    if config is None:
        return ""
    for info in config.iter("JoinInfo"):
        if info.get("connection") == side:
            field = info.find("Field")
            if field is not None:
                return field.get("field", "")
    return ""


def _upstream(connections: list[dict[str, str]], tool_id: str, side: str) -> str:
    for c in connections:
        if c["dest_id"] == tool_id and c["dest_conn"] == side:
            return c["origin_id"]
    return ""


def _source_label(path: str) -> str:
    """A short, readable name for a file/DB source (drop the directory)."""
    base = os.path.basename(path.replace("\\", "/").rstrip("/"))
    return base or path
