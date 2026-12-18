from pathlib import Path

from agentsync.gitops import parse_diff_ranges, touched_files


def git(cwd: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=True).stdout


def test_hunk_with_count():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -10,3 +10,4 @@
"""
    assert parse_diff_ranges(diff)["a.py"] == [[10, 12]]


def test_hunk_without_count():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -7 +7 @@
"""
    assert parse_diff_ranges(diff)["a.py"] == [[7, 7]]


def test_insertion_count_zero():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -5,0 +6,2 @@
"""
    assert parse_diff_ranges(diff)["a.py"] == [[5, 5]]


def test_ranges_merged():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -10,2 +10,2 @@
@@ -13,1 +13,1 @@
"""
    # 10-11 and 13 lie within 1 line, so they merge.
    assert parse_diff_ranges(diff)["a.py"] == [[10, 13]]


def test_deletion_and_untracked_and_ignore(repo: Path):
    target = repo / "curagent" / "http.py"
    target.write_text("changed\n", encoding="utf-8")
    (repo / "scratch.txt").write_text("new\n", encoding="utf-8")
    (repo / "pdocs").mkdir()
    (repo / "pdocs" / "secret.md").write_text("nope\n", encoding="utf-8")
    (repo / "README.md").unlink()

    touched = touched_files("main", [".idea/**", "pdocs/**", "data/**", ".env", "uv.lock", "*.lock", ".grok/**"], cwd=repo)
    assert "curagent/http.py" in touched
    assert touched["scratch.txt"] == []
    assert "pdocs/secret.md" not in touched
    assert touched["README.md"] == [[1, 999999]]


def test_rename_uses_old_path(repo: Path):
    git(repo, "mv", "curagent/http.py", "curagent/http_client.py")
    touched = touched_files("main", [], cwd=repo)
    assert "curagent/http.py" in touched
