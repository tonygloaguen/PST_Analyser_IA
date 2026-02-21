import json
import numpy as np
import httpx
import pytest

from pst_viewer.ollama_ai import OllamaClient, parse_strict_json, classify_email_topic

def test_parse_strict_json_extracts():
    raw = 'ok {"label":1,"score":0.8,"rationale":"x"} done'
    d = parse_strict_json(raw)
    assert d["label"] == 1
    assert d["score"] == 0.8

def test_client_embed_with_mock_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        # new API
        if request.url.path.endswith("/api/embed"):
            return httpx.Response(200, json={"embeddings": [[0.0, 1.0, 2.0]]})

        # legacy API (fallback)
        if request.url.path.endswith("/api/embeddings"):
            return httpx.Response(200, json={"embedding": [0.0, 1.0, 2.0]})
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models":[]})
        return httpx.Response(404, json={"error":"not found"})
    transport = httpx.MockTransport(handler)
    c = OllamaClient(base_url="http://test", embed_model="dummy", transport=transport, timeout_s=5)
    v = c.embed("hello")
    assert isinstance(v, np.ndarray)
    assert v.shape == (3,)
    assert float(v[1]) == 1.0


def test_client_embed_fallback_to_legacy_endpoint():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/embed"):
            return httpx.Response(404, json={"error": "not found"})
        if request.url.path.endswith("/api/embeddings"):
            return httpx.Response(200, json={"embedding": [3.0, 4.0]})
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models": []})
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(handler)
    c = OllamaClient(base_url="http://test", embed_model="dummy", transport=transport, timeout_s=5)
    v = c.embed("hello")
    assert tuple(v.tolist()) == (3.0, 4.0)


def test_client_embed_many_modern_batch():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/embed"):
            body = json.loads(request.content.decode("utf-8"))
            inp = body.get("input")
            if isinstance(inp, list):
                return httpx.Response(200, json={"embeddings": [[1.0, 0.0], [0.0, 1.0]]})
            return httpx.Response(200, json={"embeddings": [[0.5, 0.5]]})
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models": []})
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(handler)
    c = OllamaClient(base_url="http://test", embed_model="dummy", transport=transport, timeout_s=5)
    out = c.embed_many(["a", "b"])
    assert len(out) == 2
    assert tuple(out[0].tolist()) == (1.0, 0.0)
    assert tuple(out[1].tolist()) == (0.0, 1.0)


def test_client_embed_many_fallback_legacy():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/embed"):
            return httpx.Response(404, json={"error": "not found"})
        if request.url.path.endswith("/api/embeddings"):
            body = json.loads(request.content.decode("utf-8"))
            prompt = body.get("prompt")
            if prompt == "a":
                return httpx.Response(200, json={"embedding": [1.0, 2.0]})
            return httpx.Response(200, json={"embedding": [3.0, 4.0]})
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models": []})
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(handler)
    c = OllamaClient(base_url="http://test", embed_model="dummy", transport=transport, timeout_s=5)
    out = c.embed_many(["a", "b"])
    assert len(out) == 2
    assert tuple(out[0].tolist()) == (1.0, 2.0)
    assert tuple(out[1].tolist()) == (3.0, 4.0)

def test_classify_email_topic_parses_json():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/generate"):
            return httpx.Response(200, json={"response": '{"label":1,"score":0.9,"rationale":"lié"}'})
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models":[]})
        return httpx.Response(404, json={"error":"not found"})
    transport = httpx.MockTransport(handler)
    client = OllamaClient(base_url="http://test", chat_model="dummy", transport=transport, timeout_s=5)
    email = {"subject":"burnout", "sender":"hr", "to_":"me", "snippet":"surcharge", "body":"..."}
    res = classify_email_topic(client, "burnout", email)
    assert res["label"] == 1
    assert 0.0 <= res["score"] <= 1.0
