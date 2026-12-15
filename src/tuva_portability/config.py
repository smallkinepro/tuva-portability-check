"""Rules and per-repo configuration.

Built-in rules live in rules.yml next to this module. A repo can add or override
rules and suppress findings with a .tuva-portability.yml at its root:

    rules: extra-rules.yml          # merged over the built-ins, by rule name
    disable: [dbt_utils]            # rule names switched off everywhere
    severity: {limit: warning}      # change a rule's severity
    ignore:                         # targeted suppressions
      - rule: pipe_concat
        paths: ["models/legacy/*"]
        targets: [fabric]           # optional
        reason: "legacy model, Fabric not supported yet"
    targets: [snowflake, bigquery]  # default target list
    packages: [my_project]          # which dbt packages' nodes to check
    project_dir: integration_tests  # where dbt_project.yml lives

Line-level suppression in SQL: "-- portability: allow(rule_a, rule_b)" (the
Tuva Core spelling "tuva-lint: allow(rule)" is accepted too). File-level:
"-- portability: allow-file(rule)". "all" matches every rule.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path

import yaml

BUILTIN_RULES = Path(__file__).with_name("rules.yml")
CONFIG_NAMES = (".tuva-portability.yml", ".tuva-portability.yaml")

DEFAULT_SEVERITY = {
    "functions": "error",
    "keywords": "error",
    "patterns": "error",
    "references": "warning",
    "ast_checks": "warning",
    "parse": "error",
}


@dataclass
class Rule:
    name: str
    section: str
    severity: str
    message: str
    enabled: bool = True
    regex: str | None = None
    view: str = "sql"
    flags: str = ""
    allowed_paths: list[str] = field(default_factory=list)
    exclude_paths: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)


@dataclass
class Config:
    rules: dict[str, Rule]
    exempt_paths: list[str]
    ignore: list[dict]
    targets: list[str] | None = None
    packages: list[str] | None = None
    project_dir: str | None = None
    severity_overrides: dict = field(default_factory=dict)

    def rules_in(self, section: str) -> list[Rule]:
        return [r for r in self.rules.values() if r.section == section and r.enabled]

    def is_ignored(self, rule: str, path: str, target: str | None = None) -> bool:
        for entry in self.ignore:
            rules = entry.get("rule", "all")
            rules = [rules] if isinstance(rules, str) else rules
            if "all" not in rules and rule not in rules:
                continue
            paths = entry.get("paths") or ["*"]
            if not any(fnmatch.fnmatch(path, p) for p in paths):
                continue
            targets = entry.get("targets")
            if targets and target is not None and target not in targets:
                continue
            return True
        return False


def _load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")
    return data


def _rules_from(data: dict, into: dict[str, Rule]) -> None:
    for section, default_sev in DEFAULT_SEVERITY.items():
        entries = data.get(section) or {}
        for name, spec in entries.items():
            if isinstance(spec, str):
                spec = {"message": spec}
            spec = dict(spec or {})
            existing = into.get(name)
            if existing is not None and existing.section == section:
                for key, value in spec.items():
                    if hasattr(existing, key):
                        setattr(existing, key, value)
                    else:
                        existing.options[key] = value
                continue
            known = {k: spec.pop(k) for k in list(spec) if k in Rule.__dataclass_fields__ and k not in ("name", "section", "options")}
            into[name] = Rule(
                name=name,
                section=section,
                severity=known.pop("severity", default_sev),
                message=known.pop("message", ""),
                options=spec,
                **known,
            )


def load_config(repo: Path, rules_file: Path | None = None, config_file: Path | None = None) -> Config:
    builtin = _load_yaml(BUILTIN_RULES)
    rules: dict[str, Rule] = {}
    _rules_from(builtin, rules)
    exempt = list(builtin.get("exempt_paths") or [])

    cfg: dict = {}
    if config_file is None:
        for name in CONFIG_NAMES:
            if (repo / name).exists():
                config_file = repo / name
                break
    if config_file is not None:
        cfg = _load_yaml(config_file)
        extra = cfg.get("rules")
        if extra:
            extra_path = (config_file.parent / extra) if not Path(extra).is_absolute() else Path(extra)
            extra_data = _load_yaml(extra_path)
            _rules_from(extra_data, rules)
            exempt += list(extra_data.get("exempt_paths") or [])
    if rules_file is not None:
        extra_data = _load_yaml(rules_file)
        _rules_from(extra_data, rules)
        exempt += list(extra_data.get("exempt_paths") or [])

    for name in cfg.get("disable") or []:
        if name in rules:
            rules[name].enabled = False
    for name, sev in (cfg.get("severity") or {}).items():
        if name in rules:
            rules[name].severity = sev
    exempt += list(cfg.get("exempt_paths") or [])

    return Config(
        rules=rules,
        exempt_paths=exempt,
        ignore=list(cfg.get("ignore") or []),
        targets=cfg.get("targets"),
        packages=cfg.get("packages"),
        project_dir=cfg.get("project_dir"),
        severity_overrides=dict(cfg.get("severity") or {}),
    )
