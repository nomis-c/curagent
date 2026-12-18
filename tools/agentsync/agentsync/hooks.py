"""Hook handlers and the edit gate. The synchronous path never uses the network."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from agentsync.board import load_cached_board
from agentsync.config import load_config
from agentsync.gitops import GitError, current_branch, path_ignored, repo_root, touched_files
from agentsync.grok import PATH_KEYS, is_edit_tool, is_shell_tool
from agentsync.overlap import findings_for_path
from agentsync.state import load_state, local_dir, save_state


def _read_stdin() -> dict | None:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _tool_name(event: dict) -> str:
    return str(event.get("toolName") or event.get("tool_name") or "")


def _tool_input(event: dict) -> dict:
    value = event.get("toolInput")
    if value is None:
        value = event.get("tool_input")
    return value if isinstance(value, dict) else {}


def _looks_like_path(value: str) -> bool:
    if not value or "\n" in value or len(value) > 4096:
        return False
    if value.startswith("-"):
        return False
    return "/" in value or "\\" in value or "." in Path(value).name


def extract_paths(event: dict, root: Path) -> list[str]:
    paths: list[str] = []
    resolved = event.get("resolvedPath") or event.get("resolved_path")
    if isinstance(resolved, str) and resolved:
        paths.append(resolved)

    tool_input = _tool_input(event)
    for key in PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            paths.append(value)
    for key in ("paths", "files"):
        value = tool_input.get(key)
        if isinstance(value, list):
            paths.extend(str(item) for item in value if isinstance(item, str))
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                for key in PATH_KEYS:
                    value = item.get(key)
                    if isinstance(value, str) and value:
                        paths.append(value)

    if not paths:
        for value in tool_input.values():
            if isinstance(value, str) and _looks_like_path(value):
                candidate = normalize_path(value, event, root)
                if candidate:
                    paths.append(value)
                    break

    normalised = []
    for raw in paths:
        path = normalize_path(raw, event, root)
        if path and path not in normalised:
            normalised.append(path)
    return normalised


def normalize_path(raw: str, event: dict, root: Path) -> str | None:
    text = raw.strip()
    if text.startswith("file://"):
        text = text[7:]
    path = Path(text)
    cwd = Path(event.get("cwd") or event.get("workspaceRoot") or root)
    if not path.is_absolute():
        path = cwd / path
    try:
        resolved = path.resolve()
        rel = resolved.relative_to(root.resolve())
    except Exception:
        return None
    rel_text = rel.as_posix()
    if rel_text.startswith("../") or rel_text == "..":
        return None
    return rel_text


def _allow() -> int:
    return 0


def _deny(reason: str) -> int:
    sys.stdout.write(json.dumps({"decision": "deny", "reason": reason}) + "\n")
    return 2


def spawn_detached(args: list[str], cwd: Path) -> None:
    import subprocess

    kwargs = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, **kwargs)


def _agentsync_cmd(*parts: str) -> list[str]:
    return [sys.executable, "-m", "agentsync", *parts]


def run_gate(event: dict | None) -> int:
    if os.environ.get("AGENTSYNC_OFF"):
        return _allow()
    if event is None:
        return _allow()
    try:
        root = repo_root(event.get("cwd") or event.get("workspaceRoot") or None)
    except GitError:
        return _allow()
    try:
        cfg = load_config(root)
        paths = extract_paths(event, root)
        if not paths:
            return _allow()
        paths = [p for p in paths if not path_ignored(p, cfg.ignore)]
        if not paths:
            return _allow()

        state = load_state(root, branch=current_branch(root))
        if cfg.require_claim and not state.get("live"):
            return _deny(
                'agentsync: you are not live yet. Run: agentsync claim "<one sentence goal>" '
                "--files <files you plan to change>  (see AGENTS.md)"
            )

        board, _ = load_cached_board(root)
        role = None
        try:
            from agentsync.state import load_me

            me = load_me(root)
            role = cfg.role_for_login(me.get("login"))
        except Exception:
            role = None

        acks = set(state.get("acks") or [])
        pending = []
        deny_bits = []
        deny_path = None
        for path in paths:
            findings = findings_for_path(
                path,
                cfg,
                board,
                own_pr=state.get("pr"),
                own_role=role,
                own_ranges=(state.get("touched") or {}).get(path) or [],
            )
            unacked = [f for f in findings if f.key not in acks]
            blocking = []
            for finding in unacked:
                if finding.level == "WARNING":
                    blocking.append(finding)
                elif cfg.gate_level == "file" and finding.level == "HINT":
                    blocking.append(finding)
            if cfg.gate_level == "off":
                blocking = []
            if blocking:
                deny_path = deny_path or path
                for finding in blocking:
                    pending.append(
                        {
                            "path": finding.path,
                            "kind": finding.kind,
                            "level": finding.level,
                            "message": finding.message,
                            "pr": finding.pr_number,
                            "key": finding.key,
                        }
                    )
                    if finding.kind == "lines":
                        deny_bits.append(f"lines overlap with PR #{finding.pr_number}")
                    elif finding.kind == "owner":
                        deny_bits.append(finding.message.split(";")[0].replace(path + " belongs to ", "owned by "))
                    elif finding.kind == "contract":
                        deny_bits.append("shared contract")
                    elif finding.kind == "file":
                        deny_bits.append(f"also in PR #{finding.pr_number}")
        if pending:
            state["pending_findings"] = pending
            save_state(state, root)
            short = "; ".join(dict.fromkeys(deny_bits)) or "needs a check"
            return _deny(
                f"agentsync: {deny_path} needs a check before editing ({short}). Run: agentsync check {deny_path}"
            )
        return _allow()
    except Exception:
        return _allow()


def run_hook(event_name: str) -> int:
    if os.environ.get("AGENTSYNC_OFF"):
        return 0
    event = _read_stdin()
    try:
        cwd = None
        if event:
            cwd = event.get("cwd") or event.get("workspaceRoot")
        try:
            root = repo_root(cwd)
        except GitError:
            return 0

        if event_name == "session-start":
            local_dir(root)
            spawn_detached(_agentsync_cmd("bg"), root)
            return 0

        if event_name == "pre-tool-use":
            code = run_gate(event)
            try:
                spawn_detached(_agentsync_cmd("bg"), root)
            except Exception:
                pass
            return code

        if event_name == "post-tool-use":
            try:
                cfg = load_config(root)
                state = load_state(root, branch=current_branch(root))
                state["touched"] = touched_files(cfg.base, cfg.ignore, cwd=root)
                save_state(state, root)
            except Exception:
                pass
            spawn_detached(_agentsync_cmd("bg"), root)
            return 0

        if event_name == "stop":
            spawn_detached(_agentsync_cmd("bg"), root)
            return 0

        if event_name == "session-end":
            try:
                state = load_state(root, branch=current_branch(root))
                if state.get("live"):
                    spawn_detached(_agentsync_cmd("release", "--pause", "--quiet"), root)
            except Exception:
                pass
            return 0

        return 0
    except Exception:
        return 0
