"""Infer empty source tables from compiled SQL, so a project can build with no data.

For every source in the manifest, collect the columns that compiled nodes read
from it: all column references in a SELECT whose FROM is that one source, plus
alias-qualified references where the source is joined. Columns are created as
VARCHAR, which is what the Epic connector's DuckDB validation used. Sources
that declare columns in YAML use those instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import sqlglot
from sqlglot import exp


def infer_source_columns(manifest: dict, dialect: str) -> dict[tuple[str, str, str], list[str]]:
    sources = {}
    for src in manifest.get("sources", {}).values():
        key = (str(src.get("database") or "").lower(), str(src.get("schema") or "").lower(),
               str(src.get("identifier") or src.get("name")).lower())
        sources[key] = list(src.get("columns") or [])
    by_ident = {}
    for key in sources:
        by_ident.setdefault((key[1], key[2]), key)

    found: dict[tuple, set[str]] = {k: set(v) for k, v in sources.items()}
    for node in manifest.get("nodes", {}).values():
        code = node.get("compiled_code")
        if not code:
            continue
        try:
            trees = sqlglot.parse(code, read=dialect)
        except Exception:
            continue
        for tree in trees:
            if tree is None:
                continue
            for select in tree.find_all(exp.Select):
                tables = [t for t in select.find_all(exp.Table) if t.find_ancestor(exp.Select) is select]
                hits = {}
                for t in tables:
                    key = by_ident.get((str(t.db).lower(), str(t.name).lower()))
                    if key:
                        hits[(t.alias_or_name or t.name).lower()] = key
                if not hits:
                    continue
                for col in select.find_all(exp.Column):
                    if col.find_ancestor(exp.Select) is not select or isinstance(col.this, exp.Star):
                        continue
                    qual = str(col.table).lower()
                    if qual and qual in hits:
                        found[hits[qual]].add(col.name.lower())
                    elif not qual and len(tables) == 1:
                        found[next(iter(hits.values()))].add(col.name.lower())
    return {k: sorted(v) for k, v in found.items()}


def save(columns: dict, path: Path) -> None:
    path.write_text(json.dumps([{"database": k[0], "schema": k[1], "table": k[2], "columns": v}
                                for k, v in sorted(columns.items())], indent=1))
