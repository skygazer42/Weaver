import pytest

from tools.search import fallback_search, providers


class _Resp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _capture(monkeypatch, resp):
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, json=json, headers=headers, timeout=timeout)
        return resp

    monkeypatch.setattr(providers.requests, "post", fake_post)
    return seen


def test_keenable_search_keyless_uses_public_endpoint(monkeypatch):
    monkeypatch.setattr(providers.settings, "keenable_api_key", "")
    seen = _capture(
        monkeypatch,
        _Resp(
            payload={
                "results": [
                    {"title": "T", "url": "https://a.test/", "snippet": "S", "description": "D"},
                    {"title": "U", "url": "https://b.test/", "description": "only description"},
                ]
            }
        ),
    )

    results = providers.keenable_search("hello", max_results=3)

    assert seen["url"] == "https://api.keenable.ai/v1/search/public"
    assert seen["headers"]["X-Keenable-Title"] == "Weaver"
    assert "X-API-Key" not in seen["headers"]
    assert seen["json"] == {"query": "hello", "max_results": 3}
    assert [r["url"] for r in results] == ["https://a.test/", "https://b.test/"]
    assert results[0]["snippet"] == "S"
    assert results[1]["snippet"] == "only description"
    assert results[0]["source"] == "keenable"


def test_keenable_search_with_key_uses_keyed_endpoint(monkeypatch):
    monkeypatch.setattr(providers.settings, "keenable_api_key", "keen_test_key")
    seen = _capture(monkeypatch, _Resp(payload={"results": []}))

    assert providers.keenable_search("hello") == []

    assert seen["url"] == "https://api.keenable.ai/v1/search"
    assert seen["headers"]["X-API-Key"] == "keen_test_key"
    assert "X-Keenable-Title" not in seen["headers"]


def test_keenable_search_caps_max_results(monkeypatch):
    monkeypatch.setattr(providers.settings, "keenable_api_key", "")
    seen = _capture(monkeypatch, _Resp(payload={"results": []}))

    providers.keenable_search("hello", max_results=500)

    assert seen["json"]["max_results"] == 20


def test_keenable_search_raises_on_http_error(monkeypatch):
    monkeypatch.setattr(providers.settings, "keenable_api_key", "")
    _capture(monkeypatch, _Resp(status_code=429, text="slow down"))

    with pytest.raises(RuntimeError, match="Keenable API error \\(429\\)"):
        providers.keenable_search("hello")


def test_keenable_is_an_opt_in_fallback_engine(monkeypatch):
    assert "keenable" in fallback_search._ENGINE_HANDLERS
    monkeypatch.setitem(
        fallback_search._ENGINE_HANDLERS,
        "keenable",
        lambda *, query, max_results: [{"url": "https://keenable.example"}],
    )

    engine, results = fallback_search.run_fallback_search(
        query="hello", max_results=5, engines=["keenable"]
    )

    assert engine == "keenable"
    assert results[0]["url"] == "https://keenable.example"


def test_default_engine_is_still_tavily():
    from common.config import Settings

    assert Settings().search_engines == "tavily"
