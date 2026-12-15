"""tuva-portability: offline cross-warehouse checks for a dbt repo.

  tuva-portability check PATH [options]
  tuva-portability rules            list the built-in rules
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import __version__
from .compile import compile_all, prepare_workdir, profile_name, project_name, run_deps, write_profiles
from .config import load_config
from .findings import Finding, merge, severity_rank
from .lint import lint_repo
from .upstream import run_upstream
from .report import json_report, markdown_report, text_report
from .targets import DEFAULT_TARGETS, TARGETS


def _parse_args(argv):
    p = argparse.ArgumentParser(prog="tuva-portability", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="lint, compile offline per target, and parse the compiled SQL")
    c.add_argument("path", type=Path, help="repo root")
    c.add_argument("--targets", help=f"comma list or 'all' (default: {','.join(DEFAULT_TARGETS)}); known: {','.join(TARGETS)}")
    c.add_argument("--project-dir", help="dbt project directory inside the repo (default: the repo root, or integration_tests if the root has no dbt_project.yml)")
    c.add_argument("--packages", help="comma list of dbt packages whose nodes are checked (default: the root project)")
    c.add_argument("--lint-only", action="store_true", help="source lint only; no dbt, no adapters")
    c.add_argument("--no-upstream-lint", action="store_true", help="skip Tuva Core's portability_lint.py pass")
    c.add_argument("--no-sqlfluff", action="store_true", help="skip the SQLFluff grammar pass")
    c.add_argument("--rules", type=Path, help="extra rules YAML merged over the built-ins")
    c.add_argument("--config", type=Path, help="config file (default: PATH/.tuva-portability.yml)")
    c.add_argument("--fail-on", default="error", choices=["error", "warning", "info", "never"])
    c.add_argument("--json-out", type=Path)
    c.add_argument("--md-out", type=Path)
    c.add_argument("--show-info", action="store_true")
    c.add_argument("--jobs", type=int, default=3, help="targets compiled in parallel")
    c.add_argument("--workdir", type=Path, help="where the project copy and compiled SQL go (kept)")
    c.add_argument("--dbt-python", default=sys.executable, help="python with dbt-core and the adapters installed")
    c.add_argument("--vars", help="passed to dbt --vars")
    c.add_argument("--select", help="passed to dbt --select")
    c.add_argument("--column-passes", type=int, default=2,
                   help="extra compile passes that learn each model's output columns so introspection gets realistic answers (0 = empty warehouse)")

    sub.add_parser("rules", help="list the built-in rules")
    return p.parse_args(argv)


def _list_rules() -> int:
    cfg = load_config(Path("."), config_file=None)
    for r in sorted(cfg.rules.values(), key=lambda r: (r.section, r.name)):
        state = "" if r.enabled else " (disabled)"
        print(f"{r.section:<11} {r.name:<22} {r.severity:<8}{state} {r.message}")
    return 0


def _resolve_project(repo: Path, project_dir: str | None) -> Path:
    if project_dir:
        return repo / project_dir
    if (repo / "dbt_project.yml").exists():
        return repo
    if (repo / "integration_tests" / "dbt_project.yml").exists():
        return repo / "integration_tests"
    raise SystemExit(f"no dbt_project.yml in {repo}; pass --project-dir")


def _repo_path(node: dict, project_rel: Path) -> str:
    """Path of a node's source file relative to the repo root."""
    path = node["path"] or "?"
    return path if project_rel.as_posix() in ("", ".") else f"{project_rel.as_posix()}/{path}"


def _check_node(task):
    from .sqlcheck import check_node

    return check_node(task)


def run_check(args) -> int:
    repo = args.path.resolve()
    cfg = load_config(repo, args.rules, args.config)
    project_rel = _resolve_project(repo, args.project_dir or cfg.project_dir).relative_to(repo)
    targets = (args.targets or ",".join(cfg.targets or DEFAULT_TARGETS))
    targets = list(TARGETS) if targets == "all" else [t.strip() for t in targets.split(",") if t.strip()]
    unknown = [t for t in targets if t not in TARGETS]
    if unknown:
        raise SystemExit(f"unknown targets: {unknown}; known: {list(TARGETS)}")
    root_name = project_name(repo / project_rel)
    packages = [p.strip() for p in args.packages.split(",")] if args.packages else (cfg.packages or [root_name])

    findings: list[Finding] = []
    lint_findings, files = lint_repo(repo, cfg)
    findings += lint_findings
    meta = {"repo": str(repo), "project": project_rel.as_posix(), "packages": packages, "targets": targets,
            "files_linted": files}
    if not args.no_upstream_lint:
        up, source = run_upstream(repo, cfg, cfg.severity_overrides)
        findings += up
        meta["upstream_lint"] = source

    compile_summary: dict[str, dict] = {}
    if not args.lint_only:
        workdir = args.workdir.resolve() if args.workdir else Path(tempfile.mkdtemp(prefix="tuva-portability-"))
        work_repo = prepare_workdir(repo, workdir)
        project = work_repo / project_rel
        profiles = write_profiles(workdir / "profiles", profile_name(project), targets)
        ok, log = run_deps(project, profiles, args.dbt_python, targets[0])
        meta["workdir"] = str(workdir)
        if not ok:
            print(log, file=sys.stderr)
            findings.append(Finding("compile", "dbt_deps", "error", (project_rel / "packages.yml").as_posix(), None,
                                    "dbt deps failed; nothing was compiled"))
        else:
            extra = []
            if args.vars:
                extra += ["--vars", args.vars]
            if args.select:
                extra += ["--select", args.select]
            results = compile_all(project, profiles, targets, args.dbt_python, extra, packages, args.jobs,
                                  args.column_passes, log=lambda m: print(m, file=sys.stderr))
            nullable_rule = cfg.rules.get("nullable_concat")
            unknown_rule = cfg.rules.get("unknown_function")
            fluff_rule = cfg.rules.get("sqlfluff_parse")
            tasks = []
            for t, r in results.items():
                compile_summary[t] = {"status": r.status, "seconds": r.seconds, "error": r.error,
                                      "nodes": len(r.nodes), "compiled_files": r.compiled_files,
                                      "introspection": dict(r.introspection)}
                if r.status != "ok":
                    last = r.error.splitlines()[-1] if r.error else r.status
                    findings.append(Finding("compile", "offline_compile", "error", project_rel.as_posix() or ".", None,
                                            f"dbt compile failed offline: {last}", targets=[t]))
                for uid, node in r.nodes.items():
                    tasks.append({
                        "uid": uid, "code": node["code"], "target": t,
                        "sqlglot": TARGETS[t]["sqlglot"], "sqlfluff": TARGETS[t]["sqlfluff"],
                        "sqlfluff_enabled": (not args.no_sqlfluff) and bool(fluff_rule and fluff_rule.enabled),
                        "nullable_concat": bool(nullable_rule and nullable_rule.enabled),
                        "unknown_function": (unknown_rule.options.get("allow") or []) if unknown_rule and unknown_rule.enabled else None,
                    })
                for uid, calls in r.introspection.items():
                    node = r.nodes.get(uid)
                    if node is None:
                        continue
                    findings.append(Finding("compile", "introspection_stubbed", "info", _repo_path(node, project_rel), None,
                                            f"{len(calls)} introspective call(s) answered as an empty warehouse; "
                                            "compiled SQL may differ when the relations exist", targets=[t],
                                            snippet="; ".join(sorted(set(calls)))[:200]))
            path_of = {uid: node for r in results.values() for uid, node in r.nodes.items()}
            with ProcessPoolExecutor() as pool:
                for batch in pool.map(_check_node, tasks, chunksize=4):
                    for f in batch:
                        rule = cfg.rules.get(f["rule"])
                        if rule is None or not rule.enabled:
                            continue
                        path = _repo_path(path_of[f["uid"]], project_rel)
                        if cfg.is_ignored(f["rule"], path, f["target"]):
                            continue
                        msg = f["message"] + (f" (compiled line {f['line']})" if f.get("line") else "")
                        findings.append(Finding(f["layer"], f["rule"], rule.severity, path, None, msg,
                                                targets=[f["target"]], snippet=f.get("snippet", ""), node=f["uid"]))

    findings = merge(findings)
    print(text_report(meta, compile_summary, findings, args.show_info))
    if args.json_out:
        args.json_out.write_text(json_report(meta, compile_summary, findings))
    if args.md_out:
        args.md_out.write_text(markdown_report(meta, compile_summary, findings, args.show_info))
    if args.fail_on == "never":
        return 0
    threshold = severity_rank(args.fail_on)
    return 1 if any(severity_rank(f.severity) >= threshold for f in findings) else 0


def main(argv=None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "rules":
        return _list_rules()
    return run_check(args)


if __name__ == "__main__":
    sys.exit(main())
