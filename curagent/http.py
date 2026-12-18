"""GET with retries and a disk cache of successful responses."""

import hashlib
import os
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from curagent.config import config


class HTTPError(Exception):
    """A request failed. The message is stable enough to show the agent."""


class _Retry(Exception):
    pass


def cache_key(url: str, params: dict[str, str]) -> str:
    raw = url + "\n" + urlencode(sorted(params.items()))
    return hashlib.sha1(raw.encode()).hexdigest()


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def get(url: str, params: dict | None = None) -> str:
    """Return the response body. Successful bodies are cached; failures are not."""
    query = {key: "" if value is None else str(value) for key, value in (params or {}).items()}
    path = config.http_cache / f"{cache_key(url, query)}.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8")

    retries = config.HTTP_RETRIES
    last: _Retry | None = None
    for attempt in range(retries):
        try:
            text = _request(url, query)
        except _Retry as exc:
            last = exc
        else:
            atomic_write(path, text)
            return text
        if attempt + 1 < retries and config.HTTP_BACKOFF_S:
            time.sleep(config.HTTP_BACKOFF_S * (2**attempt))
    assert last is not None
    raise HTTPError(str(last))


def _request(url: str, params: dict[str, str]) -> str:
    kwargs: dict = {
        "timeout": config.HTTP_TIMEOUT,
        "headers": {"User-Agent": "curagent"},
        "follow_redirects": True,
    }
    if config.HTTP_TRANSPORT is not None:
        kwargs["transport"] = config.HTTP_TRANSPORT
    try:
        with httpx.Client(**kwargs) as client:
            response = client.get(url, params=params)
    except httpx.TransportError as exc:
        raise _Retry(f"HTTPError: {exc}") from exc
    if response.status_code == 200:
        return response.text
    message = f"HTTPError: {response.status_code} for {url}"
    if response.status_code == 429 or response.status_code >= 500:
        raise _Retry(message)
    raise HTTPError(message)
