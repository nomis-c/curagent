"""argparse subcommands and exit codes."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from agentsync.board import fetch_board, format_board_lines, refresh_if_stale
from agentsync.config import load_config
from agentsync.findings import publish_findings
from agentsync.gh import GitHubError, get_client
from agentsync.gitops import (
    GitError,
    branch_exists,
    commits_ahead,
    current_branch,
    empty_start_commit,
    fetch_base,
    has_upstream,
    origin_url,
    push_branch,
    repo_root,
    switch_new_branch,
)
from agentsync.identity import mark_label_ok, resolve_identity
from agentsync.overlap import Finding, format_findings, worst_level
from agentsync.session import (
    create_agent_pr,
    current_findings,
    collect_files,
    publish,
    render_status,
    tracked_paths,
)
from agentsync.state import load_state, save_state
from agentsync.status import FileEntry


class CliError(RuntimeError):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def _root() -> Path:
    try:
        root = repo_root()
        origin_url(root)
        return root
    except GitError as exc:
        raise CliError("not inside a git repo with a GitHub origin") from exc


def _context():
    root = _root()
    cfg = load_config(root)
    try:
        client = get_client()
        ident = resolve_identity(client, cfg, cwd=root)
    except GitHubError as exc:
        raise CliError(str(exc) if str(exc) else "gh is missing or not logged in") from exc
    return root, cfg, client, ident


def slugify(goal: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", goal.lower()).strip("-")
    return (slug or "work")[:40]


def unique_branch(prefix: str, login: str, slug: str, root: Path) -> str:
    base = f"{prefix}{login}/{slug}"
    name = base
    n = 2
    while branch_exists(name, cwd=root) or branch_exists(name, cwd=root, remote=True):
        suffix = f"-{n}"
        name = base[: max(1, 80 - len(suffix))] + suffix
        n += 1
    return name


def exit_for_findings(findings: list[Finding], live: bool) -> int:
    if not live:
        return 30
    level = worst_level(findings)
    if level == "WARNING":
        return 20
    if level == "HINT":
        return 10
    return 0


def _report_findings(session, findings: list[Finding]) -> None:
    for path in tracked_paths(session):
        path_findings = [f for f in findings if f.path == path]
        if path_findings:
            print("\n".join(format_findings(path, path_findings)))


def cmd_claim(args: argparse.Namespace) -> int:
    root, cfg, client, ident = _context()
    board = fetch_board(client, cfg, cwd=root)
    try:
        fetch_base(cfg.base, cwd=root)
    except GitError:
        pass

    branch = current_branch(root)
    session = load_state(root, branch=branch)
    existing = client.pr_for_branch(branch)

    if existing and existing.state in {"MERGED", "CLOSED"}:
        raise CliError(
            f"PR #{existing.number} of this branch is already merged/closed. "
            "Run: git switch main && git pull, then claim again."
        )

    if branch == cfg.base:
        slug = slugify(args.goal)
        new_branch = unique_branch(cfg.branch_prefix, ident["login"], slug, root)
        switch_new_branch(new_branch, cwd=root)
        branch = new_branch
        session = load_state(root, branch=branch)
        existing = None

    if commits_ahead(f"origin/{cfg.base}", cwd=root) == 0:
        empty_start_commit(branch, args.goal, cwd=root)
        push_branch(branch, cwd=root, set_upstream=True)
    elif not has_upstream(root):
        push_branch(branch, cwd=root, set_upstream=True)

    if not ident.get("label_ok"):
        client.ensure_label(cfg.label)
        mark_label_ok(root)

    planned = [p.replace("\\", "/") for p in (args.files or [])]
    if existing is None:
        existing = client.pr_for_branch(branch)

    session.branch = branch
    session.goal = args.goal
    session.planned = planned or list(session.planned)
    session.set_published("active")
    if existing is None:
        block = render_status(
            cfg,
            ident,
            session,
            [FileEntry(path=p, status="planned", ranges=[]) for p in session.planned],
        )
        existing = create_agent_pr(
            client,
            base=cfg.base,
            head=branch,
            goal=args.goal,
            body=block + "\n",
            label=cfg.label,
        )
    if cfg.label not in existing.labels:
        client.add_label(existing.number, cfg.label)

    session.pr = existing.number
    publish(client, cfg, ident, session, root, published="active", goal=args.goal)
    save_state(session, root)

    board = fetch_board(client, cfg, cwd=root)
    print(existing.url)
    others = [e for e in board if e.number != existing.number]
    if others:
        print("other live agents:")
        for line in format_board_lines(others, cfg, own_pr=existing.number):
            print(line)
    else:
        print("other live agents: none")

    findings = current_findings(cfg, ident, session, board, tracked_paths(session))
    _report_findings(session, findings)
    if findings and session.pr:
        keys, _ = publish_findings(
            client,
            own_pr=int(session.pr),
            own_login=ident["login"],
            findings=findings,
            commented_keys=session.commented_keys,
        )
        session.commented_keys = keys
        save_state(session, root)
    return exit_for_findings(findings, live=True)


def cmd_board(args: argparse.Namespace) -> int:
    root, cfg, client, ident = _context()
    entries = fetch_board(client, cfg, cwd=root)
    session = load_state(root, branch=current_branch(root))
    if args.json:
        payload = []
        for entry in entries:
            payload.append(
                {
                    "number": entry.number,
                    "login": entry.status.login,
                    "role": entry.status.role,
                    "state": entry.computed_state(cfg.stale_minutes),
                    "goal": entry.status.goal,
                    "files": [f.to_dict() for f in entry.status.files],
                    "you": entry.number == session.pr,
                }
            )
        print(json.dumps(payload, indent=2))
    else:
        if not entries:
            print("no live agents")
        for line in format_board_lines(entries, cfg, own_pr=session.pr):
            print(line)
        owner, name = ident["repo"].split("/", 1)
        print(f"https://github.com/{owner}/{name}/pulls?q=is%3Apr+is%3Aopen+label%3A{cfg.label}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    root, cfg, client, ident = _context()
    session = load_state(root, branch=current_branch(root))
    if not session.live:
        if not args.quiet:
            print("not live")
        return 0
    if args.if_due and session.last_sync and (time.time() - float(session.last_sync) < cfg.sync_interval):
        return 0
    if time.time() - float(session.last_fetch or 0) > 600:
        try:
            fetch_base(cfg.base, cwd=root)
            session.last_fetch = time.time()
        except GitError:
            pass
    publish(client, cfg, ident, session, root)
    save_state(session, root)
    if not args.quiet:
        print(f"synced PR #{session.pr}")
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    root, cfg, client, ident = _context()
    session = load_state(root, branch=current_branch(root))
    if not session.pr:
        if not args.quiet:
            print("not live")
        return 0
    published = "done" if args.done else "paused"
    publish(client, cfg, ident, session, root, published=published)
    if args.done:
        client.mark_ready(int(session.pr))
    save_state(session, root)
    if not args.quiet:
        print(f"PR #{session.pr} is {published}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    root, cfg, client, ident = _context()
    session = load_state(root, branch=current_branch(root))
    board = refresh_if_stale(client, cfg, max_age=10, cwd=root)
    collect_files(cfg, session, root)
    save_state(session, root)
    if not session.live:
        print("not live")
        print('Run: agentsync claim "<one sentence goal>" --files <files you plan to change>')
        return 30
    all_findings: list[Finding] = []
    payload = []
    for path in args.paths:
        findings = current_findings(cfg, ident, session, board, [path])
        all_findings.extend(findings)
        if args.json:
            payload.append(
                {
                    "path": path,
                    "findings": [
                        {
                            "kind": f.kind,
                            "level": f.level,
                            "message": f.message,
                            "pr": f.pr_number,
                            "key": f.key,
                        }
                        for f in findings
                    ],
                }
            )
        else:
            print("\n".join(format_findings(path, findings)))
    if args.json:
        print(json.dumps(payload, indent=2))
    if all_findings and session.pr:
        keys, action = publish_findings(
            client,
            own_pr=int(session.pr),
            own_login=ident["login"],
            findings=all_findings,
            commented_keys=session.commented_keys,
        )
        session.commented_keys = keys
        save_state(session, root)
        if action == "created" and not args.json:
            print(f"posted findings comment on PR #{session.pr}")
    return exit_for_findings(all_findings, live=True)


def cmd_ack(args: argparse.Namespace) -> int:
    root, cfg, client, ident = _context()
    session = load_state(root, branch=current_branch(root))
    board = refresh_if_stale(client, cfg, max_age=10, cwd=root)
    acks = list(session.acks)
    for path in args.paths:
        for finding in current_findings(cfg, ident, session, board, [path]):
            if finding.key not in acks:
                acks.append(finding.key)
    session.acks = acks
    save_state(session, root)
    print("acknowledged: " + ", ".join(args.paths))
    return 0


def cmd_hook(args: argparse.Namespace) -> int:
    from agentsync.hooks import run_hook

    return run_hook(args.event)


def cmd_bg(args: argparse.Namespace) -> int:
    from agentsync.bg import run_bg

    return run_bg()


def cmd_init(args: argparse.Namespace) -> int:
    from agentsync.initcmd import run_init

    return run_init(force=args.force)


def cmd_ci(args: argparse.Namespace) -> int:
    from agentsync.ci import run_ci

    if args.ci_command != "conflicts":
        raise CliError("usage: agentsync ci conflicts")
    return run_ci()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentsync", description="Coordinate live coding agents on GitHub.")
    sub = parser.add_subparsers(dest="command", required=True)

    claim = sub.add_parser("claim", help="go live or update the goal")
    claim.add_argument("goal")
    claim.add_argument("--files", nargs="*", default=[])
    claim.set_defaults(func=cmd_claim)

    board = sub.add_parser("board", help="list live agent PRs")
    board.add_argument("--json", action="store_true")
    board.set_defaults(func=cmd_board)

    check = sub.add_parser("check", help="show findings for paths")
    check.add_argument("paths", nargs="+")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_check)

    ack = sub.add_parser("ack", help="acknowledge current findings")
    ack.add_argument("paths", nargs="+")
    ack.set_defaults(func=cmd_ack)

    sync = sub.add_parser("sync", help="update the PR status block")
    sync.add_argument("--if-due", action="store_true")
    sync.add_argument("--quiet", action="store_true")
    sync.set_defaults(func=cmd_sync)

    release = sub.add_parser("release", help="pause or finish")
    release.add_argument("--pause", action="store_true")
    release.add_argument("--done", action="store_true")
    release.add_argument("--quiet", action="store_true")
    release.set_defaults(func=cmd_release)

    hook = sub.add_parser("hook", help="Grok Build hook entry")
    hook.add_argument("event")
    hook.set_defaults(func=cmd_hook)

    bg = sub.add_parser("bg", help="detached background refresh")
    bg.set_defaults(func=cmd_bg)

    init = sub.add_parser("init", help="write agentsync files into the repo")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init)

    ci = sub.add_parser("ci", help="GitHub Action helpers")
    ci.add_argument("ci_command")
    ci.set_defaults(func=cmd_ci)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except CliError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except GitHubError as exc:
        print(str(exc) or "gh is missing or not logged in", file=sys.stderr)
        return 1
    except GitError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
