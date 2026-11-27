"""Assistant and document API (PostgreSQL; in-memory vectors; offline providers)."""

import warnings

import pytest
from sqlalchemy import create_engine

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.rag.providers import HashingEmbedder, MockLLM
from finsight.rag.vectorstore import InMemoryStore
from test_db import db_url, session_factory  # noqa: F401
from test_rag import APPLE_DOC, EVIL_DOC

pytestmark = pytest.mark.db


@pytest.fixture
def client(db_url, session_factory):  # noqa: F811
    with TestClient(create_app(create_engine(db_url))) as c:
        c.app.state.rag = (HashingEmbedder(), MockLLM(), InMemoryStore())
        yield c


def _upload(c, text, source_id="apple-q4", symbols="AAPL", **extra):
    data = {"source_id": source_id, "title": "Apple Q4 results", "license_note": "Synthetic test text",
            "publisher": "Test", "published_date": "2026-10-30", "symbols": symbols} | extra
    return c.post("/api/v1/documents", data=data, files={"file": ("q4.txt", text.encode(), "text/plain")})


def test_upload_list_query_delete(client):
    r = _upload(client, APPLE_DOC)
    assert r.status_code == 201, r.text
    assert r.json()["chunk_count"] >= 1 and r.json()["embedding_model"] == "hashing-v1-768"
    items = client.get("/api/v1/documents", params={"symbol": "AAPL"}).json()["items"]
    assert [i["source_id"] for i in items] == ["apple-q4"]
    q = client.post("/api/v1/assistant/query", json={"question": "What did Apple say about services revenue?"})
    assert q.status_code == 200, q.text
    body = q.json()
    assert body["sources"] and body["sources"][0]["cited"] and body["provider"] == "mock"
    assert client.delete("/api/v1/documents/apple-q4").json() == {"deleted": "apple-q4"}
    assert client.get("/api/v1/documents").json()["items"] == []


def test_status_reports_providers_without_secrets(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "should-never-appear")
    s = client.get("/api/v1/assistant/status").json()
    assert s["provider"] == "mock" and s["gemini_key_configured"] is True
    assert "should-never-appear" not in str(s)


def test_injection_upload_is_flagged(client):
    r = _upload(client, EVIL_DOC, source_id="evil", symbols="NVDA")
    assert r.status_code == 201 and r.json()["flags"]


def test_validation_errors(client):
    assert _upload(client, APPLE_DOC, source_id="bad id!").status_code == 422
    assert _upload(client, APPLE_DOC, license_note="").status_code == 422
    bad_type = client.post("/api/v1/documents", data={"source_id": "z", "title": "z", "license_note": "ok note"},
                           files={"file": ("z.zip", b"PK..", "application/zip")})
    assert bad_type.status_code == 400 and bad_type.json()["error"]["code"] == "invalid_document"
    assert "unsupported" in bad_type.json()["error"]["message"]
    assert client.post("/api/v1/assistant/query", json={"question": ""}).status_code == 422
    assert client.post("/api/v1/assistant/query", json={"question": "x" * 1001}).status_code == 422
    assert client.delete("/api/v1/documents/missing").status_code == 404


def test_llm_failure_is_an_explicit_error_not_a_fake_answer(client):
    class Broken:
        provider, model = "gemini", "x"

        def generate(self, *a, **k):
            raise RuntimeError("network down")

    e, _, s = client.app.state.rag
    client.app.state.rag = (e, Broken(), s)
    r = client.post("/api/v1/assistant/query", json={"question": "Apple revenue?"})
    assert r.status_code == 502 and r.json()["error"]["code"] == "llm_unavailable"
