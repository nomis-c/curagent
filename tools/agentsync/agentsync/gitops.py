"""Git helpers: root, branch, merge-base, touched files and ranges, empty commit, merge-tree."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def run_git(
    args: list[str],
    cwd: Path | str | None = None,
    check: bool = True,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        input=input_text,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git failed").strip()
        raise GitError(err)
    return proc


def repo_root(cwd: Path | str | None = None) -> Path:
    proc = run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    return Path(proc.stdout.strip())


def git_dir(cwd: Path | str | None = None) -> Path:
    proc = run_git(["rev-parse", "--git-dir"], cwd=cwd)
    path = Path(proc.stdout.strip())
    if not path.is_absolute():
        base = Path(cwd) if cwd else Path.cwd()
        path = (base / path).resolve()
    return path


def git_common_dir(cwd: Path | str | None = None) -> Path:
    proc = run_git(["rev-parse", "--git-common-dir"], cwd=cwd)
    path = Path(proc.stdout.strip())
    if not path.is_absolute():
        base = Path(cwd) if cwd else Path.cwd()
        path = (base / path).resolve()
    return path


def current_branch(cwd: Path | str | None = None) -> str:
    proc = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
    return proc.stdout.strip()


def origin_url(cwd: Path | str | None = None) -> str:
    proc = run_git(["remote", "get-url", "origin"], cwd=cwd, check=False)
    if proc.returncode != 0:
        raise GitError("not inside a git repo with a GitHub origin")
    return proc.stdout.strip()


def github_origin(cwd: Path | str | None = None) -> tuple[str, str]:
    url = origin_url(cwd)
    match = re.search(r"github\.com[:/](?P<owner>[^/]+)/(?P<name>[^/.]+)(?:\.git)?$", url)
    if not match:
        raise GitError("not inside a git repo with a GitHub origin")
    return match.group("owner"), match.group("name")


def rev_parse(ref: str, cwd: Path | str | None = None) -> str:
    return run_git(["rev-parse", ref], cwd=cwd).stdout.strip()


def merge_base(base_ref: str, cwd: Path | str | None = None) -> str:
    return run_git(["merge-base", "HEAD", base_ref], cwd=cwd).stdout.strip()


def commits_ahead(base_ref: str, cwd: Path | str | None = None) -> int:
    proc = run_git(["rev-list", "--count", f"{base_ref}..HEAD"], cwd=cwd)
    return int(proc.stdout.strip() or "0")


def has_upstream(cwd: Path | str | None = None) -> bool:
    proc = run_git(["rev-parse", "--abbrev-ref", "@{upstream}"], cwd=cwd, check=False)
    return proc.returncode == 0


def fetch_base(base: str, cwd: Path | str | None = None) -> None:
    run_git(["fetch", "origin", base], cwd=cwd)


def fetch_all_heads(cwd: Path | str | None = None) -> None:
    run_git(["fetch", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=cwd)


def branch_exists(name: str, cwd: Path | str | None = None, remote: bool = False) -> bool:
    ref = f"refs/remotes/origin/{name}" if remote else f"refs/heads/{name}"
    proc = run_git(["show-ref", "--verify", "--quiet", ref], cwd=cwd, check=False)
    return proc.returncode == 0


def switch_new_branch(name: str, cwd: Path | str | None = None) -> None:
    run_git(["switch", "-c", name], cwd=cwd)


def push_branch(branch: str, cwd: Path | str | None = None, set_upstream: bool = True) -> None:
    args = ["push"]
    if set_upstream:
        args += ["-u", "origin", branch]
    else:
        args += ["origin", branch]
    run_git(args, cwd=cwd)


def empty_start_commit(branch: str, goal: str, cwd: Path | str | None = None) -> str:
    """Create an empty commit without touching the index."""
    tree = rev_parse("HEAD^{tree}", cwd=cwd)
    parent = rev_parse("HEAD", cwd=cwd)
    message = f"agentsync: start – {goal}"
    new = run_git(["commit-tree", tree, "-p", parent, "-m", message], cwd=cwd).stdout.strip()
    run_git(["update-ref", f"refs/heads/{branch}", new, parent], cwd=cwd)
    return new


def glob_match(path: str, pattern: str) -> bool:
    """Match repo-relative paths against simple globs, including **."""
    path = path.replace("\\", "/").lstrip("./")
    pattern = pattern.replace("\\", "/")
    regex = ["^"]
    i = 0
    while i < len(pattern):
        if pattern[i : i + 3] == "**/":
            regex.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            regex.append(".*")
            i += 2
        elif pattern[i] == "*":
            regex.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            regex.append("[^/]")
            i += 1
        else:
            regex.append(re.escape(pattern[i]))
            i += 1
    regex.append("$")
    if re.match("".join(regex), path):
        return True
    # A trailing /** also matches the directory itself.
    if pattern.endswith("/**") and path == pattern[:-3]:
        return True
    return False


def path_ignored(path: str, patterns: list[str]) -> bool:
    norm = path.replace("\\", "/").lstrip("./")
    return any(glob_match(norm, pat) for pat in patterns)


def merge_ranges(ranges: list[list[int]]) -> list[list[int]]:
    if not ranges:
        return []
    ordered = sorted(([int(a), int(b)] for a, b in ranges), key=lambda r: (r[0], r[1]))
    merged = [ordered[0][:]]
    for start, end in ordered[1:]:
        last = merged[-1]
        if start <= last[1] + 2:  # touch or lie within 1 line
            last[1] = max(last[1], end)
        else:
            merged.append([start, end])
    return merged


_DIFF_GIT = re.compile(r"^diff --git a/(.*) b/(.*)$")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_diff_ranges(diff_text: str) -> dict[str, list[list[int]]]:
    files: dict[str, list[list[int]]] = {}
    current: str | None = None
    deleted = False
    for line in diff_text.splitlines():
        git_line = _DIFF_GIT.match(line)
        if git_line:
            current = git_line.group(1)
            deleted = False
            files.setdefault(current, [])
            continue
        if current is None:
            continue
        if line.startswith("+++ /dev/null"):
            deleted = True
            files[current] = [[1, 999999]]
            continue
        if deleted:
            continue
        hunk = _HUNK.match(line)
        if not hunk:
            continue
        start = int(hunk.group(1))
        count = 1 if hunk.group(2) is None else int(hunk.group(2))
        if count == 0:
            rng = [start, start]
        else:
            rng = [start, start + count - 1]
        files[current].append(rng)
    return {path: merge_ranges(ranges) if ranges != [[1, 999999]] else ranges for path, ranges in files.items()}


def untracked_files(cwd: Path | str | None = None) -> list[str]:
    proc = run_git(["ls-files", "--others", "--exclude-standard"], cwd=cwd)
    return [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]


def touched_files(
    base: str,
    ignore: list[str],
    cwd: Path | str | None = None,
) -> dict[str, list[list[int]]]:
    root = Path(cwd) if cwd else repo_root()
    try:
        mb = merge_base(f"origin/{base}", cwd=root)
    except GitError:
        mb = merge_base(base, cwd=root)
    proc = run_git(
        ["diff", "-U0", "--no-color", "--no-ext-diff", "-M", mb],
        cwd=root,
    )
    touched = parse_diff_ranges(proc.stdout)
    for path in untracked_files(root):
        touched.setdefault(path, [])
    return {path: ranges for path, ranges in touched.items() if not path_ignored(path, ignore)}


def merge_tree_conflicts(ref_a: str, ref_b: str, cwd: Path | str | None = None) -> list[str] | None:
    """Return conflicting files, empty list if clean, or None if the command failed."""
    proc = run_git(
        ["merge-tree", "--write-tree", "--name-only", "--no-messages", ref_a, ref_b],
        cwd=cwd,
        check=False,
    )
    if proc.returncode == 0:
        return []
    if proc.returncode == 1:
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        return lines[1:] if lines else []
    return None


def staged_files(cwd: Path | str | None = None) -> list[str]:
    proc = run_git(["diff", "--cached", "--name-only"], cwd=cwd)
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def is_windows() -> bool:
    return os.name == "nt"
