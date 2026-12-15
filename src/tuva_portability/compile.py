"""Layer 1a: compile a dbt project for every target without a warehouse."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .targets import TARGETS

PKG_PARENT = str(Path(__file__).resolve().parents[1])
COPY_IGNORE = shutil.ignore_patterns(
    ".git", "target", "target-*", "logs", "logs-*", "dbt_packages", "dbt_internal_packages",
    "node_modules", "venv", ".venv", "*.duckdb", "*.duckdb.wal", "__pycache__",
)


@dataclass
class TargetResult:
    target: str
    status: str  # ok | failed | adapter-missing
    seconds: float = 0.0
    error: str = ""
    nodes: dict[str, dict] = field(default_factory=dict)
    compiled_files: int = 0
    introspection: dict[str, list[str]] = field(default_factory=dict)


def prepare_workdir(repo: Path, workdir: Path) -> Path:
    dest = workdir / "repo"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(repo, dest, ignore=COPY_IGNORE, symlinks=True)
    return dest


def profile_name(project: Path) -> str:
    with open(project / "dbt_project.yml", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return str(data.get("profile") or "default")


def project_name(project: Path) -> str:
    with open(project / "dbt_project.yml", encoding="utf-8") as handle:
        return str((yaml.safe_load(handle) or {}).get("name"))


def write_profiles(dest: Path, profile: str, targets: list[str], threads: int = 4) -> Path:
    outputs = {}
    for t in targets:
        p = dict(TARGETS[t]["profile"])
        p.setdefault("threads", threads)
        outputs[t] = p
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "profiles.yml").write_text(yaml.safe_dump({profile: {"target": targets[0], "outputs": outputs}}, sort_keys=False))
    return dest


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = PKG_PARENT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")
    env["DBT_USE_COLORS"] = "false"
    return env


def run_deps(project: Path, profiles: Path, python: str, target: str) -> tuple[bool, str]:
    proc = subprocess.run(
        [python, "-m", "tuva_portability.offline_dbt", TARGETS[target]["adapter"], "deps",
         "--profiles-dir", str(profiles), "--target", target],
        cwd=project, env=_env(), capture_output=True, text=True,
    )
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-3000:]


def _tail_error(text: str) -> str:
    lines = [l for l in text.splitlines() if l.strip()]
    keep = [l for l in lines if "rror" in l or "offline_dbt" in l or "No module" in l]
    return "\n".join((keep or lines)[-8:])[-1500:]


def compile_target(project: Path, profiles: Path, target: str, python: str, extra: list[str], packages: list[str],
                   columns: Path | None = None, suffix: str = "") -> TargetResult:
    adapter = TARGETS[target]["adapter"]
    tdir = f"target-{target}{suffix}"
    log = project / f"introspection-{target}{suffix}.jsonl"
    if log.exists():
        log.unlink()
    env = _env()
    env["TUVA_PORTABILITY_INTROSPECTION_LOG"] = str(log)
    if columns is not None:
        env["TUVA_PORTABILITY_COLUMNS"] = str(columns)
    start = time.time()
    proc = subprocess.run(
        [python, "-m", "tuva_portability.offline_dbt", adapter, "compile",
         "--profiles-dir", str(profiles), "--target", target, "--no-populate-cache",
         "--target-path", tdir, "--log-path", f"logs-{target}{suffix}", *extra],
        cwd=project, env=env, capture_output=True, text=True,
    )
    result = TargetResult(target=target, status="ok", seconds=round(time.time() - start, 1))
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        missing = "No module named 'dbt.adapters." in output or f"Could not find adapter type {adapter}" in output
        result.status = "adapter-missing" if missing else "failed"
        result.error = _tail_error(output)
    manifest = project / tdir / "manifest.json"
    if manifest.exists():
        result.nodes = collect_nodes(json.loads(manifest.read_text()), packages)
    compiled_dir = project / tdir / "compiled"
    result.compiled_files = sum(1 for _ in compiled_dir.rglob("*.sql")) if compiled_dir.exists() else 0
    if log.exists():
        for line in log.read_text().splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            node, _, what = entry["detail"].partition(": ")
            result.introspection.setdefault(node, []).append(f"{entry['kind']}({what})")
    return result


def collect_nodes(manifest: dict, packages: list[str]) -> dict[str, dict]:
    nodes = {}
    for uid, node in manifest.get("nodes", {}).items():
        rtype = node.get("resource_type")
        if node.get("package_name") not in packages:
            continue
        if rtype == "test" and node.get("test_metadata"):
            continue  # generic tests: dbt-generated SQL from macros
        if rtype not in ("model", "snapshot", "analysis", "test"):
            continue
        code = node.get("compiled_code")
        if not code:
            continue
        nodes[uid] = {
            "path": node.get("original_file_path"),
            "package": node.get("package_name"),
            "materialized": (node.get("config") or {}).get("materialized"),
            "code": code,
        }
    return nodes


def _output_columns(code: str) -> list[str] | None:
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(code, read="duckdb")
    except Exception:
        return None
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if isinstance(tree, exp.Union):
        select = tree.find(exp.Select)
    if select is None:
        return None
    if any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star)) for e in select.expressions):
        return None
    names = [n for n in select.named_selects if n]
    return names or None


def build_column_map(project: Path, target_dir: str, dest: Path) -> int:
    """Map relation identifier -> output columns, from one pass's compiled SQL."""
    manifest = json.loads((project / target_dir / "manifest.json").read_text())
    columns: dict[str, list[dict]] = {}
    for node in manifest.get("nodes", {}).values():
        if node.get("resource_type") not in ("model", "snapshot", "seed"):
            continue
        names = None
        if node.get("compiled_code"):
            names = _output_columns(node["compiled_code"])
        if names is None and node.get("columns"):
            names = list(node["columns"])
        if not names:
            continue
        ident = str(node.get("alias") or node.get("name")).lower()
        columns.setdefault(ident, []).append({"schema": (node.get("config") or {}).get("schema") or "", "columns": names})
    dest.write_text(json.dumps(columns))
    return len(columns)


def compile_all(project: Path, profiles: Path, targets: list[str], python: str, extra: list[str],
                packages: list[str], jobs: int, column_passes: int = 2, log=print) -> dict[str, TargetResult]:
    columns = None
    if column_passes > 0:
        seed_target = "duckdb" if "duckdb" in targets else targets[0]
        columns = project / "portability-columns.json"
        for i in range(column_passes):
            res = compile_target(project, profiles, seed_target, python, extra, packages,
                                 columns if i else None, suffix=f"-columns{i}")
            if not (project / f"target-{seed_target}-columns{i}" / "manifest.json").exists():
                log(f"column pass {i + 1} failed on {seed_target}; continuing with empty-warehouse answers")
                columns = None
                break
            count = build_column_map(project, f"target-{seed_target}-columns{i}", columns)
            log(f"column pass {i + 1} on {seed_target}: {count} relations with known columns ({res.status})")
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {t: pool.submit(compile_target, project, profiles, t, python, extra, packages, columns) for t in targets}
        return {t: f.result() for t, f in futures.items()}


def default_python() -> str:
    return sys.executable
