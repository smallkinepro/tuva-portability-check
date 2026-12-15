from tuva_portability.sqlcheck import check_node


def run(code, target="duckdb", dialect="duckdb", fluff=False):
    return check_node({"uid": "m", "code": code, "target": target, "sqlglot": dialect, "sqlfluff": dialect,
                       "sqlfluff_enabled": fluff, "nullable_concat": True, "unknown_function": []})


def rules(findings):
    return {f["rule"] for f in findings}


def test_tsql_rejects_array_subscript():
    found = run("select cast(string_split(n, ' ')[1] as varchar(4000)) as f from t", "fabric", "tsql")
    assert "sqlglot_parse" in rules(found)


def test_sqlfluff_tsql_rejects_trailing_comma():
    found = run("select a, b, from t\n", "fabric", "tsql", fluff=True)
    assert "sqlfluff_parse" in rules(found)


def test_nullable_concat_flags_bare_columns_only():
    found = run("select cast(a as varchar) || '-' || coalesce(b, '') as k from t")
    nc = [f for f in found if f["rule"] == "nullable_concat"]
    assert len(nc) == 1 and "1 part" in nc[0]["message"] and "column k" in nc[0]["message"]
    assert run("select coalesce(a, '') || '-' || coalesce(b, '') as k from t") == []


def test_concat_function_only_matters_where_it_propagates_null():
    sql = "select concat(a, '-', b) as k from t"
    assert "nullable_concat" in rules(run(sql, "bigquery", "bigquery"))
    assert "nullable_concat" not in rules(run(sql, "postgres", "postgres"))


def test_ephemeral_ctes_are_skipped():
    sql = "with __dbt__cte__s as (select a || b as k from t) select k from __dbt__cte__s"
    assert "nullable_concat" not in rules(run(sql))


def test_unknown_function_reports_duckdb_only_call_on_snowflake():
    found = run("select string_split(n, ' ') as f from t", "snowflake", "snowflake")
    assert any(f["rule"] == "unknown_function" and "string_split" in f["message"] for f in found)
