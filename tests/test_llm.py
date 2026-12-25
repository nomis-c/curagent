import json

import httpx
import pytest
from pydantic import BaseModel

from curagent.cli import main
from curagent.config import config
from curagent.context import WINDOW_RADIUS
from curagent.llm import LLMError, assistant_message, chat_json, chat_tools
from curagent.schema import Judgement, QueryPaper
from curagent.verify import ClaimDraft, ClaimList, VerificationRecord, verify_paper


class Echo(BaseModel):
    word: str


def _isolate(monkeypatch, tmp_path):
    for name in (
        "LLM_BASE_URL",
        "LLM_MODEL",
        "LLM_API_KEY",
        "JUDGE_BASE_URL",
        "JUDGE_MODEL",
        "JUDGE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("CURAGENT_DOTENV", str(empty))
    monkeypatch.setattr(config, "_data_dir", tmp_path / "data")


def _client(monkeypatch, handler):
    monkeypatch.setattr(config, "HTTP_TRANSPORT", httpx.MockTransport(handler))


def test_json_call_is_cached_and_replayed_without_a_key(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("LLM_MODEL", "demo")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        assert body["temperature"] == 0
        assert body["response_format"] == {"type": "json_object"}
        assert request.headers["authorization"] == "Bearer test-key"
        assert str(request.url) == "https://example.test/v1/chat/completions"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"word": "ok"}'}}]})

    _client(monkeypatch, handler)
    assert chat_json("prompt", "system", Echo).word == "ok"
    monkeypatch.delenv("LLM_API_KEY")
    assert chat_json("prompt", "system", Echo).word == "ok"
    assert calls["n"] == 1


def test_invalid_json_is_retried_once(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("LLM_MODEL", "demo")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    replies = ['not json', '{"word": "second"}']

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        content = replies.pop(0)
        assert "response_format" not in body or content == "not json"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    _client(monkeypatch, handler)
    assert chat_json("prompt", "system", Echo).word == "second"
    assert replies == []


def test_missing_json_mode_is_retried_without_it(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("LLM_MODEL", "demo")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    modes = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        modes.append("response_format" in body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": "unsupported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"word": "plain"}'}}]})

    _client(monkeypatch, handler)
    assert chat_json("prompt", "system", Echo).word == "plain"
    assert modes == [True, False]


def test_rejected_key_is_not_retried(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("LLM_MODEL", "demo")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": "no"})

    _client(monkeypatch, handler)
    with pytest.raises(LLMError, match="HTTP 401"):
        chat_json("prompt", "system", Echo)
    assert calls["n"] == 1


def test_a_new_call_without_a_key_does_not_touch_the_network(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("LLM_MODEL", "demo")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network")

    _client(monkeypatch, handler)
    with pytest.raises(LLMError, match="LLM_API_KEY"):
        chat_json("prompt", "system", Echo)


def test_judge_settings_fall_back_one_value_at_a_time(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("LLM_MODEL", "base-model")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("JUDGE_MODEL", "judge-model")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen["model"] = body["model"]
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"verdict": "supported", "relation_ok": true, "role_ok": true, "reason": "yes"}'
                        }
                    }
                ]
            },
        )

    _client(monkeypatch, handler)
    result = chat_json("prompt", "system", Judgement, role="judge")
    assert result.verdict == "supported"
    assert seen == {"model": "judge-model", "url": "https://llm.example/v1/chat/completions"}


def test_dotenv_fills_an_empty_environment(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    secret = tmp_path / "local.env"
    secret.write_text(
        "LLM_BASE_URL=https://files.example/v1\nLLM_MODEL=from-file\nLLM_API_KEY=file-key\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CURAGENT_DOTENV", str(secret))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen["model"] = body["model"]
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"word": "file"}'}}]})

    _client(monkeypatch, handler)
    assert chat_json("prompt", "system", Echo).word == "file"
    assert seen == {
        "model": "from-file",
        "auth": "Bearer file-key",
        "url": "https://files.example/v1/chat/completions",
    }


class _Doc:
    ents = []


class _SilentNER:
    def pipe(self, texts, batch_size=32):
        for _ in texts:
            yield _Doc()


def test_verify_paper_judges_excerpts_and_skips_identifiers(monkeypatch):
    prompts = []

    def fake(prompt, system, model, role="agent"):
        prompts.append((role, prompt, system))
        if model is ClaimList:
            return ClaimList(
                claims=[
                    ClaimDraft(kind="target", name="PSMA", relation="binds", claim="It binds PSMA."),
                    ClaimDraft(
                        kind="disease",
                        name="prostate cancer",
                        relation=None,
                        claim="Patients had prostate cancer.",
                    ),
                    ClaimDraft(kind="note", name="ignore", relation=None, claim="no"),
                ]
            )
        return Judgement(verdict="partial", relation_ok=False, role_ok=True, reason="The wording is indirect.")

    monkeypatch.setattr("curagent.verify.chat_json", fake)
    monkeypatch.setattr("curagent.context.load_ner", lambda: _SilentNER())
    from curagent.schema import Sentence
    sentences = [
        Sentence(id="PMC1:s0001", section="abstract", paragraph=1, text="Background only."),
        Sentence(
            id="PMC1:s0008",
            section="results",
            paragraph=2,
            text="The tracer binds PSMA-11 in men with prostate cancer.",
        ),
    ]
    for offset in range(1, WINDOW_RADIUS + 1):
        sentences.append(
            Sentence(
                id=f"PMC1:p{offset:04d}",
                section="discussion",
                paragraph=2 + offset,
                text="The scanner protocol stayed the same.",
            )
        )
    sentences.append(
        Sentence(
            id="PMC1:cafe",
            section="discussion",
            paragraph=90,
            text="The cafeteria changed its menu.",
        )
    )
    paper = QueryPaper(
        pmcid="PMC1",
        title="A PSMA paper",
        source="bioc",
        sentences=sentences,
        full_text="The tracer binds PSMA-11 in men with prostate cancer. " + ("Unrelated. " * 40),
    )
    records = verify_paper("[68Ga]Ga-PSMA-11", ["[68Ga]Ga-PSMA-11", "PSMA-11"], paper)

    assert [record.kind for record in records] == ["target", "disease"]
    assert records[0].judgement.relation_ok is False
    assert records[1].judgement.relation_ok is True
    assert records[0].name == "PSMA"
    propose, judge_target, judge_disease = prompts
    assert propose[0] == "agent"
    assert "The tracer binds PSMA-11 in men with prostate cancer." in propose[1]
    assert "cafeteria" not in propose[1]
    assert "PSMA-11" in propose[1]
    assert "Q04609" not in propose[1]
    assert "Do not invent UniProt" in propose[2]
    assert judge_target[0] == "judge"
    assert "No identifier lookup was done." in judge_target[1]
    assert "The tracer binds PSMA-11 in men with prostate cancer." in judge_disease[1]
    assert "cafeteria" not in judge_disease[1]


def test_an_empty_paper_makes_no_model_call(monkeypatch):
    def fake(prompt, system, model, role="agent"):
        raise AssertionError("model")

    monkeypatch.setattr("curagent.verify.chat_json", fake)
    paper = QueryPaper(pmcid="PMC1", title="Empty", source="bioc")
    assert verify_paper("FDG", ["FDG"], paper) == []


def test_verify_command_writes_one_paper(monkeypatch, tmp_path, capsys):
    _isolate(monkeypatch, tmp_path)
    folder = tmp_path / "data" / "queries" / "18F-FDG"
    folder.mkdir(parents=True)
    for pmcid in ("PMC9", "PMC8"):
        paper = QueryPaper(pmcid=pmcid, title="FDG", source="bioc", full_text="Glucose.")
        (folder / f"{pmcid}.json").write_text(paper.model_dump_json(), encoding="utf-8")

    def fake(entity_id, names, loaded):
        assert entity_id == "[18F]FDG"
        assert loaded.pmcid == "PMC8"
        return [
            VerificationRecord(
                entity_id=entity_id,
                pmcid=loaded.pmcid,
                title=loaded.title,
                kind="target",
                name="hexokinase",
                relation="trapped_by",
                claim="FDG is trapped by hexokinase.",
                judgement=Judgement(
                    verdict="supported", relation_ok=True, role_ok=True, reason="The paper says so."
                ),
            )
        ]

    monkeypatch.setattr("curagent.cli.verify_paper", fake)
    root = tmp_path / "usecase"
    code = main(["--root", str(root), "verify", "--entity", "[18F]FDG"])
    captured = capsys.readouterr()
    assert code == 0
    assert "PMC8  target  hexokinase  supported" in captured.out
    saved = (root / "verification.jsonl").read_text(encoding="utf-8")
    assert "hexokinase" in saved
    assert "PMC9" not in saved


def _tool_reply(request):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {"id": "c1", "type": "function", "function": {"name": "search", "arguments": '{"q": "x"}'}}
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        },
    )


def _llm_env(monkeypatch, tmp_path, handler):
    monkeypatch.setattr(config, "_data_dir", tmp_path)
    monkeypatch.setattr(config, "HTTP_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setenv("CURAGENT_DOTENV", str(tmp_path / "none"))
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.setenv("LLM_API_KEY", "secret")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.test/v1")


def test_tool_step_is_cached_and_replayed_without_a_key(monkeypatch, tmp_path):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return _tool_reply(request)

    _llm_env(monkeypatch, tmp_path, handler)
    messages = [{"role": "user", "content": "hi"}]
    tools = [{"type": "function", "function": {"name": "search", "parameters": {"type": "object"}}}]
    first = chat_tools(messages, tools)
    assert first["tool_calls"] == [{"id": "c1", "name": "search", "arguments": '{"q": "x"}'}]
    assert first["usage"] == {"prompt_tokens": 7, "completion_tokens": 3}
    assert first["cached"] is False
    assert sent[0]["tools"] == tools and sent[0]["model"] == "model-a"
    assert assistant_message(first)["tool_calls"][0]["function"]["name"] == "search"

    monkeypatch.setenv("LLM_API_KEY", "")
    second = chat_tools(messages, tools)
    assert second == {**first, "cached": True}
    monkeypatch.setenv("LLM_API_KEY", "secret")
    chat_tools(messages, tools, use_cache=False)
    assert len(sent) == 2


def test_json_call_reports_its_tokens_also_from_the_cache(monkeypatch, tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"answer": "x"}'}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 2},
            },
        )

    class Answer(BaseModel):
        answer: str

    _llm_env(monkeypatch, tmp_path, handler)
    seen = []
    for _ in range(2):
        chat_json("p", "s", Answer, on_usage=lambda usage, cached: seen.append((usage, cached)))
    usage = {"prompt_tokens": 11, "completion_tokens": 2}
    assert seen == [(usage, False), (usage, True)]


def test_dotenv_value_can_point_to_an_environment_variable(monkeypatch, tmp_path):
    keys = []

    def handler(request):
        keys.append(request.headers["Authorization"])
        return _tool_reply(request)

    _llm_env(monkeypatch, tmp_path, handler)
    env = tmp_path / "env"
    env.write_text("LLM_API_KEY=${MY_PROVIDER_KEY}\n", encoding="utf-8")
    monkeypatch.setenv("CURAGENT_DOTENV", str(env))
    monkeypatch.delenv("LLM_API_KEY")
    monkeypatch.setenv("MY_PROVIDER_KEY", "from-env")
    chat_tools([{"role": "user", "content": "hi"}], [])
    assert keys == ["Bearer from-env"]


def test_a_busy_endpoint_is_retried(monkeypatch, tmp_path):
    replies = [httpx.Response(429), httpx.Response(503)]
    calls = []

    def handler(request):
        calls.append(1)
        return replies.pop(0) if replies else _tool_reply(request)

    _llm_env(monkeypatch, tmp_path, handler)
    monkeypatch.setattr(config, "HTTP_BACKOFF_S", 0.0)
    assert chat_tools([{"role": "user", "content": "hi"}], [])["tool_calls"]
    assert len(calls) == 3
