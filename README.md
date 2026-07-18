# 📊 BI Report Explainer

Upload a **Power BI**, **Tableau**, or **Alteryx** file and get a
beginner-friendly explanation of what the report or workflow is, what it
measures or does, how its data fits together, and what a novice should watch
out for.

No need to own Power BI Desktop, Tableau, or Alteryx Designer — the files are
unpacked and read directly.

## What it understands

| Tool | File types | What's extracted |
|------|-----------|------------------|
| Power BI | `.pbix`, `.pbit` | Tables, columns, DAX measures, relationships, data sources, report pages & visuals, backend connections (server/db/schema/table) |
| Power BI | `.bim`, `.tmdl`, `.json` | Semantic model: tables, columns, measures, relationships, data sources & partitions, provenance |
| Tableau | `.twb`, `.twbx` | Data sources, calculated fields, worksheets, dashboards, parameters, DB connections (server/db/schema/table & custom SQL) |
| Alteryx | `.yxmd`, `.yxmc`, `.yxwz` | Inputs/outputs, tool inventory, Formula/Filter/Summarize calculations, joins, DB/file connections & queries, author/company |

## Features

- **"What is this report?"** one-pager — auto-detected business domain
  (Sales, Finance, HR, …), complexity score, and at-a-glance counts.
- **Data & connections** — backend server/database, schema, physical tables,
  and any custom SQL behind each source. Only connection *metadata* is read —
  never credentials or data values.
- **Provenance** — author, company, created/updated dates, and authoring tool
  version, when the file records them.
- **Calculation dictionary** — every measure / calc field with a plain-English
  gloss next to the raw formula.
- **Relationship map** — table joins listed, plus a Mermaid diagram.
- **Health flags** — bi-directional relationships, missing date tables,
  unjoined tables, and other beginner traps.
- **Optional Claude enhancement** — a richer narrative generated from the
  *metadata only* (your data is never sent).

## Quick start

```bash
cd bi-report-explainer
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
streamlit run app.py
```

Then open the URL Streamlit prints (usually http://localhost:8501) and upload a file.

### Enabling the Claude narrative (optional)

```bash
pip install anthropic           # already in requirements.txt
export ANTHROPIC_API_KEY=sk-...  # Windows: setx ANTHROPIC_API_KEY sk-...
```

Toggle **"Enhance with Claude"** in the sidebar. Only compact metadata
(table/measure names and formulas) is sent — never the underlying data.

## Project layout

```
bi-report-explainer/
├── app.py                 # Streamlit UI
├── explainer/
│   ├── __init__.py        # analyze() orchestrator
│   ├── models.py          # ReportProfile + dataclasses
│   ├── detect.py          # file-type dispatch
│   ├── powerbi.py         # .pbix / .bim / .tmdl parsers
│   ├── tableau.py         # .twb / .twbx parser
│   ├── alteryx.py         # .yxmd / .yxmc / .yxwz workflow parser
│   ├── classify.py        # domain + complexity + health heuristics
│   └── narrative.py       # plain-English gloss + Markdown brief + Claude layer
├── samples/               # example files (Power BI, Tableau, Alteryx)
└── requirements.txt
```

## Notes & limitations

- `.pbix` parsing relies on [`pbixray`](https://github.com/Hugoberry/pbixray);
  if it isn't installed the app still works for the other formats and tells you.
- Report **layout** (pages/visuals) is read directly from the package; some
  exotic custom visuals may show up as a generic "visual".
- Domain classification is keyword-based and meant as a hint, not a verdict.
