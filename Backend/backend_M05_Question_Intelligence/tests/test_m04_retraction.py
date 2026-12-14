"""FR-5.24 / EC-5.9: a flag retracts through M04, and never fails on M04's absence."""

from __future__ import annotations

import urllib.error
import uuid

import pytest
from ai_core.guard import identity_headers
from fastapi.testclient import TestClient

from backend_M05_Question_Intelligence import bank as bank_module
from backend_M05_Question_Intelligence import m04_client
from backend_M05_Question_Intelligence.app import app

from .conftest import CANDIDATE


@pytest.fixture(name="client")
def client_fixture():
    with TestClient(app, headers=identity_headers(CANDIDATE)) as client:
        yield client


def _flag(client, question):
    return client.post(
        f"/v1/questions/{question.id}/flag", json={"reason": "ambiguous", "note": ""}
    ).json()


def test_flag_calls_m04_and_reports_what_it_retracted(client, monkeypatch):
    question = bank_module.load().questions[-1]
    calls = []

    def up(url, body):
        calls.append((url, body))
        return {"retracted": 7}

    monkeypatch.setattr(m04_client, "_post", up)
    body = _flag(client, question)

    assert body["retraction_sent"] is True and body["retraction_pending"] is False
    assert body["observations_retracted"] == 7
    [(url, sent)] = calls
    assert url.endswith(f"/v1/questions/{question.id}/retract")
    assert sent["reason"] == "question_flagged:ambiguous"
    assert m04_client.pending() == []


def test_flag_queues_when_m04_is_down_and_the_retry_sends_it(client, monkeypatch):
    question = bank_module.load().questions[-1]
    body = _flag(client, question)
    assert body["retraction_sent"] is False and body["retraction_pending"] is True
    assert [r["question_id"] for r in m04_client.pending()] == [str(question.id)]

    monkeypatch.setattr(m04_client, "_post", lambda url, b: {"retracted": 1})
    assert m04_client.retry_pending() == (1, 0)
    assert m04_client.pending() == []


def test_retry_keeps_only_what_still_fails(monkeypatch):
    m04_client._enqueue(uuid.uuid4(), "a")
    m04_client._enqueue(uuid.uuid4(), "b")

    def flaky(url, body):
        if body["reason"] == "a":
            return {"retracted": 0}
        raise urllib.error.URLError("down")

    monkeypatch.setattr(m04_client, "_post", flaky)
    assert m04_client.retry_pending() == (1, 1)
    assert [r["reason"] for r in m04_client.pending()] == ["b"]


def test_the_request_carries_the_service_secret(monkeypatch):
    seen = {}

    class Resp:
        def read(self):
            return b'{"retracted": 0}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(request, timeout):
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        seen["timeout"] = timeout
        return Resp()

    monkeypatch.undo()  # drop the autouse stub so the real `_post` runs
    monkeypatch.setattr(m04_client.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("SERVICE_SECRET", "m05-test-secret")
    m04_client._post("http://127.0.0.1:8104/x", {})
    assert seen["headers"]["x-service-secret"] == "m05-test-secret"
    assert seen["timeout"] == m04_client.TIMEOUT_S
