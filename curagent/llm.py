"""OpenAI-compatible JSON calls. Settings are read at call time from the environment, then `.env`.

`role="judge"` uses each `JUDGE_*` value when it is non-empty, and otherwise the matching `LLM_*` value.
A cached reply does not need an API key.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import httpx
from pydantic import BaseModel

from curagent.config import config
from curagent.files import atomic_write, repo_root

LLM_TIMEOUT = 180.0
_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMError(RuntimeError):
    """A model call failed. The message never includes the API key."""


def chat_json(prompt: str, system: str, model: type[BaseModel], role: str = "agent") -> BaseModel:
    """Return one validated object. JSON mode first, then one plain retry."""

    model_name = _setting(role, "MODEL")
    if not model_name:
        raise LLMError("Set LLM_MODEL in .env before a model call.")
    schema = json.dumps(model.model_json_schema(), sort_keys=True)
    full_system = system.rstrip() + "\n\nReply with one JSON object matching this schema:\n" + schema
    path = _cache_path(model_name, full_system, prompt)
    cached = _read_cache(path, model)
    if cached is not None:
        return cached

    key = _setting(role, "API_KEY")
    if not key:
        raise LLMError("Set LLM_API_KEY in .env before a new model call. A cached reply does not need a key.")
    url = _endpoint(_setting(role, "BASE_URL") or "https://api.x.ai/v1")
    messages = [
        {"role": "system", "content": full_system},
        {"role": "user", "content": prompt},
    ]
    try:
        content = _post(url, key, model_name, messages, json_mode=True)
        parsed = model.model_validate(_parse_json(content))
    except LLMError as exc:
        if str(exc) != "endpoint has no JSON mode":
            raise
        content = _post(url, key, model_name, messages, json_mode=False)
        parsed = model.model_validate(_parse_json(content))
    except ValueError:
        retry = messages + [
            {
                "role": "user",
                "content": "The last reply was not valid JSON. Return one JSON object and nothing else.",
            }
        ]
        content = _post(url, key, model_name, retry, json_mode=False)
        parsed = model.model_validate(_parse_json(content))
    atomic_write(path, parsed.model_dump_json())
    return parsed


def _setting(role: str, name: str) -> str:
    if role == "judge":
        judge = _lookup(f"JUDGE_{name}")
        if judge:
            return judge
    return _lookup(f"LLM_{name}")


def _lookup(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    return _dotenv().get(name, "").strip()


def _dotenv() -> dict[str, str]:
    path = _dotenv_path()
    if not path.is_file():
        return {}
    found: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            found[key] = value
    return found


def _dotenv_path() -> Path:
    override = os.environ.get("CURAGENT_DOTENV", "").strip()
    if override:
        return Path(override)
    return repo_root() / ".env"


def _endpoint(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/chat/completions"):
        return root
    return root + "/chat/completions"


def _cache_path(model_name: str, system: str, prompt: str) -> Path:
    digest = hashlib.sha1(f"{model_name}\n{system}\n{prompt}".encode()).hexdigest()
    return config.data_dir / "cache" / "llm" / f"{digest}.json"


def _read_cache(path: Path, model: type[BaseModel]) -> BaseModel | None:
    if not path.is_file():
        return None
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _post(url: str, key: str, model_name: str, messages: list[dict], json_mode: bool) -> str:
    payload: dict = {"model": model_name, "temperature": 0, "messages": messages}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "curagent"}
    try:
        with httpx.Client(timeout=LLM_TIMEOUT, transport=config.HTTP_TRANSPORT) as client:
            response = client.post(url, headers=headers, json=payload)
    except httpx.TransportError as exc:
        raise LLMError(f"LLM request failed: {exc.__class__.__name__}") from exc
    if response.status_code == 400 and json_mode:
        raise LLMError("endpoint has no JSON mode")
    if response.status_code == 401:
        raise LLMError("The API rejected the key (HTTP 401). Check LLM_API_KEY in .env.")
    if response.status_code != 200:
        raise LLMError(f"LLM request failed: HTTP {response.status_code}")
    try:
        body = response.json()
    except json.JSONDecodeError as exc:
        raise LLMError("LLM response was not JSON") from exc
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("LLM response had no message content") from exc
    if not isinstance(content, str) or not content.strip():
        raise LLMError("LLM response had no message content")
    return content


def _parse_json(content: str) -> dict:
    text = _JSON_FENCE.sub("", content.strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("model did not return JSON")
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("model JSON must be an object")
    return data
