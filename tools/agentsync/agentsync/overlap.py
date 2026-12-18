"""Findings for a path: contract, owner, file, and line overlap."""

from __future__ import annotations

from dataclasses import dataclass

from agentsync.board import BoardEntry, format_age
from agentsync.config import Config
from agentsync.gitops import glob_match, path_ignored


LEVEL_ORDER = {"HINT": 1, "WARNING": 2}


@dataclass
class Finding:
    path: str
    kind: str
    level: str
    message: str
    pr_number: int | None = None
    detail_lines: list[str] | None = None
    summary: str = ""
    other_login: str | None = None
    other_role: str | None = None
    goal: str | None = None
    their_ranges: list[list[int]] | None = None
    own_ranges: list[list[int]] | None = None

    @property
    def key(self) -> str:
        return f"{self.path}|{self.kind}|{self.pr_number or ''}"


def ranges_overlap(a: list[list[int]], b: list[list[int]], padding: int) -> bool:
    if not a or not b:
        return False
    widened_a = [[max(1, start - padding), end + padding] for start, end in a]
    widened_b = [[max(1, start - padding), end + padding] for start, end in b]
    for a0, a1 in widened_a:
        for b0, b1 in widened_b:
            if a0 <= b1 and b0 <= a1:
                return True
    return False


def owner_for_path(path: str, cfg: Config) -> tuple[list[str], str] | None:
    best: tuple[int, str, list[str]] | None = None
    for pattern, roles in cfg.owners.items():
        if glob_match(path, pattern) or path == pattern:
            score = len(pattern)
            if best is None or score > best[0]:
                best = (score, pattern, roles)
    if best is None:
        return None
    return best[2], best[1]


def findings_for_path(
    path: str,
    cfg: Config,
    board: list[BoardEntry],
    *,
    own_pr: int | None,
    own_role: str | None,
    own_ranges: list[list[int]] | None,
) -> list[Finding]:
    path = path.replace("\\", "/")
    if path_ignored(path, cfg.ignore):
        return []

    findings: list[Finding] = []
    if any(glob_match(path, pat) or path == pat for pat in cfg.contract):
        findings.append(
            Finding(
                path=path,
                kind="contract",
                level="WARNING",
                summary="shared contract",
                message=(
                    f"{path} is part of the shared contract. Do not change a shape, "
                    "tool signature or file format on your own; tell your human so the team agrees first."
                ),
            )
        )

    if own_role:
        owned = owner_for_path(path, cfg)
        if owned:
            roles, _pattern = owned
            if own_role not in roles:
                other = roles[0]
                login = cfg.login_for_role(other)
                who = f"{other} (@{login})" if login else other
                findings.append(
                    Finding(
                        path=path,
                        kind="owner",
                        level="WARNING",
                        summary=f"owned by {who}",
                        other_login=login,
                        other_role=other,
                        message=(
                            f"{path} belongs to {who}; you are {own_role}. "
                            "Change another person's module only when your human asked for exactly this."
                        ),
                    )
                )

    own_ranges = own_ranges or []
    for entry in board:
        if own_pr and entry.number == own_pr:
            continue
        match = next((item for item in entry.status.files if item.path == path), None)
        if match is None:
            continue
        state = entry.computed_state(cfg.stale_minutes)
        age = format_age(entry.age_seconds())
        their_ranges = match.ranges or []
        overlap = ranges_overlap(their_ranges, own_ranges, cfg.padding)
        role = f" ({entry.status.role})" if entry.status.role else ""
        if overlap:
            their = ", ".join(f"{a}-{b}" for a, b in their_ranges) or "unknown"
            yours = ", ".join(f"{a}-{b}" for a, b in own_ranges) or "unknown"
            findings.append(
                Finding(
                    path=path,
                    kind="lines",
                    level="WARNING",
                    pr_number=entry.number,
                    summary=f"lines overlap with PR #{entry.number}",
                    other_login=entry.status.login,
                    other_role=entry.status.role,
                    goal=entry.status.goal,
                    their_ranges=their_ranges,
                    own_ranges=list(own_ranges),
                    message=f"lines: PR #{entry.number} by @{entry.status.login}{role}, {state}, {age}",
                    detail_lines=[
                        f"their lines: {their} | your lines: {yours}",
                        f'their goal: "{entry.status.goal}"',
                    ],
                )
            )
        else:
            findings.append(
                Finding(
                    path=path,
                    kind="file",
                    level="HINT",
                    pr_number=entry.number,
                    summary=f"also in PR #{entry.number}",
                    other_login=entry.status.login,
                    other_role=entry.status.role,
                    goal=entry.status.goal,
                    their_ranges=their_ranges,
                    own_ranges=list(own_ranges),
                    message=(
                        f"also in PR #{entry.number} (@{entry.status.login}, {state}): "
                        f'their goal "{entry.status.goal}"'
                    ),
                )
            )
    return findings


def worst_level(findings: list[Finding]) -> str | None:
    if any(f.level == "WARNING" for f in findings):
        return "WARNING"
    if any(f.level == "HINT" for f in findings):
        return "HINT"
    return None


def format_findings(path: str, findings: list[Finding]) -> list[str]:
    lines = [f"agentsync check: {path}"]
    if not findings:
        lines.append("  nothing to report")
        return lines
    for finding in findings:
        lines.append(f"  {finding.level} {finding.message}")
        for detail in finding.detail_lines or []:
            lines.append(f"    {detail}")
        if finding.kind == "owner":
            lines.append(
                "    AGENTS.md: change another person's module only when your human asked for exactly this."
            )
    level = worst_level(findings)
    if level == "WARNING":
        lines.append("  -> Stop. Tell your human what agentsync reported and ask how to proceed.")
        lines.append(f"     If they say continue: agentsync ack {path}")
    elif level == "HINT":
        lines.append(f"  -> HINT only. If you continue: agentsync ack {path}")
    return lines
