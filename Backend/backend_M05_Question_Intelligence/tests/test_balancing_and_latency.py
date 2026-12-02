"""Two requirements that were coded with no test behind them (2026-12-02).

FR-5.10  Content balancing against M02's coverage plan: a requirement still owed
         lifts an item that probes it above a more informative one that doesn't,
         and the result says that is why.
FR-5.16  Selection latency p95 under 300 ms, measured on the real bank — the
         whole of it, 1,100+ items, not a fixture.
"""

from __future__ import annotations

import time
import uuid

import pytest

from backend_M05_Question_Intelligence import bank as bank_module
from backend_M05_Question_Intelligence import exposure
from backend_M05_Question_Intelligence import selection as sel
from backend_M05_Question_Intelligence.contracts import (
    DifficultyBand,
    SelectionReason,
    SelectionRequest,
)

from .conftest import CANDIDATE, make_question

# ── FR-5.10 · content balancing ──────────────────────────────────────────


def test_coverage_debt_lifts_the_item_that_pays_it(req):
    # At theta 0 a core hashing item is the better measurement; the joins item
    # is far off the student's level. Without debt, hashing wins.
    hashing = make_question(concept="concept:hashing", band=DifficultyBand.core)
    joins = make_question(concept="concept:joins", band=DifficultyBand.stretch)
    assert sel.select([hashing, joins], req).question_id == hashing.id

    # M02 says the JD's joins requirement has not been probed yet.
    owed = req.model_copy(update={"coverage_debt": {"concept:joins": 1.0}})
    result = sel.select([hashing, joins], owed)
    assert result.question_id == joins.id
    assert result.reason is SelectionReason.coverage_debt


def test_debt_on_a_concept_no_item_carries_changes_nothing(req):
    hashing = make_question(concept="concept:hashing", band=DifficultyBand.core)
    joins = make_question(concept="concept:joins", band=DifficultyBand.stretch)
    owed = req.model_copy(update={"coverage_debt": {"concept:graphs": 1.0}})
    result = sel.select([hashing, joins], owed)
    assert result.question_id == hashing.id
    assert result.reason is not SelectionReason.coverage_debt


def test_coverage_gain_is_the_debt_the_item_addresses(req):
    item = make_question(concept="concept:joins", secondary=["concept:hashing"])
    owed = req.model_copy(update={"coverage_debt": {"concept:joins": 0.5, "concept:hashing": 0.25}})
    assert sel.coverage_gain(item, owed) == pytest.approx(0.75)
    assert sel.coverage_gain(item, req) == 0.0


# ── FR-5.16 · latency ────────────────────────────────────────────────────


@pytest.mark.gate
def test_selection_p95_is_under_300_ms_on_the_real_bank():
    """§6.6: selection runs inside a live interview turn. Measured through the
    whole path the route runs — eligibility, ranking, the exposure gate — over
    the committed bank, after one warm-up call (the bank loads once)."""
    loaded = bank_module.load()
    round_types = sorted({rt for q in loaded.questions for rt in q.round_types})
    gate = exposure.Gate(exposure.Parameters())
    sel.select(
        loaded.questions,
        SelectionRequest(
            candidate_id=CANDIDATE,
            session_id=uuid.uuid4(),
            round_type=round_types[0],
            time_remaining_s=1800,
            allow_drafts=True,
        ),
        gate=gate,
    )

    timings: list[float] = []
    for n in range(60):
        req = SelectionRequest(
            candidate_id=CANDIDATE,
            session_id=uuid.uuid4(),
            round_type=round_types[n % len(round_types)],
            time_remaining_s=1800,
            allow_drafts=True,
        )
        started = time.perf_counter()
        try:
            sel.select(loaded.questions, req, gate=gate, fallback_playlist=loaded.playlist)
        except sel.NoItemAvailable:
            pass  # a thin round type answers quickly too; that is still a selection
        timings.append(time.perf_counter() - started)

    timings.sort()
    p95 = timings[int(0.95 * (len(timings) - 1))]
    assert len(loaded.questions) > 1000, "the gate is about the real bank"
    assert p95 < 0.300, f"p95 {p95 * 1000:.0f} ms"
