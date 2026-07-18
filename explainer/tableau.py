"""Parse Tableau workbooks (.twb / .twbx) into a `ReportProfile`.

A .twb is an XML document. A .twbx is a ZIP that contains a .twb (plus data
extracts and images). We only need the XML, which we parse with the stdlib
ElementTree - no third-party dependency required.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile

import re

from .detect import file_ext
from .models import (
    ColumnInfo,
    DataConnection,
    Measure,
    Page,
    ReportProfile,
    TableInfo,
    Visual,
)


def parse(path: str, file_name: str) -> ReportProfile:
    ext = file_ext(file_name)
    profile = ReportProfile(file_name=file_name, source_tool="Tableau", file_type=ext)

    xml_bytes = _read_twb_xml(path, ext, profile)
    if xml_bytes is None:
        return profile

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        profile.parser_notes.append(f"Could not parse workbook XML: {exc}")
        return profile

    _parse_metadata(root, profile)
    _parse_datasources(root, profile)
    _parse_connections(root, profile)
    worksheet_names = _parse_worksheets(root, profile)
    _parse_dashboards(root, profile, worksheet_names)
    _parse_parameters(root, profile)
    return profile


# Tableau connection "class" -> friendly database/source type.
_TABLEAU_CONN_TYPES = {
    "sqlserver": "SQL Server",
    "snowflake": "Snowflake",
    "redshift": "Amazon Redshift",
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "oracle": "Oracle",
    "bigquery": "Google BigQuery",
    "teradata": "Teradata",
    "athena": "Amazon Athena",
    "databricks": "Databricks",
    "presto": "Presto",
    "vertica": "Vertica",
    "hive": "Hive",
    "excel-direct": "Excel",
    "excel": "Excel",
    "textscan": "CSV / text file",
    "csv": "CSV / text file",
    "hyper": "Tableau extract (Hyper)",
    "tdeserver": "Tableau extract (TDE)",
    "google-sheets": "Google Sheets",
    "webdata-direct": "Web data connector",
}


def _parse_metadata(root: ET.Element, profile: ReportProfile) -> None:
    ver = root.get("version") or root.get("original-version")
    if ver:
        profile.tool_version = f"Tableau (workbook v{ver})"
    profile.author = root.get("author", "") or profile.author
    # Some workbooks record the author under a <user> element.
    user = root.find(".//user")
    if user is not None and not profile.author:
        profile.author = user.get("name", "")


def _friendly_conn(cls: str) -> str:
    cls = (cls or "").lower()
    if cls in _TABLEAU_CONN_TYPES:
        return _TABLEAU_CONN_TYPES[cls]
    # e.g. "sqlserver-odbc" -> match the leading token
    for key, val in _TABLEAU_CONN_TYPES.items():
        if cls.startswith(key):
            return val
    return cls or "Unknown"


def _split_schema_table(table_attr: str) -> tuple[str, str]:
    """'[dbo].[Orders]' -> ('dbo', 'Orders');  '[Orders]' -> ('', 'Orders')."""
    parts = re.findall(r"\[([^\]]+)\]", table_attr or "")
    if len(parts) >= 2:
        return parts[-2], parts[-1]
    if parts:
        return "", parts[-1]
    return "", (table_attr or "").strip()


def _parse_connections(root: ET.Element, profile: ReportProfile) -> None:
    for ds in root.iter("datasource"):
        if (ds.get("name") or "").lower() == "parameters":
            continue
        ds_name = ds.get("caption") or ds.get("name") or "Data source"

        # Relations describe the physical tables (or custom SQL) behind the ds.
        rel_tables: list[str] = []
        rel_schema = ""
        custom_sql = ""
        for rel in ds.iter("relation"):
            rtype = rel.get("type", "")
            if rtype == "table" and rel.get("table"):
                schema, tbl = _split_schema_table(rel.get("table", ""))
                rel_schema = rel_schema or schema
                rel_tables.append(tbl)
            elif rtype == "text" and (rel.text or "").strip():
                custom_sql = " ".join(rel.text.split())

        # Real DB connections are the inner <connection> nodes that carry a
        # server or database (the outer 'federated' wrapper has neither).
        made = False
        for conn in ds.iter("connection"):
            cls = conn.get("class", "")
            server = conn.get("server", "")
            dbname = conn.get("dbname", "")
            if cls == "federated" or (not server and not dbname and cls not in _TABLEAU_CONN_TYPES):
                continue
            profile.connections.append(
                DataConnection(
                    name=ds_name,
                    conn_type=_friendly_conn(cls),
                    server=server,
                    database=dbname,
                    schema=rel_schema,
                    tables=rel_tables,
                    auth=conn.get("authentication", "") or conn.get("username", ""),
                    query=custom_sql,
                )
            )
            made = True

        # File-based / extract sources with tables but no server we still record.
        if not made and (rel_tables or custom_sql):
            profile.connections.append(
                DataConnection(
                    name=ds_name,
                    conn_type="File / extract",
                    schema=rel_schema,
                    tables=rel_tables,
                    query=custom_sql,
                )
            )


def _read_twb_xml(path: str, ext: str, profile: ReportProfile) -> bytes | None:
    if ext == ".twb":
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except Exception as exc:  # noqa: BLE001
            profile.parser_notes.append(f"Could not read workbook: {exc}")
            return None

    # .twbx -> zip containing a .twb at the root
    try:
        with zipfile.ZipFile(path) as zf:
            member = next(
                (n for n in zf.namelist() if n.lower().endswith(".twb")), None
            )
            if member is None:
                profile.parser_notes.append("No .twb workbook found inside the .twbx package.")
                return None
            return zf.read(member)
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Could not open .twbx package: {exc}")
        return None


def _clean(caption: str) -> str:
    """Tableau wraps internal names in [brackets]; strip them for display."""
    return caption.strip().strip("[]")


def _parse_datasources(root: ET.Element, profile: ReportProfile) -> None:
    sources: list[str] = []
    for ds in root.iter("datasource"):
        # The "Parameters" datasource holds UI parameters, not real data —
        # it's handled separately in _parse_parameters.
        if (ds.get("name") or "").lower() == "parameters":
            continue

        name = ds.get("caption") or ds.get("name") or ""
        if name:
            sources.append(name)

        ds_table = name or "Data"
        # Calculated fields live in <column> elements that contain <calculation>
        for col in ds.iter("column"):
            calc = col.find("calculation")
            caption = col.get("caption") or _clean(col.get("name", ""))
            if calc is not None and calc.get("formula"):
                profile.measures.append(
                    Measure(
                        name=caption,
                        expression=calc.get("formula", "").strip(),
                        table=ds_table,
                    )
                )

        # Plain (non-calculated) columns -> table schema
        cols = [
            ColumnInfo(
                name=col.get("caption") or _clean(col.get("name", "")),
                data_type=col.get("datatype", ""),
                table=ds_table,
            )
            for col in ds.iter("column")
            if col.find("calculation") is None and (col.get("caption") or col.get("name"))
        ]
        if cols:
            profile.tables.append(TableInfo(name=ds_table, columns=cols))

    # De-duplicate data source names, preserve order
    seen = set()
    profile.data_sources = [s for s in sources if not (s in seen or seen.add(s))]


def _parse_worksheets(root: ET.Element, profile: ReportProfile) -> set[str]:
    names: set[str] = set()
    for ws in root.iter("worksheet"):
        name = ws.get("name", "Unnamed worksheet")
        names.add(name)
        profile.pages.append(Page(name=name, kind="worksheet"))
    return names


def _parse_dashboards(
    root: ET.Element, profile: ReportProfile, worksheet_names: set[str]
) -> None:
    for db in root.iter("dashboard"):
        name = db.get("name", "Unnamed dashboard")
        page = Page(name=name, kind="dashboard")
        # A dashboard tile is a <zone> whose name references an existing worksheet
        for zone in db.iter("zone"):
            ref = zone.get("name")
            if ref and ref in worksheet_names:
                page.visuals.append(Visual(title=ref, visual_type="worksheet"))
        profile.pages.append(page)


def _parse_parameters(root: ET.Element, profile: ReportProfile) -> None:
    for ds in root.iter("datasource"):
        if (ds.get("name") or "").lower() == "parameters":
            for col in ds.iter("column"):
                caption = col.get("caption") or _clean(col.get("name", ""))
                if caption:
                    profile.parameters.append(caption)
