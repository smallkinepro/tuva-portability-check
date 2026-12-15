"""Warehouse targets: adapter, grammar names, and a dummy (never used) profile."""

from __future__ import annotations

TARGETS: dict[str, dict] = {
    "snowflake": {
        "adapter": "snowflake", "sqlglot": "snowflake", "sqlfluff": "snowflake",
        "profile": {"type": "snowflake", "account": "offline", "user": "offline", "password": "offline",
                    "database": "OFFLINE", "warehouse": "OFFLINE", "schema": "PUBLIC"},
    },
    "bigquery": {
        "adapter": "bigquery", "sqlglot": "bigquery", "sqlfluff": "bigquery",
        "profile": {"type": "bigquery", "method": "oauth", "project": "offline-project", "dataset": "offline"},
    },
    "redshift": {
        "adapter": "redshift", "sqlglot": "redshift", "sqlfluff": "redshift",
        "profile": {"type": "redshift", "host": "offline.invalid", "port": 5439, "user": "offline",
                    "password": "offline", "dbname": "offline", "schema": "public"},
    },
    "databricks": {
        "adapter": "databricks", "sqlglot": "databricks", "sqlfluff": "databricks",
        "profile": {"type": "databricks", "host": "offline.invalid", "http_path": "/sql/1.0/warehouses/offline",
                    "token": "offline", "catalog": "offline", "schema": "offline"},
    },
    "fabric": {
        "adapter": "fabric", "sqlglot": "tsql", "sqlfluff": "tsql",
        "profile": {"type": "fabric", "driver": "ODBC Driver 18 for SQL Server", "server": "offline.invalid",
                    "port": 1433, "database": "offline", "schema": "dbo", "authentication": "sql",
                    "user": "offline", "password": "offline"},
    },
    "sqlserver": {
        "adapter": "sqlserver", "sqlglot": "tsql", "sqlfluff": "tsql",
        "profile": {"type": "sqlserver", "driver": "ODBC Driver 18 for SQL Server", "server": "offline.invalid",
                    "port": 1433, "database": "offline", "schema": "dbo", "user": "offline", "password": "offline"},
    },
    "duckdb": {
        "adapter": "duckdb", "sqlglot": "duckdb", "sqlfluff": "duckdb",
        "profile": {"type": "duckdb", "path": ":memory:", "schema": "main"},
    },
    "postgres": {
        "adapter": "postgres", "sqlglot": "postgres", "sqlfluff": "postgres",
        "profile": {"type": "postgres", "host": "offline.invalid", "port": 5432, "user": "offline",
                    "password": "offline", "dbname": "offline", "schema": "public"},
    },
}

# The six warehouses Tuva Core supports. sqlserver and postgres are opt-in extras.
DEFAULT_TARGETS = ["snowflake", "bigquery", "redshift", "databricks", "fabric", "duckdb"]
