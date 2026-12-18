import httpx
import pytest

from curagent.http import HTTPError, get


def test_data_dir_follows_curagent_data_unless_a_test_pins_it(monkeypatch, tmp_path):
    from curagent.config import config

    monkeypatch.setattr(config, "_data_dir", None)
    monkeypatch.delenv("AICER_DATA", raising=False)
    monkeypatch.setenv("CURAGENT_DATA", str(tmp_path))
    assert config.data_dir == tmp_path
    assert config.papers_dir == tmp_path / "papers"
    assert config.http_cache == tmp_path / "cache" / "http"


def test_success_is_cached_and_replayed(cfg):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="body")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    assert get("https://example.test/a") == "body"
    assert get("https://example.test/a") == "body"
    assert calls["n"] == 1
    assert len(list(cfg.http_cache.glob("*.txt"))) == 1


def test_param_order_shares_one_cache_entry(cfg):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="ok")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    get("https://example.test/a", {"b": "1", "a": "2"})
    get("https://example.test/a", {"a": "2", "b": "1"})
    assert calls["n"] == 1


def test_different_params_do_not_share_a_file(cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=request.url.params["q"])

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    assert get("https://example.test/a", {"q": "one"}) == "one"
    assert get("https://example.test/a", {"q": "two"}) == "two"
    assert len(list(cfg.http_cache.glob("*.txt"))) == 2


def test_server_error_is_retried_then_cached(cfg):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, text="ok")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    assert get("https://example.test/a") == "ok"
    assert calls["n"] == 3
    assert get("https://example.test/a") == "ok"
    assert calls["n"] == 3
    cached = list(cfg.http_cache.glob("*.txt"))
    assert len(cached) == 1
    assert cached[0].read_text(encoding="utf-8") == "ok"


def test_client_error_is_not_retried_or_cached(cfg):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text="bad")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(HTTPError, match="HTTPError: 400"):
        get("https://example.test/a")
    assert calls["n"] == 1
    assert list(cfg.http_cache.glob("*.txt")) == []
