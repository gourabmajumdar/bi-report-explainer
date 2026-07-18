"""Shared data structures for a parsed BI report.

Both the Power BI and Tableau parsers normalise their very different source
formats into the same `ReportProfile` so the rest of the app (classification,
narrative, UI) never has to care where the data came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ColumnInfo:
    name: str
    data_type: str = ""
    table: str = ""


@dataclass
class Measure:
    """A calculated value: a DAX measure (Power BI) or a Tableau calc field."""

    name: str
    expression: str = ""
    table: str = ""
    plain_english: str = ""  # filled in later by the narrative layer


@dataclass
class TableInfo:
    name: str
    columns: list[ColumnInfo] = field(default_factory=list)
    row_count: Optional[int] = None

    @property
    def column_count(self) -> int:
        return len(self.columns)


@dataclass
class Relationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    cardinality: str = ""
    is_bidirectional: bool = False


@dataclass
class Visual:
    title: str = ""
    visual_type: str = ""


@dataclass
class Page:
    """A report page (Power BI) or worksheet/dashboard (Tableau)."""

    name: str
    kind: str = "page"  # page | worksheet | dashboard
    visuals: list[Visual] = field(default_factory=list)


@dataclass
class Tool:
    """A single node in an Alteryx workflow (e.g. an Input, Filter, Join)."""

    tool_id: str
    kind: str  # friendly tool name, e.g. "Input Data", "Formula", "Join"
    category: str = ""  # In / Prepare / Join / Transform / Out / …
    annotation: str = ""  # author's note on the tool, if any


@dataclass
class DataConnection:
    """A backend data source the report/workflow reads from or writes to.

    Every field is best-effort — different tools expose different amounts of
    detail, so anything we can't determine is left blank rather than guessed.
    """

    name: str = ""  # friendly connection / data source name
    conn_type: str = ""  # "SQL Server", "Snowflake", "CSV file", "ODBC", …
    server: str = ""  # host / server / account
    database: str = ""  # database / catalog / warehouse
    schema: str = ""  # schema / owner
    tables: list[str] = field(default_factory=list)  # physical tables/relations
    auth: str = ""  # authentication mode or username, if stated
    query: str = ""  # custom SQL, if the source uses one
    direction: str = "input"  # input | output


@dataclass
class ReportProfile:
    file_name: str
    source_tool: str  # "Power BI" | "Tableau" | "Alteryx"
    file_type: str  # e.g. ".pbix", ".twbx", ".yxmd"

    tables: list[TableInfo] = field(default_factory=list)
    measures: list[Measure] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    pages: list[Page] = field(default_factory=list)
    tools: list[Tool] = field(default_factory=list)  # Alteryx workflow nodes
    connections: list[DataConnection] = field(default_factory=list)
    data_sources: list[str] = field(default_factory=list)
    parameters: list[str] = field(default_factory=list)

    # ---- authorship / document metadata (best-effort) ----
    author: str = ""
    company: str = ""
    created: str = ""
    modified: str = ""
    tool_version: str = ""

    # Populated by classify.py
    domain: str = "Unknown"
    domain_confidence: str = ""
    complexity_score: int = 0
    complexity_label: str = ""
    health_flags: list[str] = field(default_factory=list)

    # Free-form notes from the parser (e.g. "Layout not available")
    parser_notes: list[str] = field(default_factory=list)

    # ---- convenience roll-ups used by the UI ----
    @property
    def total_columns(self) -> int:
        return sum(t.column_count for t in self.tables)

    @property
    def total_visuals(self) -> int:
        return sum(len(p.visuals) for p in self.pages)
