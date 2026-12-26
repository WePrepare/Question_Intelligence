"""The review log that ships with the bank (FR-5.6, review.py).

On 2026-12-06 the team's review of the whole bank was recorded: one `approve`
per item, written by ReviewStore.decide, so every item is scored. On 2026-12-26
the owner approved the 1,141 added that day, recorded the same way. The log is
the source of truth and is replayed at every boot. These tests keep it honest:
every decision is a well-formed approval of an item that exists, and each one
takes effect when the bank loads.
"""

from __future__ import annotations

import json

import pytest

from backend_M05_Question_Intelligence import bank as bank_module
from backend_M05_Question_Intelligence import review

SHIPPED = review.SHIPPED_LOG


def records() -> list[dict]:
    lines = SHIPPED.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture
def shipped_bank(monkeypatch):
    monkeypatch.setenv(review.LOG_ENV, str(SHIPPED))
    try:
        yield bank_module.load(refresh=True)
    finally:
        bank_module._cached = None  # the next test loads with its own log


def test_every_decision_is_a_reasoned_approval_by_a_reviewer():
    rows = records()
    assert rows, "the shipped log is empty"
    for row in rows:
        assert row["action"] == "approve"
        assert row["role"] in {r.value for r in review.REVIEWER_ROLES}
        assert row["reviewer"] and row["reason"].strip()
        assert row["scored_use_approved_after"] is True and row["status_after"] == "active"
        assert row["changes"] == {} and row["diff"] == {}


def test_every_decision_names_an_item_once(shipped_bank):
    ids = [row["question_id"] for row in records()]
    assert len(ids) == len(set(ids)), "an item approved twice"
    known = {str(q.id) for q in shipped_bank.questions}
    assert set(ids) <= known, (
        f"decisions for items no longer in the bank: {sorted(set(ids) - known)[:5]}"
    )


def test_every_approval_takes_effect_when_the_bank_loads(shipped_bank):
    approved = {row["question_id"] for row in records()}
    by_id = {str(q.id): q for q in shipped_bank.questions}
    for question_id in approved:
        question = by_id[question_id]
        assert question.scored_use_approved, question.stem[:60]
        assert not review.in_queue(question)
