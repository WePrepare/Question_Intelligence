"""Questions a student reported as broken (FR-5.19, EC-5.9), kept on disk.

A flag used to live only in memory (`quality.flagged_broken += 1`), so the
next restart, and every deploy is one, brought the question back after the
student had been told "you won't see it again" (found 2026-12-25). Each flag
is now appended here and replayed when the bank loads, as review decisions
are (review.py).

**A flag waits for a reviewer; it is not the last word.** It takes the
question away from everybody, so one mistaken report must be reversible: a
flagged question joins the review queue, and an `approve` made after the flag
puts it back. Order is decided by time, so replaying both logs always ends
where the people left it.

What is written is which question, why and when. Never who, and never the
student's own note: a line here outlives the student's data.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .contracts import Question

log = logging.getLogger(__name__)

LOG_ENV = "M05_FLAG_LOG"
DEFAULT_LOG = Path(__file__).resolve().parents[1] / "data" / "flag_log.jsonl"

_lock = threading.Lock()


def path() -> Path:
    return Path(os.environ.get(LOG_ENV) or DEFAULT_LOG)


def record(question_id: uuid.UUID, reason: str, *, at: datetime | None = None) -> bool:
    """Append one flag. False if it could not be written: the question is still
    out until the next restart, and a student's report must not fail on a disk."""
    line = {
        "question_id": str(question_id),
        "reason": reason[:200],
        "at": (at or datetime.now(UTC)).isoformat(),
    }
    try:
        target = path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with _lock, target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.warning("M05: flag on %s not written: %s", question_id, exc)
        return False
    return True


def history(question_id: str | None = None) -> list[dict[str, Any]]:
    target = path()
    if not target.exists():
        return []
    out = []
    for raw in target.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(raw)
            row["question_id"] = str(row["question_id"])
            datetime.fromisoformat(row["at"])
        except (ValueError, KeyError, TypeError):
            continue  # a torn last line must not stop the bank loading
        if question_id is None or row["question_id"] == question_id:
            out.append(row)
    return out


def replay(questions: Iterable[Question], decisions: Iterable[dict[str, Any]]) -> int:
    """Count each question's flags that no later approval has answered."""
    answered: dict[str, datetime] = {}
    for decision in decisions:
        if decision.get("action") == "approve" and decision.get("ts"):
            answered[str(decision.get("question_id"))] = datetime.fromisoformat(decision["ts"])
    by_id = {str(q.id): q for q in questions}
    open_flags = 0
    for row in history():
        question = by_id.get(row["question_id"])
        if question is None:
            continue
        approved_at = answered.get(row["question_id"])
        if approved_at is not None and approved_at >= datetime.fromisoformat(row["at"]):
            continue
        question.quality.flagged_broken += 1
        open_flags += 1
    return open_flags


__all__ = ["history", "path", "record", "replay"]
