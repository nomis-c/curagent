"""Write agentsync templates into the current repo."""

from __future__ import annotations

from pathlib import Path

from agentsync.config import load_config
from agentsync.gh import GitHubError, get_client
from agentsync.gitops import repo_root
from agentsync.identity import mark_label_ok


TEMPLATES = Path(__file__).resolve().parent / "templates"

CURAGENT_TOML = """label = "agent-live"
base = "main"
branch_prefix = "agent/"
gate_level = "file"          # file | lines | off
require_claim = true
padding = 5                  # lines added on each side before comparing ranges
stale_minutes = 20           # hackathon pace
sync_interval = 60           # seconds between PR description updates
board_ttl = 10               # seconds before hooks trigger a background board refresh
max_files = 50
ignore = [".idea/**", "pdocs/**", "data/**", ".env", "uv.lock", "*.lock", ".grok/**", "__pycache__/**", "*.pyc"]
contract = ["curagent/schema.py", "AGENTS.md"]

[people]                     # role -> GitHub login; fill in at the next checkpoint
A = "<github-login-of-A>"
B = "<github-login-of-B>"
C = "<github-login-of-C>"

[owners]                     # path glob -> roles; from AGENTS.md "Layout and owners"
"curagent/usecase.py" = ["A"]
"curagent/usecases/**" = ["A"]
"curagent/config.py" = ["A"]
"curagent/entities.py" = ["A", "B"]
"curagent/literature.py" = ["B"]
"curagent/abbreviations.py" = ["B"]
"curagent/lookups.py" = ["B"]
"curagent/http.py" = ["B"]
"curagent/corroborate.py" = ["B"]
"curagent/llm.py" = ["A"]
"curagent/agent.py" = ["A"]
"curagent/checks.py" = ["A"]
"curagent/baselines.py" = ["A"]
"curagent/store.py" = ["A", "C"]
"curagent/files.py" = ["A", "C"]
"curagent/evaluate.py" = ["C"]
"app.py" = ["C"]
# curagent/cli.py and tests/ belong to everyone: no entry.
"""

SETUP = """
After the tooling PR is merged, each person does this once:
1. Run `gh auth login` (a token with `repo` scope), then check with `gh auth status`.
2. Run `uv tool install --editable ./tools/agentsync` (or `pipx install -e ./tools/agentsync`), then check `which agentsync` and `agentsync --help`. The hooks need `agentsync` on the PATH.
3. In Grok Build, trust the repo's hooks once: `/hooks-trust`, or start with `grok --trust`.
4. Fill in your login under `[people]` in `.agentsync.toml`. One person can do it for everyone, in one commit.

To switch it off: start Grok with `AGENTSYNC_OFF=1 grok`. For everyone at once, remove `.grok/hooks/agentsync.json`.
""".strip()


def _write_if_needed(path: Path, text: str, force: bool) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        return f"kept {path}"
    path.write_text(text, encoding="utf-8")
    return f"wrote {path}"


def _splice_agents(path: Path, section: str) -> str:
    begin = "<!-- agentsync:begin -->"
    end = "<!-- agentsync:end -->"
    if not path.exists():
        path.write_text(section.rstrip() + "\n", encoding="utf-8")
        return f"created {path} with the agentsync section"
    text = path.read_text(encoding="utf-8")
    if begin in text and end in text:
        start = text.index(begin)
        stop = text.index(end) + len(end)
        new = text[:start] + section.strip() + text[stop:]
    else:
        new = text.rstrip() + "\n\n" + section.strip() + "\n"
    path.write_text(new, encoding="utf-8")
    return f"updated {path}"


def run_init(force: bool = False) -> int:
    root = repo_root()
    looks_like_curagent = (root / "curagent").exists() or root.name.startswith("curagent")
    toml_text = CURAGENT_TOML if looks_like_curagent else (TEMPLATES / "agentsync.toml").read_text(encoding="utf-8")
    print(_write_if_needed(root / ".agentsync.toml", toml_text, force))
    print(_write_if_needed(root / ".grok" / "hooks" / "agentsync.json", (TEMPLATES / "grok_hooks.json").read_text(encoding="utf-8"), force))
    print(_write_if_needed(root / ".github" / "workflows" / "agentsync.yml", (TEMPLATES / "workflow.yml").read_text(encoding="utf-8"), force))
    print(_splice_agents(root / "AGENTS.md", (TEMPLATES / "agents_section.md").read_text(encoding="utf-8")))
    try:
        client = get_client()
        cfg = load_config(root)
        client.ensure_label(cfg.label)
        mark_label_ok(root)
        print(f"label {cfg.label} is ready")
    except GitHubError as exc:
        print(f"label not created: {exc}")
    print()
    print(SETUP)
    return 0
