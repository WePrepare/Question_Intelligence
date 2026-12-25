"""Faults found while checking the module's facts against its code (2026-12-25)."""

from __future__ import annotations

import urllib.error
import uuid

import pytest
from ai_core.guard import identity_headers
from fastapi.testclient import TestClient

from backend_M05_Question_Intelligence import bank as bank_module
from backend_M05_Question_Intelligence import m04_client
from backend_M05_Question_Intelligence import review as review_module
from backend_M05_Question_Intelligence.app import app
from backend_M05_Question_Intelligence.contracts import ItemStatus, Provenance, SelectionRequest
from backend_M05_Question_Intelligence.selection import NoItemAvailable, select

from .conftest import CANDIDATE, make_question

STAFF = {"X-Role": "admin", "X-Candidate-Id": "reviewer-1"}
STUDENT = identity_headers(CANDIDATE)


@pytest.fixture(name="client")
def client_fixture():
    with TestClient(app) as client:
        yield client


@pytest.fixture
def fresh_bank():
    """The bank as a restart would load it, and a clean one for the next test."""
    yield lambda: bank_module.load(refresh=True)
    bank_module._cached = None


def _draft(**kwargs):
    return make_question(
        provenance=Provenance.generated,
        status=ItemStatus.draft,
        scored_use_approved=False,
        theta_eligible=False,
        **kwargs,
    )


def _flag(client, question, reason="ambiguous"):
    r = client.post(
        f"/v1/questions/{question.id}/flag", headers=STUDENT, json={"reason": reason, "note": "me"}
    )
    assert r.status_code == 200
    return r.json()


# ── an approved question moves the student's level ───────────────────────


def _decide(question, action, **kwargs):
    from ai_core.identity import Principal, Role

    return review_module.store().decide(
        question, action=action, principal=Principal(role=Role.admin, subject="r"), **kwargs
    )


def test_approving_a_draft_makes_it_count_toward_the_level():
    draft = _draft()
    _decide(draft, "approve")
    assert draft.scored_use_approved and draft.theta_eligible


def test_editing_or_rejecting_takes_it_back_out():
    for action, kwargs in (
        ("edit", {"changes": {"difficulty_band": "hard"}}),
        ("reject", {"reason": "wrong"}),
    ):
        question = make_question()
        _decide(question, action, **kwargs)
        assert not question.scored_use_approved and not question.theta_eligible, action


def test_shipped_approvals_reach_the_evaluator_with_an_item(client, monkeypatch, fresh_bank):
    """What the students' levels actually depend on: the package M13 is given."""
    monkeypatch.setenv(review_module.LOG_ENV, str(review_module.DEFAULT_LOG))
    loaded = fresh_bank()
    approved = [q for q in loaded.questions if q.scored_use_approved]
    assert len(approved) > 1000
    assert [q.stem for q in approved if not q.theta_eligible] == []
    sample = next(q for q in approved if q.provenance is Provenance.generated)
    from backend_M05_Question_Intelligence.router import _package

    package = _package(sample, sample.round_types[0])
    assert package.item is not None and package.item["question_id"] == str(sample.id)


# ── a flag outlives a restart, until a reviewer answers it ───────────────


def test_a_flagged_question_is_still_out_after_a_restart(client, fresh_bank):
    question = bank_module.load().questions[-1]
    _flag(client, question)
    again = fresh_bank().get(question.id)
    assert again is not question
    assert again.quality.flagged_broken == 1


def test_the_flag_log_holds_no_student_and_no_note(client):
    from backend_M05_Question_Intelligence import flags

    _flag(client, bank_module.load().questions[-1])
    text = flags.path().read_text(encoding="utf-8")
    assert str(CANDIDATE) not in text and '"me"' not in text


def test_a_flagged_question_waits_for_a_reviewer_who_can_put_it_back(client, fresh_bank):
    question = next(q for q in bank_module.load().questions if q.scored_use_approved)
    _flag(client, question, reason="typo")
    track = review_module.track_of(question)

    def queued():
        out, offset = [], 0
        while True:
            body = client.get(
                "/v1/review/queue",
                headers=STAFF,
                params={"track": track, "limit": 20, "offset": offset},
            ).json()
            out += body["items"]
            offset += 20
            if offset >= body["remaining"]:
                return {i["id"]: i for i in out}

    assert [f["reason"] for f in queued()[str(question.id)]["flags"]] == ["typo"]
    r = client.post(
        f"/v1/review/{question.id}/decision", headers=STAFF, json={"action": "approve"}
    )
    assert r.status_code == 200
    assert question.quality.flagged_broken == 0
    assert str(question.id) not in queued()
    # Both logs replayed: the approval came after the flag, so it stands.
    assert fresh_bank().get(question.id).quality.flagged_broken == 0
    # Reported again after that, it is out again.
    _flag(client, bank_module.load().get(question.id))
    assert fresh_bank().get(question.id).quality.flagged_broken == 1


def test_a_torn_line_in_the_flag_log_does_not_stop_the_bank(client, fresh_bank):
    from backend_M05_Question_Intelligence import flags

    question = bank_module.load().questions[-1]
    _flag(client, question)
    with flags.path().open("a", encoding="utf-8") as fh:
        fh.write('{"question_id": "x", "at": "not a time"}\n{"question_')
    assert fresh_bank().get(question.id).quality.flagged_broken == 1


def test_the_fallback_playlist_does_not_bring_a_flagged_question_back():
    broken = make_question()
    broken.quality.flagged_broken = 1
    request = SelectionRequest(
        session_id=uuid.uuid4(),
        candidate_id=CANDIDATE,
        round_type=broken.round_types[0],
        target_concepts=[broken.primary_concept],
        time_remaining_s=1800,
    )
    with pytest.raises(NoItemAvailable):
        select([], request, fallback_playlist=[broken])


# ── queued retractions are sent without anybody running a job ────────────


def test_a_retraction_that_gets_through_carries_the_queued_ones(monkeypatch):
    waiting = uuid.uuid4()
    m04_client._enqueue(waiting, "question_flagged:typo")
    calls = []
    monkeypatch.setattr(m04_client, "_post", lambda url, body: calls.append(url) or {})
    threads = []
    real = m04_client.retry_soon
    monkeypatch.setattr(m04_client, "retry_soon", lambda: threads.append(real()))
    m04_client.retract(uuid.uuid4())
    for thread in threads:
        thread.join(5)
    assert any(str(waiting) in url for url in calls)
    assert m04_client.pending() == []


def test_a_flag_raised_while_the_queue_is_being_sent_is_kept(monkeypatch):
    first, during = uuid.uuid4(), uuid.uuid4()
    m04_client._enqueue(first, "a")

    def post(url, body):
        m04_client._enqueue(during, "b")
        return {}

    monkeypatch.setattr(m04_client, "_post", post)
    assert m04_client.retry_pending() == (1, 1)
    assert [r["question_id"] for r in m04_client.pending()] == [str(during)]


def test_a_torn_queue_line_does_not_block_the_rest(monkeypatch):
    m04_client._enqueue(uuid.uuid4(), "a")
    with m04_client.pending_path().open("a", encoding="utf-8") as fh:
        fh.write('{"question_id": ')
    monkeypatch.setattr(m04_client, "_post", lambda url, body: {})
    assert m04_client.retry_pending() == (1, 0)


def test_starting_up_sends_what_was_queued(monkeypatch):
    m04_client._enqueue(uuid.uuid4(), "a")
    started = []
    monkeypatch.setattr(m04_client, "retry_soon", lambda: started.append(True))
    with TestClient(app):
        pass
    assert started == [True]


def test_m04_still_down_keeps_the_queue(monkeypatch):
    m04_client._enqueue(uuid.uuid4(), "a")

    def down(url, body):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(m04_client, "_post", down)
    assert m04_client.retry_pending() == (0, 1)


# ── looking ahead is not asking ──────────────────────────────────────────


def test_a_preview_is_not_counted_as_a_question_asked(client):
    from backend_M05_Question_Intelligence import exposure, usage

    question = next(q for q in bank_module.load().questions if not q.scored_use_approved)
    body = {
        "candidate_id": str(CANDIDATE),
        "session_id": str(uuid.uuid4()),
        "round_type": question.round_types[0],
        "only_concepts": [question.primary_concept],
        "allow_drafts": True,
    }

    def ask(**extra):
        r = client.post("/v1/questions/select", headers=STUDENT, json={**body, **extra})
        assert r.status_code == 200
        return r.json()

    ask(preview=True)
    assert exposure.events() == [] and not usage.counts()
    asked = ask()
    assert [e.item_id for e in exposure.events()] == [asked["question_id"]]
