"""Cohort exposure control (FR-5.12) and the bypass rate (FR-5.28), 2026-12-02.

The control is only as good as the measurement of its failure: on a thin bank
the gate refuses everything, the selector bypasses it every time, and without
a reported rate that looks exactly like a control that works (EC-5.10).
"""

from __future__ import annotations

import json
import random
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from ai_core.guard import identity_headers
from fastapi.testclient import TestClient

from backend_M05_Question_Intelligence import exposure
from backend_M05_Question_Intelligence import selection as sel
from backend_M05_Question_Intelligence.app import app

from .conftest import CANDIDATE, make_question

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
STAFF = {"X-Role": "admin", "X-Candidate-Id": "ops-1"}


def _gate(k: dict, seed: int = 7) -> exposure.Gate:
    return exposure.Gate(
        exposure.Parameters(k={str(i): v for i, v in k.items()}), random.Random(seed)
    )


# ── the gate ─────────────────────────────────────────────────────────────


def test_with_no_parameters_the_gate_takes_the_rankings_first_choice(bank, req):
    plain = sel.select(bank, req)
    gated = sel.select(bank, req, gate=exposure.Gate(exposure.Parameters()))
    assert gated.question_id == plain.question_id
    assert gated.exposure_gated is True and gated.exposure_bypassed is False
    assert plain.exposure_gated is False  # no gate, nothing claimed


def test_an_item_held_at_zero_gives_way_to_the_next_best(bank, req):
    first = sel.select(bank, req).question_id
    result = sel.select(bank, req, gate=_gate({first: 0.0}))
    assert result.question_id != first
    assert result.exposure_bypassed is False


def test_when_the_gate_refuses_everything_the_best_is_taken_and_counted(bank, req):
    """EC-5.10: measurement beats leak prevention in a single session."""
    first = sel.select(bank, req).question_id
    result = sel.select(bank, req, gate=_gate({q.id: 0.0 for q in bank}))
    assert result.question_id == first
    assert result.exposure_bypassed is True


def test_the_gate_accepts_in_proportion_to_k():
    items = ["a", "b"]
    gate = _gate({"a": 0.3}, seed=11)
    picks = [gate.choose(items, lambda x: x)[0] for _ in range(4000)]
    assert 0.26 < picks.count("a") / len(picks) < 0.34


def test_a_forced_retest_is_not_gated(bank, req):
    """A deliberate re-test is the Counselor's decision, not an exposure risk."""
    target = bank[3]
    forced = req.model_copy(update={"forced_item_ids": [target.id]})
    result = sel.select(bank, forced, gate=_gate({target.id: 0.0}))
    assert result.question_id == target.id
    assert result.exposure_gated is False


# ── the nightly pass ─────────────────────────────────────────────────────


def _events(spec: dict[str, int], sessions: int, *, concept: str = "concept:hashing") -> list:
    """`spec` maps an item to how many of `sessions` interviews it appeared in."""
    ids = [str(uuid.uuid4()) for _ in range(sessions)]
    out = []
    for item, reached in spec.items():
        for session_id in ids[:reached]:
            out.append(exposure.Event(item, concept, session_id, True, False, NOW))
    # Every interview administered something, so every one counts.
    for session_id in ids:
        out.append(exposure.Event("filler-" + session_id, concept, session_id, True, False, NOW))
    return out


def test_an_overexposed_item_is_held_to_the_cap():
    window = _events({"popular": 20, "rare": 2}, sessions=40)
    params = exposure.recompute(exposure.Parameters(), window, now=NOW)
    # In half the interviews under k = 1: k = 0.25 / 0.5 = 0.5.
    assert params.of("popular") == 0.5
    assert params.of("rare") == 1.0  # 5%: nowhere near the cap
    assert params.binding is True


def test_a_held_item_is_judged_by_how_often_it_was_picked_not_asked():
    """Asked in 20% of interviews while held at k = 0.5 means the ranking
    picked it 40% of the time: hold it at 0.25 * 0.5 / 0.2 = 0.625."""
    window = _events({"held": 8}, sessions=40)
    params = exposure.recompute(exposure.Parameters(k={"held": 0.5}), window, now=NOW)
    assert params.of("held") == 0.625


def test_a_small_cohort_limits_nothing():
    window = _events({"popular": 5}, sessions=exposure.MIN_SESSIONS - 1)
    params = exposure.recompute(exposure.Parameters(), window, now=NOW)
    assert params.binding is False
    assert params.sessions == exposure.MIN_SESSIONS - 1


def test_parameters_survive_a_round_trip_and_a_bad_file_gates_nothing(tmp_path):
    exposure.save_parameters(exposure.Parameters(k={"x": 0.4}, computed_at=NOW, sessions=30))
    loaded = exposure.load_parameters()
    assert loaded.of("x") == 0.4 and loaded.computed_at == NOW and loaded.sessions == 30
    exposure.params_path().write_text("{not json", encoding="utf-8")
    assert exposure.load_parameters().binding is False


# ── the report (FR-5.28) ─────────────────────────────────────────────────


def _log(concept: str, gated: int, bypassed: int, *, at: datetime = NOW) -> None:
    for n in range(gated):
        exposure.record(
            uuid.uuid4(), concept, uuid.uuid4(), gated=True, bypassed=n < bypassed, at=at
        )


def test_the_bypass_rate_is_per_concept_and_alerts_past_five_percent():
    fresh = exposure.Parameters(k={"x": 0.5}, computed_at=NOW)
    _log("concept:hashing", gated=40, bypassed=4)  # 10%: the bank is thin here
    _log("concept:joins", gated=40, bypassed=1)  # 2.5%: fine
    body = exposure.report(now=NOW, params=fresh)

    by = {c["concept"]: c for c in body["concepts"]}
    assert by["concept:hashing"]["exposure_bypass_rate"] == 0.1
    assert by["concept:hashing"]["alert"] is True
    assert by["concept:joins"]["alert"] is False
    assert body["exposure_bypass_rate"] == round(5 / 80, 4)
    assert body["concepts"][0]["concept"] == "concept:hashing"  # worst first
    assert any("stopped binding on concept:hashing" in a for a in body["alerts"])


def test_a_handful_of_selections_is_shown_but_not_alerted():
    _log("concept:joins", gated=exposure.MIN_GATED - 1, bypassed=5)
    body = exposure.report(now=NOW, params=exposure.Parameters(computed_at=NOW))
    assert body["concepts"][0]["alert"] is False
    assert not any("concept:joins" in a for a in body["alerts"])


def test_only_this_weeks_selections_count():
    _log("concept:joins", gated=30, bypassed=30, at=NOW - timedelta(days=8))
    body = exposure.report(now=NOW, params=exposure.Parameters(computed_at=NOW))
    assert body["gated"] == 0 and body["concepts"] == []


def test_the_report_says_when_the_job_never_ran_or_stopped():
    never = exposure.report(now=NOW, params=exposure.Parameters())
    assert any("never run" in a for a in never["alerts"])
    assert never["parameters"]["binding"] is False
    old = exposure.Parameters(k={"x": 0.5}, computed_at=NOW - timedelta(days=5))
    stale = exposure.report(now=NOW, params=old)
    assert any("5 days old" in a for a in stale["alerts"])


def test_an_item_over_the_cap_is_named():
    sessions = [uuid.uuid4() for _ in range(exposure.MIN_SESSIONS)]
    for session_id in sessions:
        exposure.record(
            "everywhere", "concept:hashing", session_id, gated=True, bypassed=False, at=NOW
        )
    body = exposure.report(now=NOW, params=exposure.Parameters(computed_at=NOW))
    assert body["items_over_cap"] == [{"item_id": "everywhere", "exposure": 1.0}]
    assert any("more than 25%" in a for a in body["alerts"])


# ── through the API ──────────────────────────────────────────────────────


@pytest.fixture(name="client")
def client_fixture():
    with TestClient(app) as client:
        yield client


def test_every_selection_is_logged_without_a_name(client):
    session_id = str(uuid.uuid4())
    body = {
        "candidate_id": str(CANDIDATE),
        "session_id": session_id,
        "round_type": "dsa_verbal",
        "theta_provisional": {},
        "time_remaining_s": 1800,
    }
    response = client.post("/v1/questions/select", json=body, headers=identity_headers(CANDIDATE))
    assert response.status_code == 200, response.text
    assert response.json()["exposure_gated"] is True

    lines = exposure.log_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    line = json.loads(lines[0])
    assert line["item_id"] == response.json()["question_id"]
    assert line["session_id"] == session_id and line["gated"] is True
    assert str(CANDIDATE) not in lines[0]  # the interview, never the student


def test_the_report_is_for_staff(client):
    assert client.get("/v1/exposure", headers=identity_headers(CANDIDATE)).status_code == 403
    response = client.get("/v1/exposure", headers=STAFF)
    assert response.status_code == 200
    assert set(response.json()) >= {"exposure_bypass_rate", "concepts", "alerts"}


def test_make_question_is_selectable_under_the_gate():
    """The gate needs a ranking; a one-item bank still yields one choice."""
    only = make_question()
    choice, bypassed = exposure.Gate(exposure.Parameters()).choose([only], lambda q: q.id)
    assert choice is only and bypassed is False


# ── the nightly job ──────────────────────────────────────────────────────


def test_the_job_saves_what_it_computes_and_a_dry_run_saves_nothing():
    from backend_M05_Question_Intelligence.jobs import exposure as job

    for session_id in [uuid.uuid4() for _ in range(exposure.MIN_SESSIONS * 2)][
        : exposure.MIN_SESSIONS
    ]:
        exposure.record(
            "everywhere", "concept:hashing", session_id, gated=True, bypassed=False, at=NOW
        )

    dry = job.run(dry_run=True, now=NOW)
    assert dry.of("everywhere") == 0.25
    assert not exposure.params_path().exists()

    job.run(now=NOW)
    saved = exposure.load_parameters()
    assert saved.of("everywhere") == 0.25 and saved.computed_at == NOW
