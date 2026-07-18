"""Quick offline check that the parsers + classification + narrative work.

Run:  python smoke_test.py
"""

import sys

# Windows consoles default to cp1252 and choke on emoji in the brief.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except AttributeError:
    pass

from explainer import analyze, narrative


def show(path: str, name: str) -> None:
    print("=" * 70)
    print(f"FILE: {name}")
    print("=" * 70)
    profile = analyze(path, name)
    print(f"tool={profile.source_tool}  domain={profile.domain} "
          f"({profile.domain_confidence})  complexity={profile.complexity_label}")
    print(f"tables={len(profile.tables)} measures={len(profile.measures)} "
          f"rels={len(profile.relationships)} pages={len(profile.pages)}")
    if profile.parser_notes:
        print("notes:", profile.parser_notes)
    print()
    print(narrative.build_brief(profile))
    print("\n--- calculation glosses ---")
    for m in profile.measures:
        print(f"  • {m.name}: {m.plain_english}")
    print()


if __name__ == "__main__":
    show("samples/sales_model.bim", "sales_model.bim")
    show("samples/support_dashboard.twb", "support_dashboard.twb")
    show("samples/sales_prep.yxmd", "sales_prep.yxmd")
