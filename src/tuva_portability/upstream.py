"""Tuva Core's own portability linter, run as the first lint pass.

Tuva Core ships scripts/portability_lint.py with its rules and a baseline. This
module runs that linter unchanged: the repo's own copy when the checked repo
has one (Tuva Core itself), otherwise the copy vendored from v1.0.0 under
vendor/tuva_core/. Our own rules (rules.yml) only add what it does not cover.

Upstream severities: forbidden, forbidden_keywords and forbidden_syntax are
errors (as upstream). wrap_required is a warning and forbidden_references
(dbt_utils) is info, because connector repos may call dbt_utils and Tuva Core's
wrappers are a preference outside Core. A repo's .tuva-portability.yml
"severity:" map overrides any of these by rule name. When the checked repo has
its own baseline file, counts at or under the baseline are reported as info
("baselined") instead of failing.
"""

from __future__ import annotations

import importlib.util
from collections import Counter
from pathlib import Path

from .config import Config
from .findings import Finding

VENDORED = Path(__file__).parent / "vendor" / "tuva_core"
KIND_SEVERITY = {
    "forbidden": "error",
    "forbidden_keywords": "error",
    "forbidden_syntax": "error",
    "wrap_required": "warning",
    "forbidden_references": "info",
}


def _load_module(path: Path):
    spec = importlib.util.spec_from_file_location(f"tuva_core_portability_lint_{abs(hash(str(path)))}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def locate(repo: Path) -> tuple[Path, Path, Path | None, str]:
    own = repo / "scripts" / "portability_lint.py"
    own_rules = repo / "scripts" / "portability_rules.yml"
    if own.exists() and own_rules.exists():
        baseline = repo / "scripts" / "portability_baseline.txt"
        return own, own_rules, baseline if baseline.exists() else None, "repo"
    return VENDORED / "portability_lint.py", VENDORED / "portability_rules.yml", None, "vendored v1.0.0"


def run_upstream(repo: Path, config: Config, severity_overrides: dict[str, str]) -> tuple[list[Finding], str]:
    script, rules_path, baseline_path, source = locate(repo)
    module = _load_module(script)
    rules = module.load_rules(rules_path)
    dirs = [repo / d for d in module.DEFAULT_SCAN_DIRS]
    violations = module.scan_paths(dirs, rules, root=repo.resolve(), required=False)
    baseline = module.load_baseline(baseline_path) if baseline_path else Counter()
    seen = Counter()
    findings = []
    for v in violations:
        if config.is_ignored(v.rule, v.relpath):
            continue
        seen[(v.relpath, v.rule)] += v.count
        sev = severity_overrides.get(v.rule) or KIND_SEVERITY.get(v.kind, "error")
        msg = v.suggestion
        if baseline and seen[(v.relpath, v.rule)] <= baseline.get((v.relpath, v.rule), 0):
            sev, msg = "info", f"baselined in scripts/portability_baseline.txt: {msg}"
        occurrences = f" ({v.count}x on this line)" if v.count > 1 else ""
        findings.append(Finding("tuva-lint", v.rule, sev, v.relpath, v.line, msg + occurrences,
                                snippet=_line(repo / v.relpath, v.line)))
    return findings, f"{source} ({script.name})"


def _line(path: Path, line: int) -> str:
    try:
        return path.read_text(encoding="utf-8").splitlines()[line - 1].strip()[:160]
    except Exception:
        return ""
