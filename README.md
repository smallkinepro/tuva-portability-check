# tuva-portability-check

Offline checks that catch SQL in a Tuva Project dbt repo that would break on
Snowflake, BigQuery, Redshift, Databricks or Fabric, without access to any of
those warehouses. It is built for Tuva Core, the connector repos and anything
else that depends on ``the_tuva_project``.

Private to smallkinepro. Nothing here is published upstream.

## How to use

### 1. Quick start

Clone this repo and the Tuva dbt repo you want to check, side by side:

```bash
git clone https://github.com/smallkinepro/tuva-portability-check.git
git clone --branch upgrade-tuva-1.0 https://github.com/smallkinepro/tuva_epic_connector.git

cd tuva-portability-check
python -m venv .venv && . .venv/bin/activate
pip install -e ".[adapters]"     # dbt-core 1.12 and the 8 warehouse adapters

tuva-portability check ../tuva_epic_connector
```

Exit code:

- `0`: no errors (warnings and info may still be listed).
- `1`: at least one error, or a target failed to compile offline. Use `--fail-on warning` to also fail on warnings, or `--fail-on never` to always exit 0.

Other commands:

```bash
tuva-portability check ../tuva_epic_connector --targets all --md-out report.md --json-out report.json
tuva-portability check ../tuva_epic_connector --lint-only   # source lint only, no dbt needed
tuva-portability rules                                      # list the extra lint rules
```

The checked repo is never modified. More options are listed under [Quick start](#quick-start) below.

### 2. Reading the report

The text report is printed to the terminal. Progress lines from the column passes go to stderr. `--md-out` writes a Markdown table and `--json-out` writes every finding as JSON.

Each finding has a severity:

- **error**: SQL that fails on at least one supported warehouse, or a compile or parse failure. Fails the run by default.
- **warning**: likely portability problem that depends on the data or the warehouse, such as concatenating parts that can be null.
- **info**: worth knowing but usually fine, such as `dbt_utils` references. Hidden unless you pass `--show-info`.

To suppress a finding, add `.tuva-portability.yml` to the checked repo (or pass `--config FILE`):

```yaml
ignore:
  - rule: nullable_concat
    paths: ["models/final/lab_result.sql", "models/intermediate/**"]
severity:
  trim: info        # keep the finding but stop counting it as a warning
```

Line and file pragmas are listed under [Suppressing findings](#suppressing-findings).

### 3. Optional Layer 2: local stand-ins

Run these after Layer 1 is clean. They build the project on a free local engine.

```bash
# Snowflake stand-in (fakesnow, in process)
pip install -e ".[fakesnow]"
python -m tuva_portability.layer2.fakesnow_build ../tuva_epic_connector --select package:epic_connector --sample-row

# Spark session stand-in (experimental; needs Java) and SQL Server stand-in
# (experimental; needs Docker and the ODBC driver). Both run in this repo's CI:
# see .github/workflows/ci.yml. Locally:
python -m tuva_portability.layer2.adapter_build ../tuva_epic_connector --target spark --profile-file spark-profile.yml --no-source-database --vars '{input_database: null}' --select package:epic_connector
python -m tuva_portability.layer2.adapter_build ../tuva_epic_connector --target sqlserver --profile-file sqlserver-profile.yml --select package:epic_connector
```

A profile file is a YAML mapping for one dbt output. The CI workflow shows both. Details: [Layer 2: local stand-ins](#layer-2-local-stand-ins).

### 4. In another repo's GitHub Actions

This repo is private, so the workflow needs read access to it (for example a token stored as a secret with read access to `smallkinepro/tuva-portability-check`).

```yaml
name: portability
on: [push, pull_request]
jobs:
  portability:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install "tuva-portability-check[adapters] @ git+https://x-access-token:${{ secrets.TPC_TOKEN }}@github.com/smallkinepro/tuva-portability-check.git"
      - run: tuva-portability check . --md-out portability.md
      - run: cat portability.md >> "$GITHUB_STEP_SUMMARY"
        if: always()
```

### 5. Worked example: Epic connector, upgrade-tuva-1.0

```bash
git clone --branch upgrade-tuva-1.0 https://github.com/smallkinepro/tuva_epic_connector.git
cd tuva-portability-check && . .venv/bin/activate
tuva-portability check ../tuva_epic_connector --targets all
echo $?
```

Result on head `0d5e6ae`: all 8 targets compile offline, and the report ends with

```
Source files linted: 45. Findings: 0 error, 10 warning, 3 info
```

so the exit code is 0. The warnings are nullable concatenations in four key columns and raw `trim()` in `patient.sql`. With `--fail-on warning` the exit code is 1.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[adapters]"          # dbt-core 1.12 + 8 adapters, sqlglot, sqlfluff
tuva-portability check /path/to/repo   # all layers, default 6 targets
tuva-portability check /path/to/repo --targets all --md-out report.md --json-out report.json
tuva-portability check /path/to/repo --lint-only   # no dbt needed: pip install -e .
tuva-portability rules                 # list the extra rules
```

Exit code is 1 when any finding is at or above `--fail-on` (default `error`), or a
target fails to compile. `--fail-on never` makes it report-only.

Useful options: `--project-dir integration_tests` (Tuva Core), `--packages
the_tuva_project` (which dbt packages' nodes to check; default is the root
project), `--vars`, `--select`, `--no-sqlfluff`, `--no-upstream-lint`,
`--workdir DIR` (keep the compiled SQL), `--dbt-python` (a python that has the
adapters, if the CLI runs elsewhere).

The repo being checked is never modified: the harness copies it to a work
directory (without `.git`, `target`, `logs`, `dbt_packages`) and runs dbt there.

## Layer 1: static checks

Each layer adds findings with a layer name, a rule, a severity, the source file
and the targets it applies to.

### 1a. Tuva Core's portability linter (`tuva-lint/*`)

Tuva Core v1.0.0 ships `scripts/portability_lint.py` and
`scripts/portability_rules.yml`. They are vendored unmodified under
`src/tuva_portability/vendor/tuva_core/` (Apache-2.0, see its NOTICE) and run as
a library. When the checked repo has its own copy (Tuva Core itself) that copy
and its `portability_baseline.txt` are used instead, and baselined counts are
reported as info.

Severities: forbidden functions, keywords and syntax are errors, as upstream.
`wrap_required` (raw trim, left, right, greatest, least, round) is a warning and
the `dbt_utils` reference rule is info, because connector repos legitimately
depend on dbt_utils. Override per rule with `severity:` in `.tuva-portability.yml`.

What it catches (upstream rules): iff, decode, nvl, isnull, ifnull, charindex,
position, getdate, datediff, dateadd, date_trunc, extract, to_char, to_date,
try_cast, safe_cast, listagg, string_agg, group_concat, array_agg, substr, len,
regexp_*; qualify, ilike, current_date, current_timestamp; `||` and `::`;
dbt_utils; the wrap_required functions.

### 1b. Extra lint rules (`lint/*`, `src/tuva_portability/rules.yml`)

Only what the upstream linter does not cover. Each rule is commented with its
origin.

| Rule | Origin | Catches |
| --- | --- | --- |
| string_split, str_split, split, split_part, array_length, list_extract, unnest, ... | Epic practitioner fix (d14da00) | DuckDB/Postgres-only splitting and array functions |
| array_index | Epic practitioner fix | `x[1]` subscripts (1-based vs 0-based vs no arrays) |
| trailing_comma | Epic staging fix (d862aa6) | `a, from` and `a, )` |
| concat (warning) | Epic key fix (9852460) | raw `concat()`: null and type handling differ |
| jinja_in_sql_comment | Epic sha_hash_512 fix | `-- {{ ... }}` still renders into the SQL |
| boolean_literal (warning), quoted_boolean_var (warning) | Tuva AGENTS.md | `true/false` (none on Fabric; public flags are 1/0), comparing feature vars directly |
| date_diff, timestampdiff, months_between, age, date_add, date_sub, add_months, date_part, last_day, strftime, strptime, to_timestamp, convert, try_convert, ... | dialect docs | date math and formatting outside dbt macros |
| interval, limit, top, rlike, lateral, pivot, unpivot | dialect docs | keywords missing on one or more targets |
| typed_date_literal, nulls_ordering, distinct_on, group_by_all, star_exclude, double_quoted_string | dialect docs | syntax missing or meaning something else on a target |
| md5, sha2, hash, uuid, random, read_csv, ... | dialect docs | functions that differ or are non-deterministic |

The SQL rules read the file with Jinja, comments and string contents blanked,
so anything already routed through a macro passes. Adapter-prefixed macro
bodies (`{% macro snowflake__x() %}`) and `macros/cross_database_utils/` are the
dialect layer and are exempt.

### 1c. Offline compile per target (`compile/*`)

`dbt compile` runs once per target with the real adapter and a dummy profile.
`offline_dbt.py` patches the adapter so it never connects: `execute` and
`run_query` return an empty result, `get_relation` returns nothing, and the
connection manager refuses to open. Two DuckDB passes first learn each model's
output columns from its compiled SQL, so `get_columns_in_relation` answers with
real column names (this makes `dbt_utils.union_relations` and Tuva's
extension-column passthrough render as they would on a built warehouse).
Introspection that could not be answered is reported as info.

| Target | Adapter | Offline compile |
| --- | --- | --- |
| snowflake | dbt-snowflake 1.12 | works |
| bigquery | dbt-bigquery 1.12 | works (connection close also patched; the client is lazy) |
| redshift | dbt-redshift 1.11 | works |
| databricks | dbt-databricks 1.13 | works |
| fabric | dbt-fabric 1.12 | works, no ODBC driver needed |
| sqlserver | dbt-sqlserver 1.12 | works (cross-check for fabric) |
| duckdb | dbt-duckdb 1.12 | works |
| postgres | dbt-postgres 1.11 | works (Redshift's ancestor; optional) |

Default targets are Tuva Core's six; `--targets all` adds sqlserver and postgres.

### 1d. Grammar parse of the compiled SQL (`parse/*`)

Every compiled node of the checked packages (models, snapshots, analyses,
singular tests) is parsed in its target's dialect:

- `sqlglot_parse` (error): SQLGlot. Lenient, so a failure is a strong signal.
- `sqlfluff_parse` (warning): SQLFluff. Stricter on T-SQL (`||`, limit, qualify,
  trailing commas) and BigQuery subscripts. Ephemeral models are inlined, so a
  broken ephemeral model also shows up on the models that use it.

### 1e. Syntax-tree checks on the compiled SQL (`ast/*`)

- `nullable_concat` (warning): a `||` chain, or `concat()` on a warehouse where it
  returns null for any null argument, with a part that is not a literal and not
  coalesced. Reported per column with the targets where it applies.
- `unknown_function` (info): a call SQLGlot does not know in that dialect, such as
  `string_split` compiled for Snowflake. Allow-listed per dialect for what dbt's own
  macros emit.

### Suppressing findings

- Same line: `-- portability: allow(rule_a, rule_b)` (Tuva's `tuva-lint: allow(rule)`
  works too; `all` matches every rule).
- Whole file: `-- portability: allow-file(rule)`.
- Repo config `.tuva-portability.yml`:

```yaml
disable: [boolean_literal]
severity: {nullable_concat: info, trim: error}
ignore:
  - rule: nullable_concat
    paths: ["models/final/lab_result.sql"]
    targets: [databricks]          # optional
    reason: "Clarity PK columns are never null"
rules: extra-rules.yml             # add or override rules, same format as rules.yml
targets: [snowflake, bigquery, redshift, databricks, fabric, duckdb]
project_dir: integration_tests
packages: [the_tuva_project]
```

### Known gaps (Layer 1)

- Parsing is not executing. Type errors (BigQuery `concat()` of numbers, comparing
  string to int), missing functions SQLGlot happens to accept, and semantic
  differences (0- vs 1-based results, collation, null ordering, integer division,
  timestamp precision) pass unless a lint rule names them.
- SQLGlot's T-SQL dialect stands in for Fabric. Fabric-only limits (no
  nvarchar or money in tables, no recursive CTEs, limited ALTER TABLE) are not
  modelled, and Fabric accepts QUALIFY and GROUP BY ALL where SQL Server does not.
- Introspection answers come from compiled SQL with string types. Macros that
  branch on real column types or on whether a relation exists (`is_incremental()`
  is always false) compile one path only.
- Regex lint can miss SQL assembled from Jinja strings, and Jinja control blocks
  between a comma and `from` can still look like a trailing comma.
- Generic tests and other packages' nodes are compiled but not parsed unless
  named in `--packages`.

## Layer 2: local stand-ins

Execution on free local engines, after Layer 1 is green. A stand-in run is
evidence, not proof: it reports which adapter and macro branch ran.

| Warehouse | Stand-in | Status |
| --- | --- | --- |
| Snowflake | dbt-snowflake + fakesnow in-process (DuckDB underneath) | CI job `fakesnow`, gating for connector models. The full build with Tuva Core is informational: fakesnow lacks try_to_timestamp |
| Fabric | dbt-sqlserver + SQL Server 2022 container, case-sensitive collation | CI job, experimental (allowed to fail). dbt-fabric 1.12 only supports Entra ID logins, so it cannot reach a local SQL Server; dbt-sqlserver runs sqlserver__ macros and falls back to fabric__ |
| Databricks | dbt-spark `method: session` with Delta jars | CI job, experimental; runs `spark__` macros, not `databricks__` |
| BigQuery | none | static checks only (goccy/bigquery-emulator cannot run dbt build today) |
| Redshift | none | static checks only (no faithful local executor) |


### Snowflake on fakesnow

```bash
pip install -e ".[fakesnow]"
python -m tuva_portability.layer2.fakesnow_build /path/to/repo --select package:epic_connector --sample-row
python -m tuva_portability.layer2.fakesnow_build /path/to/repo --vars '{error_empty_seeds: false}'
```

- fakesnow is patched in-process. Its server mode does not work with
  dbt-snowflake because the profile cannot set protocol http.
- Source tables are created empty with VARCHAR columns inferred from the
  compiled SQL. `--sample-row` adds one synthetic row per source table (dates,
  ids and names guessed from column names), so functions run on real values.
- Tuva seeds load from S3 with COPY INTO, which fakesnow cannot run. In the work
  copy only, `snowflake__load_seed` is overridden to skip the load. Seed tables
  are still created, but empty. `--keep-cloud-seed-loads` turns this off.
- Expect DuckDB semantics. A DuckDB-only function can pass here (fakesnow runs
  `string_split` happily), which is why Layer 1 comes first.

### Fabric and Databricks (CI only)

On the Epic connector branch (connector models and tests, empty sources) the Spark
session job and the SQL Server job each pass 32 of 32 (16 models, 16 tests). Neither job proves the real warehouse: SQL Server is not
Fabric Warehouse, and Spark is not Databricks.

`python -m tuva_portability.layer2.adapter_build REPO --target fabric|spark
--profile-file profile.yml` creates empty source tables with a run-operation and
runs `dbt build`. See `.github/workflows/ci.yml` for the service container and
Spark session settings. These jobs are `continue-on-error`.

## Development

```bash
pip install -e ".[adapters,dev]"
pytest -q                   # unit tests + end-to-end offline compile of the fixtures
pytest -q -m "not dbt"      # lint and grammar tests only
```

`tests/fixtures/epic_prefix` holds the Epic connector's pre-fix practitioner name
split, trailing comma and raw concat (adapted from tuva-health/epic_connector,
Apache-2.0); `tests/fixtures/epic_fixed` holds the fixed versions. CI requires the
first to fail and the second to pass, and also checks the real
`upgrade-tuva-1.0` branch with the pre-fix practitioner model swapped in.

## Out of scope

- LocalStack.
- Databricks Free Edition.
- Redshift Serverless or any other real cloud warehouse.
- Any service that needs a sign-up, a trial, or payment.

## License

Apache-2.0. The vendored Tuva Core linter keeps its own Apache-2.0 notice.
