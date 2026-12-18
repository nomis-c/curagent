import pytest

from curagent.config import config


@pytest.fixture(autouse=True)
def _hide_olostep_key(monkeypatch):
    monkeypatch.setenv("OLOSTEP_API_KEY", "")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_data_dir", tmp_path)
    monkeypatch.setattr(config, "_input_dir", tmp_path / "input")
    monkeypatch.setattr(config, "_result_dir", tmp_path / "result")
    monkeypatch.setattr(config, "HTTP_BACKOFF_S", 0.0)
    monkeypatch.setattr(config, "HTTP_TRANSPORT", None)
    monkeypatch.setattr(config, "HTTP_RETRIES", 3)
    return config
