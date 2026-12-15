"""Source lint: portability traps in the SQL a developer wrote, before Jinja runs.

Each .sql file is read as three views that keep line positions:

  raw    the file as written.
  sql    Jinja, SQL comments and string-literal contents blanked out. A Jinja
         expression {{ ... }} leaves one "J" placeholder at its last character,
         so "{{ x }}[1]" still reads as an indexed value and
         "a, {{ col }} from" does not look like a trailing comma.
  jinja  only the Jinja tags, everything else blanked.

SQL-shaped rules (functions, keywords, patterns with view: sql) run on the sql
view, so anything already routed through a macro passes. references run on the
jinja view and on schema YAML. Rules are data (rules.yml); this module only
knows the three section shapes.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from .config import Config, Rule
from .findings import Finding

SCAN_DIRS = ("models", "macros", "tests", "snapshots", "analyses", "seeds")
EXCLUDED_DIRS = frozenset({"dbt_packages", "dbt_internal_packages", "target", "logs", ".git", "node_modules", "venv", ".venv"})
ADAPTERS = ("snowflake", "bigquery", "redshift", "databricks", "spark", "fabric", "sqlserver", "synapse", "duckdb", "postgres", "default")

JINJA_RE = re.compile(r"\{#.*?#\}|\{\{.*?\}\}|\{%.*?%\}", re.S)
ADAPTER_MACRO_RE = re.compile(
    r"\{%-?\s*macro\s+(?:" + "|".join(ADAPTERS) + r")__\w+.*?\{%-?\s*endmacro\s*-?%\}",
    re.S | re.I,
)
LINE_PRAGMA_RE = re.compile(r"(?:portability|tuva-lint):\s*allow\(([^)]*)\)", re.I)
FILE_PRAGMA_RE = re.compile(r"portability:\s*allow-file\(([^)]*)\)", re.I)


def _blank(chars: list[str], start: int, end: int) -> None:
    for i in range(start, end):
        if chars[i] != "\n":
            chars[i] = " "


def views(text: str) -> dict[str, str]:
    sql = list(text)
    jinja = [c if c == "\n" else " " for c in text]
    for m in JINJA_RE.finditer(text):
        for i in range(m.start(), m.end()):
            jinja[i] = text[i]
        _blank(sql, m.start(), m.end())
        if text.startswith("{{", m.start()):
            sql[m.end() - 1] = "J"
    # Adapter-specific macro bodies are the dialect layer: waive SQL rules there.
    for m in ADAPTER_MACRO_RE.finditer(text):
        _blank(sql, m.start(), m.end())

    s = "".join(sql)
    out = list(s)
    i, n = 0, len(s)
    while i < n:
        if s.startswith("--", i):
            j = s.find("\n", i)
            j = n if j == -1 else j
            _blank(out, i, j)
            i = j
        elif s.startswith("/*", i):
            j = s.find("*/", i + 2)
            j = n if j == -1 else j + 2
            _blank(out, i, j)
            i = j
        elif s[i] == "'":
            j = i + 1
            while j < n:
                if s[j] == "'":
                    if j + 1 < n and s[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            _blank(out, i + 1, min(j, n))
            i = j + 1
        else:
            i += 1
    return {"raw": text, "sql": "".join(out), "jinja": "".join(jinja)}


def _pragmas(text: str) -> tuple[dict[int, set[str]], set[str]]:
    per_line: dict[int, set[str]] = {}
    file_level: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for m in LINE_PRAGMA_RE.finditer(line):
            per_line.setdefault(lineno, set()).update(x.strip().lower() for x in m.group(1).split(","))
        for m in FILE_PRAGMA_RE.finditer(line):
            file_level.update(x.strip().lower() for x in m.group(1).split(","))
    return per_line, file_level


def _rule_regex(rule: Rule) -> re.Pattern:
    flags = re.I if (rule.section in ("functions", "keywords") or "i" in (rule.flags or "")) else 0
    if rule.section == "functions":
        return re.compile(r"(?<![\w.$])" + re.escape(rule.name) + r"\s*\(", flags)
    if rule.section == "keywords":
        return re.compile(r"(?<![\w.$])" + re.escape(rule.name) + r"(?![\w$])", flags)
    if rule.section == "references":
        return re.compile(r"(?<![\w.])" + re.escape(rule.name) + r"\s*\.", flags)
    return re.compile(rule.regex or r"(?!x)x", flags | re.M)


def _path_match(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in globs)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def lint_text(relpath: str, text: str, config: Config) -> list[Finding]:
    v = views(text)
    per_line, file_level = _pragmas(text)
    exempt = _path_match(relpath, config.exempt_paths)
    lines = text.splitlines()
    findings: list[Finding] = []
    for section in ("functions", "keywords", "patterns", "references"):
        for rule in config.rules_in(section):
            view = "jinja" if section == "references" else (rule.view if section == "patterns" else "sql")
            if view == "sql" and exempt:
                continue
            if rule.allowed_paths and _path_match(relpath, rule.allowed_paths):
                continue
            if rule.exclude_paths and _path_match(relpath, rule.exclude_paths):
                continue
            name = rule.name.lower()
            if name in file_level or "all" in file_level:
                continue
            for m in _rule_regex(rule).finditer(v[view]):
                line = _line_of(v[view], m.start())
                allowed = per_line.get(line, set())
                if name in allowed or "all" in allowed:
                    continue
                if config.is_ignored(rule.name, relpath):
                    continue
                findings.append(Finding(
                    layer="lint", rule=rule.name, severity=rule.severity, path=relpath, line=line,
                    message=rule.message, snippet=lines[line - 1].strip()[:160] if line - 1 < len(lines) else "",
                ))
    return findings


def lint_yaml(relpath: str, text: str, config: Config) -> list[Finding]:
    findings: list[Finding] = []
    for rule in config.rules_in("references"):
        if rule.exclude_paths and _path_match(relpath, rule.exclude_paths):
            continue
        for m in _rule_regex(rule).finditer(text):
            line = _line_of(text, m.start())
            if config.is_ignored(rule.name, relpath):
                continue
            findings.append(Finding("lint", rule.name, rule.severity, relpath, line, rule.message,
                                    snippet=text.splitlines()[line - 1].strip()[:160]))
    return findings


def iter_files(repo: Path, roots: list[Path] | None = None):
    roots = roots or [repo]
    seen: set[Path] = set()
    for root in roots:
        for scan in SCAN_DIRS:
            base = root / scan
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if not path.is_file() or path in seen:
                    continue
                if any(part in EXCLUDED_DIRS for part in path.relative_to(repo).parts):
                    continue
                if path.suffix in (".sql", ".yml", ".yaml"):
                    seen.add(path)
                    yield path


def lint_repo(repo: Path, config: Config, roots: list[Path] | None = None) -> tuple[list[Finding], int]:
    findings: list[Finding] = []
    count = 0
    for path in iter_files(repo, roots):
        rel = path.relative_to(repo).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        count += 1
        if path.suffix == ".sql":
            findings += lint_text(rel, text, config)
        else:
            findings += lint_yaml(rel, text, config)
    return findings, count
