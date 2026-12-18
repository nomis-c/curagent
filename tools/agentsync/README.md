# agentsync

agentsync lets several people work on one GitHub repo, each with their own coding agent. It shows on GitHub what each agent is doing, warns before an edit that overlaps another agent, another person's module, or the shared contract, and reports real merge conflicts.

It never commits or pushes the agent's work. The only commit it makes is an empty start commit when a branch goes live.

## Setup for the team

Build it next to your own work, in a separate worktree:

```
git fetch origin
git worktree add ../curagent-agentsync -b tooling/agentsync origin/main
cd ../curagent-agentsync && grok
```

After the tooling PR is merged, each person does this once:

1. Run `gh auth login` (a token with `repo` scope), then check with `gh auth status`.
2. Run `uv tool install --editable ./tools/agentsync` (or `pipx install -e ./tools/agentsync`), then check `which agentsync` and `agentsync --help`. The hooks need `agentsync` on the PATH.
3. In Grok Build, trust the repo's hooks once: `/hooks-trust`, or start with `grok --trust`.
4. Fill in your login under `[people]` in `.agentsync.toml`. One person can do it for everyone, in one commit.

To switch it off: start Grok with `AGENTSYNC_OFF=1 grok`. For everyone at once, remove `.grok/hooks/agentsync.json`.

## How updates stay quiet

- The PR description is the live status. It is rewritten at most every 60 seconds.
- The local board cache refreshes in the background about every 10 seconds, so the edit gate can see recent work without waiting on the network.
- Comments are reserved for interesting events:
  - one findings comment per PR when agentsync sees a WARNING (overlapping lines, another person's module, or the shared contract);
  - one conflict comment per PR from the GitHub Action.
- Those comments are updated in place. Routine heartbeats do not create new comments.

## Commands

| Command | Purpose |
|---|---|
| `agentsync init [--force]` | Write hooks, config, workflow, and the AGENTS.md section |
| `agentsync claim "<goal>" [--files PATH ...]` | Go live: branch, empty start commit, draft PR, status block |
| `agentsync board [--json]` | List live agent PRs |
| `agentsync check PATH... [--json]` | Show findings for paths |
| `agentsync ack PATH...` | Acknowledge current findings so the gate lets the edit through |
| `agentsync sync [--if-due] [--quiet]` | Rewrite the PR status block |
| `agentsync release [--pause\|--done]` | Mark the session paused or done |
| `agentsync hook <event>` | Grok Build hook entry |
| `agentsync ci conflicts` | Used by the GitHub Action |

`AGENTSYNC_OFF=1` makes every hook allow at once. The commands still work.

## Known limits of the MVP

- Line ranges are approximations.
- Status edits: the last writer wins.
- Grok subagents that work in their own worktrees count as separate working copies and are asked to claim. If that gets noisy, run them with `AGENTSYNC_OFF=1`.
- The deny reason is shown to the model in current Grok Build. The AGENTS.md section still tells the agent to run `agentsync check` if an edit is refused.
