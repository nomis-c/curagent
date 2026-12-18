"""GitHub protocol, GhCli (subprocess gh), and FakeGitHub for tests."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Protocol


class GitHubError(RuntimeError):
    pass


BOARD_QUERY = """
query($owner: String!, $name: String!, $label: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, labels: [$label], first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number title url isDraft headRefName baseRefName updatedAt authorAssociation author { login } body }
    }
  }
}
"""


@dataclass
class PullRequest:
    number: int
    title: str
    url: str
    is_draft: bool
    head: str
    base: str
    body: str
    author: str
    author_association: str = "COLLABORATOR"
    state: str = "OPEN"
    labels: list[str] = field(default_factory=list)
    updated_at: str = ""


@dataclass
class Comment:
    id: int
    body: str


class GitHubClient(Protocol):
    def me(self) -> str: ...
    def repo(self) -> tuple[str, str]: ...
    def list_live_prs(self, label: str) -> list[PullRequest]: ...
    def pr_for_branch(self, branch: str) -> PullRequest | None: ...
    def create_pr(
        self,
        *,
        base: str,
        head: str,
        title: str,
        body: str,
        label: str,
        draft: bool,
    ) -> PullRequest: ...
    def edit_pr_body(self, number: int, body: str) -> None: ...
    def add_label(self, number: int, label: str) -> None: ...
    def ensure_label(self, label: str) -> None: ...
    def mark_ready(self, number: int) -> None: ...
    def list_comments(self, number: int) -> list[Comment]: ...
    def create_comment(self, number: int, body: str) -> Comment: ...
    def update_comment(self, comment_id: int, body: str) -> None: ...


_client_factory: Callable[[], GitHubClient] | None = None


def set_client_factory(factory: Callable[[], GitHubClient] | None) -> None:
    global _client_factory
    _client_factory = factory


def get_client() -> GitHubClient:
    if _client_factory is not None:
        return _client_factory()
    return GhCli()


def _run_gh(args: list[str], input_text: str | None = None) -> str:
    try:
        proc = subprocess.run(
            ["gh", *args],
            text=True,
            capture_output=True,
            input=input_text,
        )
    except FileNotFoundError as exc:
        raise GitHubError("gh is missing or not logged in") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "gh failed").strip()
        low = err.lower()
        if "auth" in low or "login" in low or "gh auth" in low:
            raise GitHubError("gh is missing or not logged in")
        raise GitHubError(err.splitlines()[0] if err else "gh failed")
    return proc.stdout


class GhCli:
    def me(self) -> str:
        return _run_gh(["api", "user", "-q", ".login"]).strip()

    def repo(self) -> tuple[str, str]:
        raw = _run_gh(["repo", "view", "--json", "owner,name"])
        data = json.loads(raw)
        owner = data["owner"]["login"] if isinstance(data["owner"], dict) else data["owner"]
        return str(owner), str(data["name"])

    def list_live_prs(self, label: str) -> list[PullRequest]:
        owner, name = self.repo()
        raw = _run_gh(
            [
                "api",
                "graphql",
                "-f",
                f"query={BOARD_QUERY}",
                "-f",
                f"owner={owner}",
                "-f",
                f"name={name}",
                "-f",
                f"label={label}",
            ]
        )
        payload = json.loads(raw)
        nodes = (
            payload.get("data", {})
            .get("repository", {})
            .get("pullRequests", {})
            .get("nodes", [])
        )
        prs = []
        for node in nodes:
            author = ((node.get("author") or {}).get("login")) or ""
            prs.append(
                PullRequest(
                    number=int(node["number"]),
                    title=node.get("title") or "",
                    url=node.get("url") or "",
                    is_draft=bool(node.get("isDraft")),
                    head=node.get("headRefName") or "",
                    base=node.get("baseRefName") or "",
                    body=node.get("body") or "",
                    author=author,
                    author_association=node.get("authorAssociation") or "",
                    updated_at=node.get("updatedAt") or "",
                    labels=[label],
                )
            )
        return prs

    def pr_for_branch(self, branch: str) -> PullRequest | None:
        raw = _run_gh(
            ["pr", "list", "--head", branch, "--state", "all", "--json", "number,title,url,isDraft,headRefName,baseRefName,body,state,author,labels"],
        )
        items = json.loads(raw or "[]")
        if not items:
            return None
        item = items[0]
        labels = [lab.get("name", "") for lab in item.get("labels") or []]
        author = ((item.get("author") or {}).get("login")) or ""
        return PullRequest(
            number=int(item["number"]),
            title=item.get("title") or "",
            url=item.get("url") or "",
            is_draft=bool(item.get("isDraft")),
            head=item.get("headRefName") or branch,
            base=item.get("baseRefName") or "",
            body=item.get("body") or "",
            author=author,
            state=str(item.get("state") or "OPEN").upper(),
            labels=labels,
        )

    def create_pr(
        self,
        *,
        base: str,
        head: str,
        title: str,
        body: str,
        label: str,
        draft: bool,
    ) -> PullRequest:
        args = [
            "pr",
            "create",
            "--base",
            base,
            "--head",
            head,
            "--title",
            title,
            "--body",
            body,
            "--label",
            label,
        ]
        if draft:
            args.append("--draft")
        url = _run_gh(args).strip()
        number = int(url.rstrip("/").split("/")[-1])
        return PullRequest(
            number=number,
            title=title,
            url=url,
            is_draft=draft,
            head=head,
            base=base,
            body=body,
            author=self.me(),
            labels=[label],
        )

    def edit_pr_body(self, number: int, body: str) -> None:
        # `gh pr edit` queries classic Projects and fails on repos that still have them.
        owner, name = self.repo()
        _run_gh(
            [
                "api",
                "--method",
                "PATCH",
                f"repos/{owner}/{name}/pulls/{number}",
                "-f",
                f"body={body}",
            ]
        )

    def add_label(self, number: int, label: str) -> None:
        owner, name = self.repo()
        _run_gh(
            [
                "api",
                "--method",
                "POST",
                f"repos/{owner}/{name}/issues/{number}/labels",
                "-f",
                f"labels[]={label}",
            ]
        )

    def ensure_label(self, label: str) -> None:
        _run_gh(
            [
                "label",
                "create",
                label,
                "--color",
                "0E8A16",
                "--description",
                "agentsync: an agent is working on this",
                "--force",
            ]
        )

    def mark_ready(self, number: int) -> None:
        try:
            _run_gh(["pr", "ready", str(number)])
        except GitHubError:
            return

    def list_comments(self, number: int) -> list[Comment]:
        owner, name = self.repo()
        raw = _run_gh(["api", f"repos/{owner}/{name}/issues/{number}/comments", "--paginate"])
        items = json.loads(raw or "[]")
        return [Comment(id=int(item["id"]), body=item.get("body") or "") for item in items]

    def create_comment(self, number: int, body: str) -> Comment:
        owner, name = self.repo()
        raw = _run_gh(
            ["api", f"repos/{owner}/{name}/issues/{number}/comments", "-f", f"body={body}"]
        )
        item = json.loads(raw)
        return Comment(id=int(item["id"]), body=item.get("body") or body)

    def update_comment(self, comment_id: int, body: str) -> None:
        owner, name = self.repo()
        _run_gh(
            [
                "api",
                "--method",
                "PATCH",
                f"repos/{owner}/{name}/issues/comments/{comment_id}",
                "-f",
                f"body={body}",
            ]
        )


class FakeGitHub:
    def __init__(self, login: str = "alice", owner: str = "nomis-c", name: str = "curagent"):
        self.login = login
        self.owner = owner
        self.name = name
        self.prs: dict[int, PullRequest] = {}
        self.comments: dict[int, list[Comment]] = {}
        self.labels: set[str] = set()
        self.next_pr = 1
        self.next_comment = 1
        self.fail_draft = False
        self.created_drafts: list[bool] = []

    def me(self) -> str:
        return self.login

    def repo(self) -> tuple[str, str]:
        return self.owner, self.name

    def list_live_prs(self, label: str) -> list[PullRequest]:
        return [
            pr
            for pr in self.prs.values()
            if pr.state == "OPEN" and label in pr.labels
        ]

    def pr_for_branch(self, branch: str) -> PullRequest | None:
        matches = [pr for pr in self.prs.values() if pr.head == branch]
        if not matches:
            return None
        matches.sort(key=lambda pr: pr.number, reverse=True)
        return matches[0]

    def create_pr(
        self,
        *,
        base: str,
        head: str,
        title: str,
        body: str,
        label: str,
        draft: bool,
    ) -> PullRequest:
        self.created_drafts.append(draft)
        if draft and self.fail_draft:
            raise GitHubError("draft pull requests are not supported")
        number = self.next_pr
        self.next_pr += 1
        pr = PullRequest(
            number=number,
            title=title,
            url=f"https://github.com/{self.owner}/{self.name}/pull/{number}",
            is_draft=draft,
            head=head,
            base=base,
            body=body,
            author=self.login,
            labels=[label],
        )
        self.prs[number] = pr
        self.comments.setdefault(number, [])
        return pr

    def edit_pr_body(self, number: int, body: str) -> None:
        self.prs[number].body = body

    def add_label(self, number: int, label: str) -> None:
        if label not in self.prs[number].labels:
            self.prs[number].labels.append(label)

    def ensure_label(self, label: str) -> None:
        self.labels.add(label)

    def mark_ready(self, number: int) -> None:
        if number in self.prs:
            self.prs[number].is_draft = False

    def list_comments(self, number: int) -> list[Comment]:
        return list(self.comments.get(number, []))

    def create_comment(self, number: int, body: str) -> Comment:
        comment = Comment(id=self.next_comment, body=body)
        self.next_comment += 1
        self.comments.setdefault(number, []).append(comment)
        return comment

    def update_comment(self, comment_id: int, body: str) -> None:
        for comments in self.comments.values():
            for comment in comments:
                if comment.id == comment_id:
                    comment.body = body
                    return
        raise GitHubError(f"comment {comment_id} not found")

    def seed_pr(self, pr: PullRequest) -> None:
        self.prs[pr.number] = pr
        self.next_pr = max(self.next_pr, pr.number + 1)
        self.comments.setdefault(pr.number, [])
