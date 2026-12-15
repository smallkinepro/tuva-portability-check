"""The one record every check produces."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

SEVERITIES = ("info", "warning", "error")


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(severity) if severity in SEVERITIES else len(SEVERITIES)


@dataclass
class Finding:
    layer: str  # lint | compile | parse | ast
    rule: str
    severity: str
    path: str
    line: int | None
    message: str
    targets: list[str] = field(default_factory=list)
    snippet: str = ""
    node: str | None = None

    def key(self) -> tuple:
        return (self.layer, self.rule, self.path, self.line, self.message)

    def to_dict(self) -> dict:
        return asdict(self)

    def describe(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        tgt = f" [{', '.join(self.targets)}]" if self.targets else ""
        return f"{self.severity.upper():7} {self.layer}/{self.rule} {where}{tgt}: {self.message}"


def merge(findings: list[Finding]) -> list[Finding]:
    """Fold identical findings from different targets into one with a target list."""
    merged: dict[tuple, Finding] = {}
    for f in findings:
        k = f.key()
        if k in merged:
            for t in f.targets:
                if t not in merged[k].targets:
                    merged[k].targets.append(t)
        else:
            merged[k] = Finding(**{**f.to_dict(), "targets": list(f.targets)})
    out = list(merged.values())
    out.sort(key=lambda f: (-severity_rank(f.severity), f.path, f.line or 0, f.rule))
    return out
