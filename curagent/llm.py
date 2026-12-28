"""OpenAI-compatible calls. Settings are read at call time from the environment, then `.env`.

`chat_json` returns one validated object. `chat_tools` returns one step of the agent loop.
Both are cached by model and full input, so a finished run can be replayed without a key.

`role="judge"` uses each `JUDGE_*` value when it is non-empty, and otherwise the matching `LLM_*` value.
A cached reply does not need an API key.

`session` names the conversation for endpoints that route by it, such as OpenCode Go, which refuses a
request without the header. It is not part of the cache key, so two runs share a stored reply.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from pydantic import BaseModel

from curagent.config import config
from curagent.files import atomic_write, repo_root

LLM_TIMEOUT = 180.0
LLM_ATTEMPTS = 4
_VARIABLE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMError(RuntimeError):
    """A model call failed. The message never includes the API key."""


def chat_json(
    prompt: str,
    system: str,
    model: type[BaseModel],
    role: str = "agent",
    use_cache: bool = True,
    on_usage: Callable[[dict, bool], None] | None = None,
    session: str = "",
) -> BaseModel:
    """Return one validated object. JSON mode first, then one plain retry.

    `on_usage` receives the token counts and whether the reply came from the cache.
    """

    model_name = model_for(role)
    schema = json.dumps(model.model_json_schema(), sort_keys=True)
    full_system = system.rstrip() + "\n\nReply with one JSON object matching this schema:\n" + schema
    path = _cache_path(model_name, full_system, prompt)
    usage_path = path.with_suffix(".usage")
    cached = _read_cache(path, model) if use_cache else None
    if cached is not None:
        if on_usage is not None:
            on_usage(_read_usage(usage_path), True)
        return cached

    url, key = _connection(role)
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    messages = [
        {"role": "system", "content": full_system},
        {"role": "user", "content": prompt},
    ]
    try:
        content = _post(url, key, model_name, messages, True, usage, session)
        parsed = model.model_validate(_parse_json(content))
    except LLMError as exc:
        if str(exc) != "endpoint has no JSON mode":
            raise
        content = _post(url, key, model_name, messages, False, usage, session)
        parsed = model.model_validate(_parse_json(content))
    except ValueError:
        retry = messages + [
            {
                "role": "user",
                "content": "The last reply was not valid JSON. Return one JSON object and nothing else.",
            }
        ]
        content = _post(url, key, model_name, retry, False, usage, session)
        parsed = model.model_validate(_parse_json(content))
    atomic_write(usage_path, json.dumps(usage))
    atomic_write(path, parsed.model_dump_json())
    if on_usage is not None:
        on_usage(usage, False)
    return parsed


def chat_tools(messages: list[dict], tools: list[dict], role: str = "agent", use_cache: bool = True,
               session: str = "") -> dict:
    """One step of the agent loop: `content`, `tool_calls`, `usage`, and `cached`.

    Plain dicts, so the step goes back into `messages` without provider-specific fields.
    """

    model_name = model_for(role)
    raw = json.dumps([model_name, messages, tools], sort_keys=True)
    path = config.data_dir / "cache" / "llm" / "agent" / f"{hashlib.sha1(raw.encode()).hexdigest()}.json"
    if use_cache and path.is_file():
        try:
            return {**json.loads(path.read_text(encoding="utf-8")), "cached": True}
        except (OSError, ValueError):
            pass
    url, key = _connection(role)
    payload: dict = {"model": model_name, "temperature": 0, "messages": messages}
    if tools:
        payload.update({"tools": tools, "tool_choice": "auto"})
    body = _send(url, key, payload, session)
    message = _message(body)
    step = {
        "content": message.get("content") or "",
        "tool_calls": [
            {
                "id": call["id"],
                "name": call["function"]["name"],
                "arguments": call["function"].get("arguments") or "{}",
            }
            for call in message.get("tool_calls") or []
        ],
        "usage": _usage(body),
    }
    atomic_write(path, json.dumps(step))
    return {**step, "cached": False}


def assistant_message(step: dict) -> dict:
    """A `chat_tools` step as an assistant message for the conversation."""

    message: dict = {"role": "assistant", "content": step["content"] or ""}
    if step["tool_calls"]:
        message["tool_calls"] = [
            {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": call["arguments"]}}
            for call in step["tool_calls"]
        ]
    return message


def model_for(role: str = "agent") -> str:
    """The configured model name. Enough to read the cache."""

    name = _setting(role, "MODEL")
    if not name:
        raise LLMError("Set LLM_MODEL in .env before a model call.")
    return name


def _connection(role: str) -> tuple[str, str]:
    key = _setting(role, "API_KEY")
    if not key:
        raise LLMError("Set LLM_API_KEY in .env before a new model call. A cached reply does not need a key.")
    return _endpoint(_setting(role, "BASE_URL") or "https://api.x.ai/v1"), key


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
        reference = _VARIABLE.match(value)
        if reference:
            # `LLM_API_KEY=${DEEPSEEK_API_KEY}` keeps the key itself out of the file.
            value = os.environ.get(reference.group(1), "")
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


def _read_usage(path: Path) -> dict:
    try:
        return _usage({"usage": json.loads(path.read_text(encoding="utf-8"))})
    except (OSError, ValueError):
        return _usage({})


def _usage(body: dict) -> dict:
    usage = body.get("usage") or {}
    return {name: int(usage.get(name) or 0) for name in ("prompt_tokens", "completion_tokens")}


def _post(url: str, key: str, model_name: str, messages: list[dict], json_mode: bool, usage: dict,
          session: str = "") -> str:
    payload: dict = {"model": model_name, "temperature": 0, "messages": messages}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    body = _send(url, key, payload, session)
    for name, count in _usage(body).items():
        usage[name] += count
    content = _message(body).get("content")
    if not isinstance(content, str) or not content.strip():
        raise LLMError("LLM response had no message content")
    return content


def _send(url: str, key: str, payload: dict, session: str = "") -> dict:
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "curagent"}
    if session:
        headers["x-opencode-session"] = f"ses_{session}"
    for attempt in range(LLM_ATTEMPTS):
        last = attempt + 1 == LLM_ATTEMPTS
        try:
            with httpx.Client(timeout=LLM_TIMEOUT, transport=config.HTTP_TRANSPORT) as client:
                response = client.post(url, headers=headers, json=payload)
        except httpx.TransportError as exc:
            if last:
                raise LLMError(f"LLM request failed: {exc.__class__.__name__}") from exc
        else:
            if last or not (response.status_code == 429 or response.status_code >= 500):
                break
        # Several tracers run at once, so a rate limit needs a longer pause than a paper download.
        time.sleep(4 * config.HTTP_BACKOFF_S * 2**attempt)
    if response.status_code == 400 and "response_format" in payload:
        raise LLMError("endpoint has no JSON mode")
    if response.status_code == 401:
        raise LLMError("The API rejected the key (HTTP 401). Check LLM_API_KEY in .env.")
    if response.status_code != 200:
        raise LLMError(f"LLM request failed: HTTP {response.status_code}")
    try:
        body = response.json()
    except json.JSONDecodeError as exc:
        raise LLMError("LLM response was not JSON") from exc
    if not isinstance(body, dict):
        raise LLMError("LLM response was not JSON")
    return body


def _message(body: dict) -> dict:
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("LLM response had no message content") from exc
    if not isinstance(message, dict):
        raise LLMError("LLM response had no message content")
    return message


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
