"""Layer 1b and 1c: parse compiled SQL per dialect, then inspect the syntax tree.

Grammar checks:
  sqlglot_parse   SQLGlot in the target's dialect. Lenient: it accepts most
                  constructs in every dialect, so a failure here is a strong
                  signal (for example "string_split(x)[1]" in T-SQL).
  sqlfluff_parse  SQLFluff's grammar for the dialect. Stricter on T-SQL
                  (catches ||, limit, qualify and trailing commas) and
                  BigQuery (bare [n] subscripts), slower, and has its own
                  grammar gaps, so it defaults to warning.

Tree checks (on the SQLGlot tree of each target's compiled SQL):
  nullable_concat   a || chain, or a concat() on a warehouse whose concat()
                    returns null for any null argument, with a part that is
                    not a literal and not wrapped in coalesce().
  unknown_function  a call SQLGlot does not know in that dialect (an
                    exp.Anonymous node). Informational: SQLGlot's catalog is
                    incomplete, but a DuckDB-only function compiled for
                    Snowflake shows up here.
Inlined ephemeral CTEs (__dbt__cte__*) are skipped; each ephemeral model is
checked on its own.
"""

from __future__ import annotations

import re
from functools import lru_cache

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, ParseError

# concat() returns null if any argument is null on these warehouses.
CONCAT_FN_NULL_PROPAGATING = {"bigquery", "snowflake", "databricks", "redshift"}


def sqlglot_errors(code: str, dialect: str):
    try:
        trees = sqlglot.parse(code, read=dialect, error_level=ErrorLevel.RAISE)
        return [], trees
    except ParseError as e:
        errs = []
        for err in (e.errors or [{"description": str(e), "line": None}])[:3]:
            errs.append((err.get("line"), f"{err.get('description')}; near: {str(err.get('highlight') or '')[:60]}"))
        return errs, []
    except Exception as e:  # tokenizer errors and the like
        return [(None, f"{type(e).__name__}: {str(e)[:200]}")], []


@lru_cache(maxsize=None)
def _fluff_linter(dialect: str):
    from sqlfluff.core import FluffConfig, Linter

    return Linter(config=FluffConfig(overrides={
        "dialect": dialect, "templater": "raw", "large_file_skip_byte_limit": 0,
    }))


def sqlfluff_errors(code: str, dialect: str):
    linter = _fluff_linter(dialect)
    parsed = linter.parse_string(code if code.endswith("\n") else code + "\n")
    errs = []
    if parsed.tree is not None:
        for seg in parsed.tree.recursive_crawl("unparsable"):
            raw = " ".join(seg.raw.split())[:80]
            errs.append((seg.pos_marker.line_no if seg.pos_marker else None, f"unparsable: {raw}"))
    for v in parsed.violations:
        if not errs:
            errs.append((getattr(v, "line_no", None), v.desc()[:200]))
    return errs[:3]


def _in_ephemeral_cte(node: exp.Expression) -> bool:
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.CTE) and str(parent.alias or "").lower().startswith("__dbt__cte__"):
            return True
        parent = parent.parent
    return False


def _unwrap(e: exp.Expression) -> exp.Expression:
    while isinstance(e, (exp.Paren, exp.Cast, exp.TryCast, exp.Alias)):
        e = e.this
    return e


def _null_safe(e: exp.Expression) -> bool:
    e = _unwrap(e)
    if isinstance(e, exp.Null):
        return False
    if isinstance(e, (exp.Literal, exp.CurrentTimestamp, exp.CurrentDate)):
        return True
    if isinstance(e, exp.Coalesce):
        args = [e.this, *e.expressions]
        return _null_safe(args[-1])
    if isinstance(e, exp.DPipe):
        return _null_safe(e.left) and _null_safe(e.right)
    if isinstance(e, exp.Case):
        default = e.args.get("default")
        return default is not None and _null_safe(default) and all(_null_safe(i.args.get("true")) for i in e.args.get("ifs", []))
    if isinstance(e, (exp.Upper, exp.Lower, exp.Trim)):
        return _null_safe(e.this)
    return False


def _dpipe_parts(e: exp.Expression) -> list[exp.Expression]:
    if isinstance(e, exp.DPipe):
        return _dpipe_parts(e.left) + _dpipe_parts(e.right)
    if isinstance(e, exp.Paren) and isinstance(e.this, exp.DPipe):
        return _dpipe_parts(e.this)
    return [e]


def _column_name(e: exp.Expression) -> str:
    parent = e.parent
    while parent is not None:
        if isinstance(parent, exp.Alias):
            return parent.alias
        if isinstance(parent, (exp.Select, exp.Where, exp.Join)):
            break
        parent = parent.parent
    return "(unaliased expression)"


def nullable_concats(trees, dialect_target: str, sqlglot_dialect: str):
    found = []
    for tree in trees:
        if tree is None:
            continue
        for node in tree.find_all(exp.DPipe, exp.Concat):
            if _in_ephemeral_cte(node):
                continue
            if isinstance(node, exp.DPipe):
                if isinstance(node.parent, exp.DPipe) or (isinstance(node.parent, exp.Paren) and isinstance(node.parent.parent, exp.DPipe)):
                    continue
                parts = _dpipe_parts(node)
                kind = "||"
            else:
                if dialect_target not in CONCAT_FN_NULL_PROPAGATING:
                    continue
                parts = list(node.expressions)
                kind = "concat()"
            bad = [p for p in parts if not _null_safe(p)]
            if bad:
                col = _column_name(node)
                found.append((col, kind, [p.sql(dialect=sqlglot_dialect)[:80] for p in bad]))
    return found


IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def unknown_functions(trees, allow: set[str]) -> set[str]:
    """allow holds names already resolved for this dialect."""
    names = set()
    for tree in trees:
        if tree is None:
            continue
        for node in tree.find_all(exp.Anonymous):
            if _in_ephemeral_cte(node):
                continue
            name = str(node.this).lower()
            if IDENT.match(name) and name not in allow:
                names.add(name)
    return names


def check_node(task: dict) -> list[dict]:
    """One compiled node for one target. Runs in a worker process; returns plain dicts."""
    code, target, d_glot, d_fluff = task["code"], task["target"], task["sqlglot"], task["sqlfluff"]
    out = []
    errs, trees = sqlglot_errors(code, d_glot)
    for line, msg in errs:
        out.append({"rule": "sqlglot_parse", "layer": "parse", "line": line, "message": f"{d_glot}: {msg}"})
    if task.get("sqlfluff_enabled"):
        try:
            for line, msg in sqlfluff_errors(code, d_fluff):
                out.append({"rule": "sqlfluff_parse", "layer": "parse", "line": line, "message": f"{d_fluff}: {msg}"})
        except Exception as e:  # never let a grammar crash hide other results
            out.append({"rule": "sqlfluff_parse", "layer": "parse", "line": None, "message": f"{d_fluff}: SQLFluff crashed: {type(e).__name__}"})
    if trees:
        if task.get("nullable_concat"):
            for col, kind, parts in nullable_concats(trees, target, d_glot):
                out.append({"rule": "nullable_concat", "layer": "ast", "line": None,
                            "message": f"column {col}: {kind} with {len(parts)} part(s) that can be null; the result is null when any is",
                            "snippet": "; ".join(parts)[:240]})
        if task.get("unknown_function") is not None:
            allow = task["unknown_function"]
            if isinstance(allow, dict):
                allow = set(allow.get("all") or []) | set(allow.get(d_glot) or []) | set(allow.get(target) or [])
            for name in sorted(unknown_functions(trees, set(allow))):
                out.append({"rule": "unknown_function", "layer": "ast", "line": None,
                            "message": f"{name}() is not in SQLGlot's catalog; confirm it exists on the warehouse"})
    for f in out:
        f["target"] = target
        f["uid"] = task["uid"]
    return out
