"""End to end: offline compile for every target, then parse and lint. Needs the [adapters] extra."""

import json
import shutil
import sys

import pytest

from tuva_portability.cli import main

pytestmark = pytest.mark.dbt

ALL = "snowflake,bigquery,redshift,databricks,fabric,sqlserver,duckdb,postgres"


def check(fixture, tmp_path):
    out = tmp_path / "report.json"
    code = main(["check", str(fixture), "--targets", ALL, "--workdir", str(tmp_path / "work"),
                 "--json-out", str(out), "--dbt-python", sys.executable])
    return code, json.loads(out.read_text())


@pytest.mark.skipif(shutil.which("git") is None, reason="dbt needs git for deps")
def test_prefix_fixture_fails_with_expected_findings(fixtures, tmp_path):
    code, report = check(fixtures / "epic_prefix", tmp_path)
    assert code == 1
    assert all(r["status"] == "ok" for r in report["compile"].values()), report["compile"]
    hits = {(f["path"], f["rule"]) for f in report["findings"]}
    for expected in [
        ("models/final/practitioner.sql", "string_split"),
        ("models/final/practitioner.sql", "array_index"),
        ("models/final/practitioner.sql", "sqlglot_parse"),
        ("models/final/practitioner.sql", "unknown_function"),
        ("models/staging/stg_epic__clarity_ser.sql", "trailing_comma"),
        ("models/staging/stg_epic__clarity_ser.sql", "sqlfluff_parse"),
        ("models/final/lab_result.sql", "concat"),
        ("models/final/lab_result.sql", "nullable_concat"),
    ]:
        assert expected in hits, expected
    tsql = [f for f in report["findings"] if f["rule"] == "sqlglot_parse"]
    assert set(tsql[0]["targets"]) == {"fabric", "sqlserver"}


@pytest.mark.skipif(shutil.which("git") is None, reason="dbt needs git for deps")
def test_fixed_fixture_passes(fixtures, tmp_path):
    code, report = check(fixtures / "epic_fixed", tmp_path)
    errors = [f for f in report["findings"] if f["severity"] == "error"]
    assert code == 0, errors
    assert all(r["status"] == "ok" for r in report["compile"].values())
