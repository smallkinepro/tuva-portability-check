"""Text, Markdown and JSON reports."""

from __future__ import annotations

import json
from collections import Counter

from . import __version__
from .findings import Finding

BT = chr(96)  # backtick


def _counts(findings: list[Finding]) -> Counter:
    return Counter(f.severity for f in findings)


def text_report(meta: dict, compile_results: dict, findings: list[Finding], show_info: bool) -> str:
    out = [f"tuva-portability {__version__}: {meta['repo']}"]
    out.append(f"project: {meta.get('project')}  packages checked: {', '.join(meta.get('packages') or [])}")
    if meta.get("upstream_lint"):
        out.append(f"Tuva Core portability_lint.py: {meta['upstream_lint']}")
    if compile_results:
        out.append("")
        out.append("Offline compile (no warehouse connection):")
        for t, r in compile_results.items():
            intro = sum(len(v) for v in r["introspection"].values())
            line = f"  {t:<11} {r['status']:<16} {r['nodes']:>4} nodes checked  {r['compiled_files']:>4} files compiled  {r['seconds']:>6}s"
            if intro:
                line += f"  {intro} introspective calls answered as empty"
            out.append(line)
            if r["status"] != "ok" and r["error"]:
                out += ["      " + l for l in r["error"].splitlines()[-4:]]
    c = _counts(findings)
    out.append("")
    out.append(f"Source files linted: {meta.get('files_linted', 0)}. Findings: {c['error']} error, {c['warning']} warning, {c['info']} info")
    shown = [f for f in findings if show_info or f.severity != "info"]
    by_path: dict[str, list[Finding]] = {}
    for f in shown:
        by_path.setdefault(f.path, []).append(f)
    for path, items in by_path.items():
        out.append("")
        out.append(path)
        for f in items:
            where = f":{f.line}" if f.line else ""
            tgt = f" [{', '.join(f.targets)}]" if f.targets else ""
            out.append(f"  {f.severity.upper():7} {f.layer}/{f.rule}{where}{tgt}")
            out.append(f"          {f.message}")
            if f.snippet:
                out.append(f"          > {f.snippet}")
    hidden = len(findings) - len(shown)
    if hidden:
        out.append("")
        out.append(f"({hidden} info findings hidden; pass --show-info to list them)")
    return "\n".join(out)


def markdown_report(meta: dict, compile_results: dict, findings: list[Finding], show_info: bool) -> str:
    c = _counts(findings)
    out = [f"## tuva-portability {__version__}", "",
           f"Repo {BT}{meta['repo']}{BT}, packages {BT}{', '.join(meta.get('packages') or [])}{BT}.", "",
           f"**{c['error']} error, {c['warning']} warning, {c['info']} info.**", ""]
    if compile_results:
        out += ["| Target | Offline compile | Nodes checked | Introspective calls stubbed |", "| --- | --- | --- | --- |"]
        for t, r in compile_results.items():
            intro = sum(len(v) for v in r["introspection"].values())
            out.append(f"| {t} | {r['status']} | {r['nodes']} | {intro} |")
        out.append("")
    shown = [f for f in findings if show_info or f.severity != "info"]
    if shown:
        out += ["| Severity | Check | Location | Targets | Message |", "| --- | --- | --- | --- | --- |"]
        for f in shown:
            where = f"{f.path}:{f.line}" if f.line else f.path
            msg = f.message.replace("|", "\\|")
            if f.snippet:
                snip = f.snippet.replace("|", "\\|").replace(BT, "")[:100]
                msg += f" {BT}{snip}{BT}"
            out.append(f"| {f.severity} | {f.layer}/{f.rule} | {where} | {', '.join(f.targets)} | {msg} |")
    return "\n".join(out) + "\n"


def json_report(meta: dict, compile_results: dict, findings: list[Finding]) -> str:
    return json.dumps({"version": __version__, **meta, "compile": compile_results,
                       "findings": [f.to_dict() for f in findings]}, indent=2)
