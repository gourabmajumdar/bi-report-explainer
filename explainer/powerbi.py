"""Parse Power BI artifacts into a `ReportProfile`.

Handles two families:
  * .pbix / .pbit  -> binary ZIP packages. The tabular model is read with
    `pbixray`; report pages/visuals are read from the `Report/Layout` member
    directly (pbixray does not expose layout).
  * .bim / .tmdl / .json -> a semantic model definition. .bim/.json are parsed
    as Tabular Model JSON; .tmdl is parsed with a light text scan.

Every step degrades gracefully: if a piece can't be read we record a note in
`parser_notes` rather than failing the whole parse.
"""

from __future__ import annotations

import json
import re
import zipfile

from .detect import file_ext
from .models import (
    ColumnInfo,
    DataConnection,
    Measure,
    Page,
    Relationship,
    ReportProfile,
    TableInfo,
    Visual,
)


def parse(path: str, file_name: str) -> ReportProfile:
    ext = file_ext(file_name)
    profile = ReportProfile(file_name=file_name, source_tool="Power BI", file_type=ext)

    if ext in (".pbix", ".pbit"):
        _parse_pbix(path, profile)
    elif ext in (".bim", ".json"):
        _parse_bim(path, profile)
    elif ext == ".tmdl":
        _parse_tmdl(path, profile)
    else:
        profile.parser_notes.append(f"Unsupported Power BI extension: {ext}")
    return profile


# --------------------------------------------------------------------------- #
# .pbix / .pbit
# --------------------------------------------------------------------------- #
def _parse_pbix(path: str, profile: ReportProfile) -> None:
    _read_pbix_model(path, profile)
    _read_pbix_layout(path, profile)


def _read_pbix_model(path: str, profile: ReportProfile) -> None:
    try:
        from pbixray import PBIXRay
    except ImportError:
        profile.parser_notes.append(
            "pbixray is not installed - data model (tables, measures, "
            "relationships) could not be read. Run: pip install pbixray"
        )
        return

    try:
        model = PBIXRay(path)
    except Exception as exc:  # noqa: BLE001 - surface any read error to the user
        profile.parser_notes.append(f"Could not read the data model: {exc}")
        return

    # Schema -> tables + columns
    tables: dict[str, TableInfo] = {}
    try:
        schema = model.schema  # DataFrame: TableName, ColumnName, PandasDataType
        for _, row in schema.iterrows():
            tname = str(row.get("TableName", ""))
            if not tname:
                continue
            t = tables.setdefault(tname, TableInfo(name=tname))
            t.columns.append(
                ColumnInfo(
                    name=str(row.get("ColumnName", "")),
                    data_type=str(row.get("PandasDataType", "")),
                    table=tname,
                )
            )
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Schema unavailable: {exc}")

    # Row counts (best effort)
    try:
        stats = model.statistics  # may contain per-table cardinality
        if stats is not None and "TableName" in getattr(stats, "columns", []):
            for _, row in stats.iterrows():
                tname = str(row.get("TableName", ""))
                if tname in tables and "Cardinality" in stats.columns:
                    tables[tname].row_count = int(row.get("Cardinality") or 0)
    except Exception:  # noqa: BLE001 - statistics are optional
        pass

    profile.tables = list(tables.values())

    # DAX measures
    try:
        measures = model.dax_measures  # DataFrame: TableName, Name, Expression
        for _, row in measures.iterrows():
            profile.measures.append(
                Measure(
                    name=str(row.get("Name", "")),
                    expression=str(row.get("Expression", "")).strip(),
                    table=str(row.get("TableName", "")),
                )
            )
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Measures unavailable: {exc}")

    # Relationships
    try:
        rels = model.relationships
        for _, row in rels.iterrows():
            cardinality = str(row.get("Cardinality", "")) if "Cardinality" in rels.columns else ""
            cross = str(row.get("CrossFilteringBehavior", "")).lower()
            profile.relationships.append(
                Relationship(
                    from_table=str(row.get("FromTableName", "")),
                    from_column=str(row.get("FromColumnName", "")),
                    to_table=str(row.get("ToTableName", "")),
                    to_column=str(row.get("ToColumnName", "")),
                    cardinality=cardinality,
                    is_bidirectional="both" in cross,
                )
            )
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Relationships unavailable: {exc}")

    # Data sources + detailed connections from Power Query (M)
    try:
        pq = model.power_query  # DataFrame: TableName, Expression
        sources = set()
        for _, row in pq.iterrows():
            expr = str(row.get("Expression", ""))
            sources.update(_data_sources_from_m(expr))
            conn = _connection_from_m(expr, str(row.get("TableName", "")) or "Query")
            if conn is not None:
                profile.connections.append(conn)
        profile.data_sources = sorted(sources)
    except Exception:  # noqa: BLE001
        pass

    # Authorship / document metadata (best-effort; column names vary by version)
    try:
        meta = model.metadata
        if meta is not None:
            _apply_pbix_metadata(meta, profile)
    except Exception:  # noqa: BLE001
        pass


def _apply_pbix_metadata(meta, profile: ReportProfile) -> None:
    """pbixray exposes metadata as a small DataFrame of Name/Value-ish rows."""
    try:
        records = meta.to_dict("records")
    except Exception:  # noqa: BLE001
        return
    wanted = {
        "createdfrom": "created",
        "createdtimestamp": "created",
        "createdtime": "created",
        "lastupdate": "modified",
        "lastupdatedtime": "modified",
        "modifiedtime": "modified",
        "author": "author",
        "createdby": "author",
        "pbidesktopversion": "tool_version",
        "version": "tool_version",
    }
    for rec in records:
        # Rows look like {"Name": "...", "Value": "..."} or a single-row frame.
        key = str(rec.get("Name", "")).strip().lower().replace(" ", "")
        val = str(rec.get("Value", "")).strip()
        if key in wanted and val and not getattr(profile, wanted[key]):
            setattr(profile, wanted[key], val)


_M_SOURCE_RE = re.compile(
    r"\b(Sql\.Database|Odbc\.|OData\.|Excel\.Workbook|Csv\.Document|Web\.Contents|"
    r"SharePoint\.|Snowflake\.|GoogleBigQuery\.|AmazonRedshift\.|PostgreSQL\.|"
    r"MySQL\.|Oracle\.|Salesforce\.)",
    re.IGNORECASE,
)


def _data_sources_from_m(m: str) -> set[str]:
    pretty = {
        "sql.database": "SQL Server",
        "odbc.": "ODBC",
        "odata.": "OData feed",
        "excel.workbook": "Excel",
        "csv.document": "CSV file",
        "web.contents": "Web / REST API",
        "sharepoint.": "SharePoint",
        "snowflake.": "Snowflake",
        "googlebigquery.": "Google BigQuery",
        "amazonredshift.": "Amazon Redshift",
        "postgresql.": "PostgreSQL",
        "mysql.": "MySQL",
        "oracle.": "Oracle",
        "salesforce.": "Salesforce",
    }
    found = set()
    for match in _M_SOURCE_RE.findall(m):
        found.add(pretty.get(match.lower(), match.rstrip(".")))
    return found


# Pull server/database/schema/table out of a Power Query (M) expression.
_M_SQL_RE = re.compile(r'Sql\.Databases?\(\s*"([^"]+)"(?:\s*,\s*"([^"]+)")?', re.IGNORECASE)
_M_SNOWFLAKE_RE = re.compile(r'Snowflake\.Databases\(\s*"([^"]+)"\s*,\s*"([^"]+)"', re.IGNORECASE)
_M_SCHEMA_RE = re.compile(r'Schema\s*=\s*"([^"]+)"', re.IGNORECASE)
_M_ITEM_RE = re.compile(r'Item\s*=\s*"([^"]+)"', re.IGNORECASE)
_M_ODBC_DSN_RE = re.compile(r'dsn=([^;"\]]+)', re.IGNORECASE)


def _connection_from_m(m: str, name: str) -> DataConnection | None:
    """Best-effort DataConnection from an M expression; None if nothing found."""
    types = _data_sources_from_m(m)
    conn_type = next(iter(types), "") if types else ""

    server = database = schema = table = ""
    sf = _M_SNOWFLAKE_RE.search(m)
    sql = _M_SQL_RE.search(m)
    if sf:
        conn_type = conn_type or "Snowflake"
        server, database = sf.group(1), sf.group(2)
    elif sql:
        conn_type = conn_type or "SQL Server"
        server = sql.group(1)
        database = sql.group(2) or ""
    else:
        dsn = _M_ODBC_DSN_RE.search(m)
        if dsn:
            conn_type = conn_type or "ODBC"
            server = dsn.group(1)

    sch = _M_SCHEMA_RE.search(m)
    itm = _M_ITEM_RE.search(m)
    if sch:
        schema = sch.group(1)
    if itm:
        table = itm.group(1)

    if not (conn_type or server or database or table):
        return None
    return DataConnection(
        name=name,
        conn_type=conn_type or "Unknown",
        server=server,
        database=database,
        schema=schema,
        tables=[table] if table else [],
    )


def _read_pbix_layout(path: str, profile: ReportProfile) -> None:
    """Read report pages and visuals from the Layout member of the package."""
    try:
        with zipfile.ZipFile(path) as zf:
            member = next(
                (n for n in zf.namelist() if n.lower().endswith("report/layout")),
                None,
            )
            if member is None:
                profile.parser_notes.append(
                    "No report layout found (this is normal for a dataset-only file)."
                )
                return
            raw = zf.read(member)
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Could not open package for layout: {exc}")
        return

    layout = _load_layout_json(raw)
    if layout is None:
        profile.parser_notes.append("Report layout could not be decoded.")
        return

    for section in layout.get("sections", []):
        page = Page(name=section.get("displayName", "Unnamed page"), kind="page")
        for vc in section.get("visualContainers", []):
            page.visuals.append(Visual(visual_type=_visual_type(vc)))
        profile.pages.append(page)


def _load_layout_json(raw: bytes):
    for encoding in ("utf-16-le", "utf-8", "utf-16"):
        try:
            return json.loads(raw.decode(encoding).lstrip("﻿"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return None


def _visual_type(visual_container: dict) -> str:
    """Dig the visual type out of the (string-encoded) config blob."""
    config = visual_container.get("config", "")
    try:
        cfg = json.loads(config) if isinstance(config, str) else config
        single = cfg.get("singleVisual", {})
        return single.get("visualType", "visual")
    except (json.JSONDecodeError, AttributeError):
        return "visual"


# --------------------------------------------------------------------------- #
# .bim / .json  (Tabular Model JSON)
# --------------------------------------------------------------------------- #
def _parse_bim(path: str, profile: ReportProfile) -> None:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            doc = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Could not parse JSON model: {exc}")
        return

    model = doc.get("model", doc)

    _parse_bim_metadata(doc, model, profile)
    _parse_bim_datasources(model, profile)

    for tbl in model.get("tables", []):
        tname = tbl.get("name", "")
        t = TableInfo(name=tname)
        for col in tbl.get("columns", []):
            t.columns.append(
                ColumnInfo(
                    name=col.get("name", ""),
                    data_type=col.get("dataType", ""),
                    table=tname,
                )
            )
        profile.tables.append(t)

        for mes in tbl.get("measures", []):
            expr = mes.get("expression", "")
            if isinstance(expr, list):
                expr = "\n".join(expr)
            profile.measures.append(
                Measure(name=mes.get("name", ""), expression=str(expr).strip(), table=tname)
            )

        _parse_bim_partitions(tbl, tname, profile)

    for rel in model.get("relationships", []):
        profile.relationships.append(
            Relationship(
                from_table=rel.get("fromTable", ""),
                from_column=rel.get("fromColumn", ""),
                to_table=rel.get("toTable", ""),
                to_column=rel.get("toColumn", ""),
                cardinality=rel.get("toCardinality", ""),
                is_bidirectional=rel.get("crossFilteringBehavior", "") == "bothDirections",
            )
        )

    if not profile.tables and not profile.measures:
        profile.parser_notes.append(
            "This JSON did not look like a Tabular model (no tables/measures found)."
        )


def _parse_bim_metadata(doc: dict, model: dict, profile: ReportProfile) -> None:
    profile.created = str(doc.get("createdTimestamp", "") or model.get("createdTimestamp", ""))
    profile.modified = str(model.get("lastUpdate", "") or model.get("lastProcessed", ""))
    for ann in model.get("annotations", []):
        name = str(ann.get("name", "")).lower()
        if name in ("author", "createdby") and ann.get("value"):
            profile.author = str(ann["value"])
        elif name == "pbidesktopversion" and ann.get("value"):
            profile.tool_version = str(ann["value"])


def _parse_bim_datasources(model: dict, profile: ReportProfile) -> None:
    """Legacy provider/structured data sources declared at model level."""
    protocols = {
        "tds": "SQL Server",
        "postgresql": "PostgreSQL",
        "mysql": "MySQL",
        "oracle": "Oracle",
        "snowflake": "Snowflake",
        "google-bigquery": "Google BigQuery",
    }
    for ds in model.get("dataSources", []):
        name = ds.get("name", "Data source")
        details = ds.get("connectionDetails", {})
        address = details.get("address", {}) if isinstance(details, dict) else {}
        raw_proto = str(details.get("protocol", "")) if isinstance(details, dict) else ""
        conn = DataConnection(
            name=name,
            conn_type=protocols.get(raw_proto.lower(), raw_proto),
            server=str(address.get("server", "")),
            database=str(address.get("database", "")),
            schema=str(address.get("schema", "")),
            auth=str(ds.get("credential", {}).get("AuthenticationKind", ""))
            if isinstance(ds.get("credential"), dict)
            else "",
        )
        # Fall back to parsing a raw connection string when present.
        if not conn.server and ds.get("connectionString"):
            _fill_from_connection_string(conn, str(ds["connectionString"]))
        if conn.conn_type or conn.server or conn.database:
            profile.connections.append(conn)


def _parse_bim_partitions(tbl: dict, tname: str, profile: ReportProfile) -> None:
    for part in tbl.get("partitions", []):
        source = part.get("source", {})
        stype = source.get("type", "")
        if stype == "m":
            expr = source.get("expression", "")
            if isinstance(expr, list):
                expr = "\n".join(expr)
            conn = _connection_from_m(str(expr), tname)
            if conn is not None:
                profile.connections.append(conn)
        elif stype == "query":
            query = source.get("query", "")
            if isinstance(query, list):
                query = "\n".join(query)
            schema, table = _schema_table_from_sql(str(query))
            profile.connections.append(
                DataConnection(
                    name=source.get("dataSource", tname) or tname,
                    conn_type="SQL query",
                    schema=schema,
                    tables=[table] if table else [],
                    query=" ".join(str(query).split())[:500],
                )
            )


_CONN_STR_RE = re.compile(r'(?:data source|server)=([^;]+).*?(?:initial catalog|database)=([^;]+)', re.IGNORECASE)
_SQL_FROM_RE = re.compile(r'\bFROM\s+\[?([\w]+)\]?\.\[?([\w]+)\]?', re.IGNORECASE)


def _fill_from_connection_string(conn: DataConnection, cs: str) -> None:
    m = _CONN_STR_RE.search(cs)
    if m:
        conn.server = conn.server or m.group(1).strip()
        conn.database = conn.database or m.group(2).strip()


def _schema_table_from_sql(sql: str) -> tuple[str, str]:
    m = _SQL_FROM_RE.search(sql or "")
    if m:
        return m.group(1), m.group(2)
    # Single-part FROM, e.g. "FROM Orders"
    m2 = re.search(r'\bFROM\s+\[?([\w]+)\]?', sql or "", re.IGNORECASE)
    return ("", m2.group(1)) if m2 else ("", "")


# --------------------------------------------------------------------------- #
# .tmdl  (text-based model definition)
# --------------------------------------------------------------------------- #
def _parse_tmdl(path: str, profile: ReportProfile) -> None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except Exception as exc:  # noqa: BLE001
        profile.parser_notes.append(f"Could not read TMDL: {exc}")
        return

    current_table = ""
    for line in text.splitlines():
        stripped = line.strip()
        tmatch = re.match(r"^table\s+'?([^'\n]+?)'?$", stripped)
        if tmatch:
            current_table = tmatch.group(1)
            profile.tables.append(TableInfo(name=current_table))
            continue
        cmatch = re.match(r"^column\s+'?([^'\n]+?)'?$", stripped)
        if cmatch and profile.tables:
            profile.tables[-1].columns.append(
                ColumnInfo(name=cmatch.group(1), table=current_table)
            )
            continue
        mmatch = re.match(r"^measure\s+'?([^'=]+?)'?\s*=\s*(.*)$", stripped)
        if mmatch:
            profile.measures.append(
                Measure(
                    name=mmatch.group(1).strip(),
                    expression=mmatch.group(2).strip(),
                    table=current_table,
                )
            )

    if not profile.tables and not profile.measures:
        profile.parser_notes.append("No tables or measures recognised in this TMDL file.")
