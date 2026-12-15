from pathlib import Path

from tuva_portability.config import load_config
from tuva_portability.lint import lint_repo, lint_text, views
from tuva_portability.upstream import run_upstream


def rules_hit(findings):
    return sorted({f.rule for f in findings})


def test_views_blank_jinja_comments_and_strings():
    text = "select {{ x }}[1], 'a || b' -- nvl(\nfrom t"
    v = views(text)
    assert "nvl" not in v["sql"] and "||" not in v["sql"]
    assert "J[1]" in v["sql"]  # a Jinja value followed by a subscript still reads as indexed
    assert len(v["sql"]) == len(text)


def test_prefix_practitioner_is_flagged(fixtures):
    cfg = load_config(fixtures / "epic_prefix")
    path = "models/final/practitioner.sql"
    found = lint_text(path, (fixtures / "epic_prefix" / path).read_text(), cfg)
    assert {"string_split", "array_index", "array_length"} <= set(rules_hit(found))
    assert all(f.severity == "error" for f in found)


def test_trailing_comma_and_raw_concat(fixtures):
    cfg = load_config(fixtures / "epic_prefix")
    found, _ = lint_repo(fixtures / "epic_prefix", cfg)
    hits = {(f.path, f.rule) for f in found}
    assert ("models/staging/stg_epic__clarity_ser.sql", "trailing_comma") in hits
    assert ("models/final/lab_result.sql", "concat") in hits


def test_fixed_fixture_is_clean(fixtures):
    cfg = load_config(fixtures / "epic_fixed")
    found, _ = lint_repo(fixtures / "epic_fixed", cfg)
    assert [f.describe() for f in found if f.severity == "error"] == []


def test_jinja_before_from_is_not_a_trailing_comma():
    cfg = load_config(Path("."))
    found = lint_text("models/x.sql", "select a,\n  {{ dbt_utils.star(ref('y')) }}\nfrom t", cfg)
    assert "trailing_comma" not in rules_hit(found)


def test_line_and_file_pragmas():
    cfg = load_config(Path("."))
    assert lint_text("models/x.sql", "select string_split(a, ' ') from t -- portability: allow(string_split)", cfg) == []
    assert lint_text("models/x.sql", "select string_split(a, ' ') from t -- tuva-lint: allow(all)", cfg) == []
    text = "-- portability: allow-file(string_split)\nselect string_split(a, ' ') from t"
    assert lint_text("models/x.sql", text, cfg) == []


def test_adapter_prefixed_macros_are_exempt():
    cfg = load_config(Path("."))
    text = "{% macro duckdb__first(x) %}string_split({{ x }}, ' ')[1]{% endmacro %}"
    assert lint_text("macros/first.sql", text, cfg) == []


def test_config_ignore_and_disable(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "m.sql").write_text("select a, from t\nselect string_split(a, ' ') from t\n")
    (tmp_path / ".tuva-portability.yml").write_text(
        "disable: [trailing_comma]\nignore:\n  - rule: string_split\n    paths: ['models/*']\n    reason: test\n")
    found, _ = lint_repo(tmp_path, load_config(tmp_path))
    assert found == []


def test_jinja_in_sql_comment():
    cfg = load_config(Path("."))
    found = lint_text("models/x.sql", "select a -- {{ sha_hash_512('a') }}\nfrom t", cfg)
    assert "jinja_in_sql_comment" in rules_hit(found)


def test_upstream_tuva_lint_runs_vendored(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "m.sql").write_text("select nvl(a, b) || c as x from t qualify 1 = 1\n")
    cfg = load_config(tmp_path)
    found, source = run_upstream(tmp_path, cfg, {})
    assert "vendored" in source
    assert {"nvl", "pipe_concat", "qualify"} <= set(rules_hit(found))
    assert all(f.layer == "tuva-lint" for f in found)
