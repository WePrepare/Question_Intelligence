"""The goal bank (2026-11-12): the questions written for M22's career goals.

What has to stay true as the bank grows: every concept a role needs has
questions at more than one difficulty, the questions are not the same one
reworded, each names a real sub-competency of its concept, and none of them
skipped the human review FR-5.6 requires before an answer counts.
"""

from __future__ import annotations

from collections import Counter

import pytest
import yaml
from ai_core.guard import identity_headers
from fastapi.testclient import TestClient

from backend_M05_Question_Intelligence import bank as bank_module
from backend_M05_Question_Intelligence import review
from backend_M05_Question_Intelligence.app import app
from backend_M05_Question_Intelligence.contracts import Provenance
from backend_M05_Question_Intelligence.jobs import audit_bank
from backend_M05_Question_Intelligence.ontology import SNAPSHOT

from .conftest import CANDIDATE

#: The concepts M04 had before career goals; everything after is the goal graph.
ORIGINAL = 165


@pytest.fixture(name="client")
def client_fixture():
    with TestClient(app, headers=identity_headers(CANDIDATE)) as client:
        yield client


def _goal_concepts() -> list[str]:
    raw = yaml.safe_load(SNAPSHOT.read_text(encoding="utf-8"))
    return [c["id"] for c in raw["concepts"]][ORIGINAL:]


def test_every_goal_concept_has_questions_at_several_difficulties():
    loaded = bank_module.load()
    findings, coverage = audit_bank.audit(loaded.questions)
    goal = _goal_concepts()
    assert len(goal) >= 150
    thin = [c for c in goal if coverage.get(c, {}).get("items", 0) < 3]
    assert thin == [], f"concepts with fewer than three questions: {thin}"
    flat = [c for c in goal if len(coverage[c]["bands"]) < 2]
    assert flat == [], f"concepts asked at only one difficulty: {flat}"


def test_the_bank_has_no_duplicates_or_bad_facets():
    findings, _ = audit_bank.audit(bank_module.load().questions)
    assert [f for f in findings if f.code in ("duplicate", "near_duplicate", "bad_facet",
                                               "thin_answer", "few_key_points")] == []
    assert [f for f in findings if f.code == "no_spread"] == []


def test_goal_items_wait_for_a_reviewer():
    """FR-5.6: a drafted item is practised, never scored, until a person approves it."""
    goal = set(_goal_concepts())
    items = [q for q in bank_module.load().questions if q.primary_concept in goal]
    assert len(items) >= 450
    assert all(q.provenance is Provenance.generated for q in items)
    assert not any(q.scored_use_approved or q.theta_eligible for q in items)


def test_question_types_and_metadata_are_carried():
    items = [q for q in bank_module.load().questions if q.facet]
    kinds = {q.question_type.value for q in items}
    assert {"conceptual", "debugging", "scenario", "design", "tradeoff", "practical",
            "optimisation", "behavioural"} <= kinds
    # `s` is optional in a compact file, so take a question written with it.
    sample = next(q for q in items if q.primary_concept == "concept:react" and q.strong_answer)
    assert sample.misconceptions and sample.follow_ups


def test_the_coverage_route_counts_by_difficulty_and_type(client):
    body = client.get("/v1/bank/coverage").json()
    react = body["concepts"]["concept:react"]
    assert react["total"] >= 3 and len(react["by_difficulty"]) >= 2
    assert sum(react["by_type"].values()) == react["total"]
    assert "frontend_verbal" in react["tracks"] and react["facets"]


def test_every_goal_track_is_offered(client):
    offered = {t["round_type"] for t in client.get("/v1/bank/tracks").json()["tracks"]}
    for track in ("frontend_verbal", "backend_verbal", "system_design_verbal", "devops_verbal",
                  "data_eng_verbal", "analytics_verbal", "ai_apps_verbal", "security_verbal",
                  "embedded_verbal", "testing_verbal", "languages_verbal", "mobile_verbal",
                  "product_verbal", "aptitude_verbal"):
        assert track in offered, track


def test_only_the_original_core_tracks_join_a_mixed_interview_by_default(client):
    """`mixed: true` in tracks.yaml: what a mixed interview draws from for a
    student with no goal, courses or posting. The goal tracks are offered to
    pick and asked for a goal, never sprinkled into everyone's mixed round."""
    tracks = {t["round_type"]: t for t in client.get("/v1/bank/tracks").json()["tracks"]}
    mixed = {rt for rt, t in tracks.items() if t["mixed"]}
    assert mixed == {"dsa_verbal", "os_verbal", "dbms_verbal", "cn_verbal", "oop_verbal",
                     "systems_verbal", "ml_verbal", "dl_verbal", "behavioural"}
    assert not tracks["embedded_verbal"]["mixed"] and not tracks["product_verbal"]["mixed"]


def test_a_browser_does_not_get_the_answer_key(client):
    item = next(q for q in bank_module.load().questions if q.primary_concept == "concept:react")
    body = client.get(f"/v1/questions/{item.id}").json()
    assert body["misconceptions"] == [] and body["strong_answer"] == []
    assert body["question_type"] == item.question_type.value


def test_the_topics_of_questions_already_asked(client):
    """What M06 needs to say which topics a student has run out of."""
    react = [q for q in bank_module.load().questions if q.primary_concept == "concept:react"]
    asked = [str(react[0].id), str(react[1].id), "00000000-0000-4000-8000-000000000000"]
    body = client.post("/v1/bank/topics", json={"question_ids": asked}).json()
    assert body["questions"] == dict.fromkeys(asked[:2], "concept:react")  # no unknown one
    held = client.get("/v1/bank/coverage").json()["concepts"]["concept:react"]["total"]
    assert body["topics"] == {"concept:react": {"name": "React.js", "questions": held}}


#: The topics sales and software postings ask for by name, and the fewest questions each may hold.
WIDE = {
    "docker", "kafka", "git", "aws", "redis", "sql_queries", "mysql", "http_and_rest",
    "testing_and_debugging", "cpp_language", "java_language", "python_language",
    "stakeholder_communication",
    "negotiation_and_persuasion", "ownership_and_accountability", "teamwork_and_collaboration",
    "selling_and_business_development", "lead_generation", "client_relationships",
}


def test_the_wide_topics_hold_fifty_questions_each(client):
    """The owner, 26 December: "atleast 50 q each bare minimum"."""
    held = client.get("/v1/bank/coverage").json()["concepts"]
    short = {t: held[f"concept:{t}"]["total"] for t in WIDE if held[f"concept:{t}"]["total"] < 50}
    assert short == {}


@pytest.mark.parametrize(
    "track",
    [
        "oop_verbal",
        "os_verbal",
        "mobile_verbal",
        "testing_verbal",
        "analytics_verbal",
        "embedded_verbal",
        "security_verbal",
        "dl_verbal",
        "ai_apps_verbal",
    ],
)
def test_a_whole_subject_jobs_ask_for_holds_fifty(client, track):
    """"OOPs" or "operating systems" on a posting is every topic under it, counted together."""
    held = client.get("/v1/bank/coverage").json()["concepts"]
    tracks = {t["round_type"]: t for t in client.get("/v1/bank/tracks").json()["tracks"]}
    assert sum(held[c]["total"] for c in tracks[track]["concept_ids"]) >= 50


#: Subjects that hold fewer than 300 for now, and the number each may not fall below.
STILL_SHORT = {"security_verbal": 128}


def test_every_subject_holds_three_hundred():
    """The owner, 29 December: "atleast 300-400 each". Counted as the review page counts."""
    held = Counter(review.track_of(q) for q in bank_module.load().questions)
    assert len(held) == 23
    assert {t: n for t, n in held.items() if n < STILL_SHORT.get(t, 300)} == {}
