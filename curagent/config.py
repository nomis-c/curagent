"""Paths and limits, read at call time."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Config:
    SEARCH_LIMIT = 20
    HTTP_TIMEOUT = 30.0
    HTTP_RETRIES = 3
    HTTP_BACKOFF_S = 0.5
    HTTP_TRANSPORT: object | None = None

    def __init__(self) -> None:
        self._data_dir: Path | None = None

    @property
    def data_dir(self) -> Path:
        if self._data_dir is not None:
            return self._data_dir
        return ROOT / "data"

    @data_dir.setter
    def data_dir(self, path: Path) -> None:
        self._data_dir = Path(path)

    @property
    def http_cache(self) -> Path:
        return self.data_dir / "cache" / "http"

    @property
    def papers_dir(self) -> Path:
        return self.data_dir / "papers"

    @property
    def queries_dir(self) -> Path:
        return self.data_dir / "queries"

    @property
    def olostep_api_key(self) -> str:
        """Key from the environment, or from `.env` when the environment does not set it."""
        if "OLOSTEP_API_KEY" in os.environ:
            return os.environ["OLOSTEP_API_KEY"]
        return _dotenv_value("OLOSTEP_API_KEY")


def _dotenv_value(name: str) -> str:
    path = ROOT / ".env"
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        if key.strip() == name:
            return value.strip().strip('"').strip("'")
    return ""


config = Config()
