"""Run dbt against a warehouse adapter without ever opening a connection.

dbt compile only needs a live warehouse for introspection: run_query(),
adapter.get_columns_in_relation(), adapter.get_relation() and friends. This
module patches those entry points on the adapter class (and the connection
manager underneath it) so they answer as if the target were an empty
warehouse: no relations exist, every query returns an empty result set. dbt's
own Jinja then renders each adapter's real dispatched macros, so the compiled
SQL is what that warehouse would receive, minus anything that depends on live
metadata.

When $TUVA_PORTABILITY_COLUMNS points at a JSON column map (built by
compile.build_column_map from an earlier pass), get_columns_in_relation answers
with the columns a project model is known to produce instead of an empty list,
so macros such as dbt_utils.union_relations and Tuva's extension-column
passthrough render the way they would against a built warehouse.

Every introspective call is recorded with the node that made it, so the report
can say which compiled models rest on the "empty warehouse" assumption.

Run as: python -m tuva_portability.offline_dbt <adapter_type> <dbt args...>
Writes the introspection log to $TUVA_PORTABILITY_INTROSPECTION_LOG (JSON lines).
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import threading

_LOG_PATH = os.environ.get("TUVA_PORTABILITY_INTROSPECTION_LOG")
_lock = threading.Lock()


class OfflineConnectionError(RuntimeError):
    """Raised if anything still tries to open a real warehouse connection."""


def _record(kind: str, detail: str) -> None:
    node = None
    try:
        from dbt.adapters.contracts.connection import Connection  # noqa: F401

        node = threading.current_thread().name
    except Exception:  # pragma: no cover - defensive only
        pass
    entry = {"kind": kind, "detail": detail[:300], "thread": node}
    if _LOG_PATH:
        with _lock, open(_LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")


def _empty_table():
    from dbt_common.clients.agate_helper import empty_table

    return empty_table()


def _response():
    from dbt.adapters.contracts.connection import AdapterResponse

    return AdapterResponse(_message="OFFLINE", rows_affected=0)


def _current_node(adapter) -> str:
    try:
        conn = adapter.connections.get_if_exists()
        return conn.name if conn is not None else "?"
    except Exception:
        return "?"


def _load_columns() -> dict:
    path = os.environ.get("TUVA_PORTABILITY_COLUMNS")
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


STRING_TYPE = {"bigquery": "STRING", "snowflake": "VARCHAR", "databricks": "string", "spark": "string"}


def _lookup(columns: dict, relation) -> list[str] | None:
    ident = str(getattr(relation, "identifier", "") or "").lower()
    schema = str(getattr(relation, "schema", "") or "").lower()
    candidates = columns.get(ident) or []
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]["columns"]
    best = None
    for cand in candidates:
        suffix = (cand.get("schema") or "").lower()
        if suffix and schema.endswith(suffix) and (best is None or len(suffix) > len(best.get("schema") or "")):
            best = cand
    if best is None:
        best = next((c for c in candidates if not c.get("schema")), None)
    return best["columns"] if best else None


def patch_adapter(adapter_type: str) -> None:
    known_columns = _load_columns()
    plugin_module = importlib.import_module(f"dbt.adapters.{adapter_type}")
    adapter_cls = plugin_module.Plugin.adapter
    conn_cls = adapter_cls.ConnectionManager

    def execute(self, sql, auto_begin=False, fetch=False, limit=None):
        _record("execute", f"{_current_node(self)}: {' '.join(str(sql).split())}")
        return _response(), _empty_table()

    def get_columns_in_relation(self, relation):
        names = _lookup(known_columns, relation)
        if names is None:
            _record("get_columns_in_relation", f"{_current_node(self)}: {relation}")
            return []
        dtype = STRING_TYPE.get(adapter_type, "varchar")
        return [self.Column.create(name, dtype) for name in names]

    def get_relation(self, database, schema, identifier, *args, **kwargs):
        _record("get_relation", f"{_current_node(self)}: {database}.{schema}.{identifier}")
        return None

    def list_relations_without_caching(self, schema_relation, *args, **kwargs):
        _record("list_relations", f"{_current_node(self)}: {schema_relation}")
        return []

    def list_schemas(self, database, *args, **kwargs):
        _record("list_schemas", f"{_current_node(self)}: {database}")
        return []

    def check_schema_exists(self, database, schema, *args, **kwargs):
        _record("check_schema_exists", f"{_current_node(self)}: {database}.{schema}")
        return False

    for name, fn in {
        "execute": execute,
        "get_columns_in_relation": get_columns_in_relation,
        "get_relation": get_relation,
        "list_relations_without_caching": list_relations_without_caching,
        "list_schemas": list_schemas,
        "check_schema_exists": check_schema_exists,
    }.items():
        if hasattr(adapter_cls, name):
            setattr(adapter_cls, name, fn)

    # Belt and braces: nothing below the adapter may reach the network.
    def refuse_open(cls, connection):
        raise OfflineConnectionError(
            f"offline mode: {adapter_type} tried to open a connection for {connection.name}"
        )

    conn_cls.open = classmethod(refuse_open)

    def add_query(self, sql, *args, **kwargs):
        _record("add_query", " ".join(str(sql).split()))
        raise OfflineConnectionError("offline mode: low-level add_query reached")

    if hasattr(conn_cls, "add_query"):
        conn_cls.add_query = add_query

    def close(cls, connection):
        # A never-opened connection has a lazy handle; touching it would connect.
        connection.state = "closed"
        return connection

    conn_cls.close = classmethod(close)

    # Transactions are no-ops when nothing is connected.
    for name in ("begin", "commit", "rollback_if_open", "add_begin_query", "add_commit_query"):
        if hasattr(conn_cls, name):
            setattr(conn_cls, name, lambda self, *a, **k: None)


def main(argv: list[str]) -> int:
    adapter_type, dbt_args = argv[0], argv[1:]
    patch_adapter(adapter_type)
    from dbt.cli.main import dbtRunner

    result = dbtRunner().invoke(dbt_args)
    if result.exception is not None:
        print(f"offline_dbt: {type(result.exception).__name__}: {result.exception}", file=sys.stderr)
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
