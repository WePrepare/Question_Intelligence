"""Shared fixtures.

**No test in this repo opens a socket or calls a model.** Selection, the item
models, the cold start and the whole simulation are pure arithmetic — that is
what makes the 500-student grid a development instrument rather than a nightly
job, and it means a marker with no API key runs the same suite we do.
"""

from __future__ import annotations

import uuid

import pytest

from backend_M05_Question_Intelligence.contracts import (
    ConceptRole,
    ConceptWeight,
    DifficultyBand,
    GroundingKind,
    GroundingRef,
    ItemStatus,
    KeyPoint,
    Modality,
    Provenance,
    Question,
    SelectionRequest,
)

CANDIDATE = uuid.UUID("00000000-0000-4000-8000-000000000001")
OTHER_CANDIDATE = uuid.UUID("00000000-0000-4000-8000-000000000002")
CONSENT = uuid.UUID("00000000-0000-4000-8000-0000000000c0")


@pytest.fixture(autouse=True)
def _service_secret(monkeypatch):
    """A known platform secret, so no test reads or writes the developer's
    machine secret under their home directory (Platform_Core v0.12.0)."""
    monkeypatch.setenv("SERVICE_SECRET", "m05-test-secret")


@pytest.fixture(autouse=True)
def _m04_unreachable(monkeypatch, tmp_path):
    """No test calls the real M04 or writes the developer's pending queue.
    M04 is down by default; tests of the wiring replace `_post` themselves."""
    from backend_M05_Question_Intelligence import m04_client

    def down(url, body):
        raise ConnectionError("M04 is not running in tests")

    monkeypatch.setattr(m04_client, "_post", down)
    monkeypatch.setenv("M05_PENDING_RETRACTIONS", str(tmp_path / "pending.jsonl"))


@pytest.fixture(autouse=True)
def _usage_log(monkeypatch, tmp_path):
    """Every draft served is counted (usage.py, 2026-11-22) — into the test's
    own folder, never the developer's log."""
    monkeypatch.setenv("M05_USAGE_LOG", str(tmp_path / "usage.jsonl"))


@pytest.fixture(autouse=True)
def _review_log(monkeypatch, tmp_path):
    """Review decisions go to the test's own log (review.py). The shipped log
    (data/review_log.jsonl) approves the whole bank (2026-12-06 and 12-26); read by
    every test, no draft would be a draft. test_shipped_review_log.py reads it
    on purpose."""
    monkeypatch.setenv("M05_REVIEW_LOG", str(tmp_path / "review.jsonl"))


@pytest.fixture(autouse=True)
def _exposure_files(monkeypatch, tmp_path):
    """Every administration is logged for exposure control (exposure.py,
    2026-12-02), and the gate reads its parameters from disk — both in the
    test's own folder, never the developer's."""
    monkeypatch.setenv("M05_EXPOSURE_LOG", str(tmp_path / "exposure.jsonl"))
    monkeypatch.setenv("M05_EXPOSURE_PARAMS", str(tmp_path / "exposure_params.json"))


def make_question(
    *,
    concept: str = "concept:hashing",
    band: DifficultyBand = DifficultyBand.core,
    round_type: str = "dsa_verbal",
    secondary: list[str] | None = None,
    **overrides,
) -> Question:
    """A valid, selectable bank item. Override any field to break one rule."""
    concepts = [ConceptWeight(concept_id=concept, weight=0.7, role=ConceptRole.primary)]
    for extra in secondary or []:
        concepts.append(
            ConceptWeight(concept_id=extra, weight=0.15, role=ConceptRole.secondary)
        )
    defaults = dict(
        id=uuid.uuid4(),
        stem=f"Explain {concept.split(':')[-1].replace('_', ' ')}.",
        modality=Modality.verbal,
        round_types=[round_type],
        concepts=concepts,
        provenance=Provenance.curated,
        difficulty_band=band,
        reference_answer="A reference answer with enough substance to be scored.",
        key_points=[
            KeyPoint(id="kp_1", statement="States the average-case complexity."),
            KeyPoint(id="kp_2", statement="Explains what happens on a collision."),
        ],
        rubric_round_type=round_type,
        time_budget_s=180,
        status=ItemStatus.active,
        scored_use_approved=True,
        theta_eligible=True,
    )
    defaults.update(overrides)
    return Question(**defaults)


def make_grounded(candidate_id: uuid.UUID, **overrides) -> Question:
    """An item built from one student's repository. It must never reach anyone else."""
    fields = dict(
        provenance=Provenance.grounded,
        grounded_on=GroundingRef(
            kind=GroundingKind.repo_decision,
            source_id="repo:their-project#decision-4",
            source_module="M03",
            excerpt="chose a write-through cache in front of the orders table",
            authored_confidence=0.82,
        ),
        grounded_for_candidate=candidate_id,
        consent_id=CONSENT,
        theta_eligible=False,
        stem="In your project, why a write-through cache in front of the orders table?",
    )
    # `update`, not `**overrides` alongside the literals: a test that overrides
    # one of these is exactly the test that is checking the rule refusing it.
    fields.update(overrides)
    return make_question(**fields)


@pytest.fixture(name="bank")
def bank_fixture() -> list[Question]:
    """A small bank spanning three concepts and the difficulty range."""
    concepts = ["concept:hashing", "concept:recursion", "concept:joins"]
    bands = [
        DifficultyBand.intro,
        DifficultyBand.easy,
        DifficultyBand.core,
        DifficultyBand.hard,
        DifficultyBand.stretch,
    ]
    return [
        make_question(concept=concept, band=band)
        for concept in concepts
        for band in bands
    ]


@pytest.fixture(name="req")
def req_fixture() -> SelectionRequest:
    return SelectionRequest(
        candidate_id=CANDIDATE,
        session_id=uuid.uuid4(),
        round_type="dsa_verbal",
        theta_provisional={
            "concept:hashing": 0.0,
            "concept:recursion": 0.0,
            "concept:joins": 0.0,
        },
        theta_seeded_from="cold",
        time_remaining_s=1800,
    )


@pytest.fixture(autouse=True)
def _flag_log(monkeypatch, tmp_path):
    """A flag is written to disk and replayed at load (flags.py, 2026-12-25):
    into the test's own folder, never the developer's log. The flags a test
    raised are cleared from the bank every test shares."""
    from backend_M05_Question_Intelligence import bank as bank_module

    monkeypatch.setenv("M05_FLAG_LOG", str(tmp_path / "flags.jsonl"))
    yield
    if bank_module._cached is not None:
        for question in (*bank_module._cached.questions, *bank_module._cached.playlist):
            question.quality.flagged_broken = 0
