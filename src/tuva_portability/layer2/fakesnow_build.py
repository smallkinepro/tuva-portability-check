"""Run "dbt build" on dbt-snowflake against fakesnow, in process.

fakesnow (tekumara/fakesnow, Apache-2.0) patches snowflake.connector so the
real dbt-snowflake adapter runs, its snowflake__ macros render, and the SQL
executes on DuckDB after SQLGlot translates it. Server mode is not used: the
dbt-snowflake profile cannot set protocol http.

What it proves: Snowflake-spelled SQL from the snowflake__ dispatch branch
binds and runs, with Snowflake's null and case semantics only as far as
fakesnow models them. What it does not: real Snowflake planner/type rules,
anything fakesnow translates loosely (see its README).

Source tables are created empty (VARCHAR columns inferred from the compiled
SQL; see stubs.py) unless --stubs gives a JSON list. Seeds that load from
cloud storage cannot work here; exclude them with --exclude.

Usage (inside a venv with dbt-snowflake and fakesnow):
  python -m tuva_portability.layer2.fakesnow_build REPO [--select ...] [--exclude ...]
      [--workdir DIR] [--vars YAML] [--stubs FILE] [--json-out FILE]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import yaml

from ..compile import _env, prepare_workdir, profile_name, write_profiles
from .stubs import infer_source_columns, save


def _q(name: str) -> str:
    return '"' + name.upper().replace('"', '""') + '"'


STANDIN_MACRO = """{# Written by tuva-portability into its working copy only. Tuva seeds are
   header-only CSVs filled by COPY INTO from S3, which fakesnow cannot run. The
   seed tables are still created (empty) by dbt seed. #}
{% macro snowflake__load_seed(uri, pattern, compression, headers, null_marker) %}
{{ log("fakesnow stand-in: skipped cloud load for " ~ this ~ " from s3://" ~ uri, info=False) }}
{% endmacro %}
"""


def _stub_cloud_seed_loads(project: Path) -> None:
    proj_file = project / "dbt_project.yml"
    data = yaml.safe_load(proj_file.read_text()) or {}
    root = data.get("name")
    dispatch = [d for d in (data.get("dispatch") or []) if d.get("macro_namespace") != "the_tuva_project"]
    dispatch.append({"macro_namespace": "the_tuva_project", "search_order": [root, "the_tuva_project"]})
    data["dispatch"] = dispatch
    macro_dir = project / (data.get("macro-paths") or ["macros"])[0]
    macro_dir.mkdir(parents=True, exist_ok=True)
    (macro_dir / "_tuva_portability_standin.sql").write_text(STANDIN_MACRO)
    proj_file.write_text(yaml.safe_dump(data, sort_keys=False))


def _sample_value(column: str) -> str:
    c = column.lower()
    if any(k in c for k in ("date", "dttm", "_time", "datetime", "_dt")):
        return "2024-01-15"
    if c.endswith(("_id", "_c", "_csn", "_num", "line", "_code", "_cnt", "_count")) or c in ("line", "zip"):
        return "1"
    if "name" in c:
        return "Jane Q Doe"
    if c.endswith(("_yn", "_flag")):
        return "Y"
    if any(k in c for k in ("value", "qty", "quantity", "amount", "dose", "low", "high")):
        return "1"
    return "1"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="fakesnow_build")
    p.add_argument("path", type=Path)
    p.add_argument("--project-dir", default=".")
    p.add_argument("--select")
    p.add_argument("--exclude")
    p.add_argument("--vars")
    p.add_argument("--workdir", type=Path)
    p.add_argument("--stubs", type=Path, help="JSON list of {database, schema, table, columns}")
    p.add_argument("--json-out", type=Path)
    p.add_argument("--keep-cloud-seed-loads", action="store_true",
                   help="do not stub Tuva's snowflake__load_seed (its COPY INTO from S3 cannot run on fakesnow)")
    p.add_argument("--sample-row", action="store_true",
                   help="insert one synthetic row per stub table (dates, ids and names guessed from column names) so functions run on real values")
    args = p.parse_args(argv)

    workdir = (args.workdir or Path(tempfile.mkdtemp(prefix="tuva-fakesnow-"))).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    project = prepare_workdir(args.path.resolve(), workdir) / args.project_dir
    if not args.keep_cloud_seed_loads:
        _stub_cloud_seed_loads(project)
    profiles = write_profiles(workdir / "profiles", profile_name(project), ["snowflake"], threads=1)
    prof = yaml.safe_load((profiles / "profiles.yml").read_text())
    out = prof[profile_name(project)]["outputs"]["snowflake"]
    out["database"], out["schema"] = "TUVA_FAKESNOW", "PUBLIC"
    (profiles / "profiles.yml").write_text(yaml.safe_dump(prof, sort_keys=False))
    common = ["--profiles-dir", str(profiles), "--target", "snowflake"]
    if args.vars:
        common += ["--vars", args.vars]

    py = sys.executable
    subprocess.run([py, "-m", "tuva_portability.offline_dbt", "snowflake", "deps", *common], cwd=project, env=_env(), check=True,
                   capture_output=True)
    # Offline compile to learn which source columns the project reads.
    subprocess.run([py, "-m", "tuva_portability.offline_dbt", "snowflake", "compile", *common, "--no-populate-cache",
                    "--target-path", "target-stubs"], cwd=project, env=_env(), capture_output=True)
    if args.stubs:
        stubs = json.loads(args.stubs.read_text())
    else:
        manifest = json.loads((project / "target-stubs" / "manifest.json").read_text())
        cols = infer_source_columns(manifest, "snowflake")
        save(cols, workdir / "source-stubs.json")
        stubs = json.loads((workdir / "source-stubs.json").read_text())

    import fakesnow
    import snowflake.connector
    from dbt.cli.main import dbtRunner

    db_path = workdir / "fakesnow-db"
    db_path.mkdir(exist_ok=True)
    summary: dict = {"stub_tables": len(stubs), "stub_tables_without_columns": []}
    with fakesnow.patch(db_path=str(db_path)):
        conn = snowflake.connector.connect(user="offline", password="offline", account="offline", database="TUVA_FAKESNOW", schema="PUBLIC")
        cur = conn.cursor()
        for s in stubs:
            cols = s["columns"] or []
            if not cols:
                summary["stub_tables_without_columns"].append(f"{s['database']}.{s['schema']}.{s['table']}")
                cols = ["_stub"]
            cur.execute(f"create database if not exists {_q(s['database'])}")
            cur.execute(f"create schema if not exists {_q(s['database'])}.{_q(s['schema'])}")
            coldefs = ", ".join(f"{_q(c)} varchar" for c in cols)
            cur.execute(f"create or replace table {_q(s['database'])}.{_q(s['schema'])}.{_q(s['table'])} ({coldefs})")
            if args.sample_row:
                values = ", ".join("'" + _sample_value(c).replace("'", "''") + "'" for c in cols)
                cur.execute(f"insert into {_q(s['database'])}.{_q(s['schema'])}.{_q(s['table'])} values ({values})")
        conn.close()

        build = ["build", *common, "--project-dir", str(project),
                 "--target-path", "target-fakesnow", "--log-path", str(project / "logs-fakesnow")]
        if args.select:
            build += ["--select", *args.select.split()]
        if args.exclude:
            build += ["--exclude", *args.exclude.split()]
        result = dbtRunner().invoke(build)

    rr_path = project / "target-fakesnow" / "run_results.json"
    rows = []
    if rr_path.exists():
        rr = json.loads(rr_path.read_text())
        for r in rr["results"]:
            rows.append({"node": r["unique_id"], "status": r["status"], "message": (r.get("message") or "")[:300]})
    counts = Counter(r["status"] for r in rows)
    summary.update({"success": bool(result.success), "counts": dict(counts), "workdir": str(workdir),
                    "failures": [r for r in rows if r["status"] in ("error", "fail")]})
    print(f"\nfakesnow dbt build: {dict(counts)} success={result.success}")
    for r in summary["failures"]:
        print(f"  {r['status'].upper():5} {r['node']}: {' '.join(r['message'].split())[:240]}")
    if summary["stub_tables_without_columns"]:
        print(f"  source tables with no inferred columns: {summary['stub_tables_without_columns']}")
    if args.json_out:
        args.json_out.write_text(json.dumps(summary, indent=2))
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
