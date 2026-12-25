"""File lock and atomic writes for findings.jsonl.

Parallel agent runs, the judge, and the review screen all write that file.
Every write holds the lock. A full rewrite lands via a temp file and rename.
"""

import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import fcntl


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def data_dir() -> Path:
    """Read at call time so a use case can switch the data root."""

    override = os.environ.get("CURAGENT_DATA") or os.environ.get("AICER_DATA")
    return Path(override) if override else repo_root() / "data"


def usecase_name() -> str:
    return os.environ.get("CURAGENT_USECASE") or os.environ.get("AICER_USECASE") or "tracers"


def usecase_dir(usecase: str | None = None) -> Path:
    return data_dir() / (usecase or usecase_name())


@contextmanager
def file_lock(path: Path):
    """Exclusive lock on a sibling lock file. Released on exit."""

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = Path(str(path) + ".lock")
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def atomic_write(path: Path, text: str) -> None:
    """Write the whole file, then rename it into place. Readers never see half a file."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
