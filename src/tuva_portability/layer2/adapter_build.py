"""Run "dbt build" on a real adapter pointed at a free local engine (CI only).

Used for the experimental Layer 2 jobs:
  fabric  dbt-fabric against a SQL Server 2022 container with a case-sensitive
          collation. Runs the fabric__ dispatch branch on SQL Server, which is
          not Fabric Warehouse (types, DDL and some syntax differ both ways).
  spark   dbt-spark method: session with Delta. Runs spark__/default__
          macros, not databricks__, so it is evidence about Spark SQL only.

The profile comes from a YAML file (--profile-file) so CI can keep connection
details in the workflow. Empty VARCHAR source tables are created first with a
run-operation, from columns inferred out of an offline compile (stubs.py).

  python -m tuva_portability.layer2.adapter_build REPO --target fabric \
      --profile-file profile.yml [--select ...] [--vars ...] [--json-out FILE]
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

from ..compile import _env, prepare_workdir, profile_name
from .stubs import infer_source_columns

SQLGLOT = {"fabric": "tsql", "sqlserver": "tsql", "spark": "spark", "databricks": "databricks",
           "postgres": "postgres", "duckdb": "duckdb", "snowflake": "snowflake"}

STUB_MACRO = """{% macro _tuva_portability_create_stubs(stubs, with_database=true) %}
  {% for s in stubs %}
    {% set rel = api.Relation.create(database=(s['database'] if with_database else none), schema=s['schema'], identifier=s['table']) %}
    {% do adapter.create_schema(rel) %}
    {% do run_query('drop table if exists ' ~ rel) %}
    {% set cols = s['columns'] or ['_stub'] %}
    {% set ddl %}
      create table {{ rel }} ({% for c in cols %}{{ adapter.quote(c) }} {{ dbt.type_string() }}{{ "," if not loop.last }}{% endfor %})
    {% endset %}
    {% do run_query(ddl) %}
    {{ log("stub table " ~ rel ~ " (" ~ cols | length ~ " columns)", info=True) }}
  {% endfor %}
{% endmacro %}
"""


def _run(cmd, cwd, check=False):
    proc = subprocess.run(cmd, cwd=cwd, env=_env(), capture_output=True, text=True)
    sys.stdout.write(proc.stdout[-4000:])
    sys.stderr.write(proc.stderr[-2000:])
    if check and proc.returncode != 0:
        raise SystemExit(f"failed: {' '.join(cmd[:6])} ...")
    return proc


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="adapter_build")
    p.add_argument("path", type=Path)
    p.add_argument("--target", required=True, help="adapter type, e.g. fabric or spark")
    p.add_argument("--profile-file", type=Path, required=True, help="YAML mapping for one dbt output")
    p.add_argument("--project-dir", default=".")
    p.add_argument("--select")
    p.add_argument("--exclude")
    p.add_argument("--vars")
    p.add_argument("--no-source-database", action="store_true", help="create stubs as schema.table (Spark has no databases)")
    p.add_argument("--workdir", type=Path)
    p.add_argument("--json-out", type=Path)
    args = p.parse_args(argv)

    workdir = (args.workdir or Path(tempfile.mkdtemp(prefix=f"tuva-{args.target}-"))).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    project = prepare_workdir(args.path.resolve(), workdir) / args.project_dir
    profiles = workdir / "profiles"
    profiles.mkdir(exist_ok=True)
    output = yaml.safe_load(args.profile_file.read_text())
    (profiles / "profiles.yml").write_text(yaml.safe_dump(
        {profile_name(project): {"target": args.target, "outputs": {args.target: output}}}, sort_keys=False))
    proj = yaml.safe_load((project / "dbt_project.yml").read_text())
    macro_dir = project / (proj.get("macro-paths") or ["macros"])[0]
    macro_dir.mkdir(parents=True, exist_ok=True)
    (macro_dir / "_tuva_portability_stubs.sql").write_text(STUB_MACRO)

    dbt = [sys.executable, "-m", "dbt.cli.main"]
    common = ["--profiles-dir", str(profiles), "--target", args.target]
    if args.vars:
        common += ["--vars", args.vars]
    _run([*dbt, "deps", *common], project, check=True)
    _run([sys.executable, "-m", "tuva_portability.offline_dbt", output["type"], "compile", *common,
          "--no-populate-cache", "--target-path", "target-stubs"], project)
    manifest = json.loads((project / "target-stubs" / "manifest.json").read_text())
    stubs = [{"database": k[0], "schema": k[1], "table": k[2], "columns": v}
             for k, v in sorted(infer_source_columns(manifest, SQLGLOT.get(output["type"], output["type"])).items())]
    op = _run([*dbt, "run-operation", "_tuva_portability_create_stubs", *common, "--args",
               json.dumps({"stubs": stubs, "with_database": not args.no_source_database})], project)
    if op.returncode != 0:
        print(f"{args.target}: creating source stub tables failed; not building")
        return 1
    build = [*dbt, "build", *common, "--target-path", "target-build"]
    if args.select:
        build += ["--select", *args.select.split()]
    if args.exclude:
        build += ["--exclude", *args.exclude.split()]
    proc = _run(build, project)
    rr_path = project / "target-build" / "run_results.json"
    rows = []
    if rr_path.exists():
        for r in json.loads(rr_path.read_text())["results"]:
            rows.append({"node": r["unique_id"], "status": r["status"], "message": (r.get("message") or "")[:300]})
    counts = Counter(r["status"] for r in rows)
    summary = {"target": args.target, "stubs_created": op.returncode == 0, "success": proc.returncode == 0,
               "counts": dict(counts), "failures": [r for r in rows if r["status"] in ("error", "fail")]}
    print(f"\n{args.target} dbt build: {dict(counts)} success={proc.returncode == 0}")
    for r in summary["failures"]:
        print(f"  {r['status'].upper():5} {r['node']}: {' '.join(r['message'].split())[:240]}")
    if args.json_out:
        args.json_out.write_text(json.dumps(summary, indent=2))
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
