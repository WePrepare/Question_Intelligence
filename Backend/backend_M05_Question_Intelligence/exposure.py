"""Cohort exposure control (FR-5.12) and its bypass rate (FR-5.28), 2026-12-02.

Sympson–Hetter (spec §6.6): every item carries an exposure parameter `k`. When
the ranking picks an item, it is administered with probability `k`; otherwise
the next candidate is tried. A nightly pass (`jobs/exposure.py`) moves each `k`
so that no item reaches more than a quarter of a cohort's interviews (AC-5.6).

When the gate turns every candidate away, measurement wins over leak
prevention for that one selection (EC-5.10): the best item is administered
anyway and the bypass is counted. On a thin bank that branch is the steady
state, and left unmeasured it makes the whole control a no-op — so the bypass
rate is reported per concept per week (AC-5.17: under 5%), and the report says
so, in words, when the control has stopped binding.

Storage follows usage.py and review.py: an append-only JSONL log beside them,
replayed on read, and one JSON file of parameters the nightly job rewrites.
A line names the item, its primary concept, the interview (a random session id)
and when. Never a student.

Until the job has run, every `k` is 1.0: the gate accepts the ranking's first
choice, which is exactly how selection behaved before this module existed.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

log = logging.getLogger(__name__)

#: No item in more than a quarter of a cohort's interviews (spec §2.2, AC-5.6).
CAP = 0.25
#: AC-5.17: the share of gated selections that bypassed the gate, per concept
#: per week. At or above this, the control has stopped doing its job there.
BYPASS_ALERT = 0.05
#: The cohort window the rates are read over: one week, as AC-5.17 is stated.
WINDOW_DAYS = 7
#: Below this many interviews in the window an exposure rate is not a rate:
#: with one interview, every item asked is "in 100% of them". The nightly job
#: leaves every `k` at 1.0 until the cohort is this big.
MIN_SESSIONS = 20
#: Below this many gated selections on a concept, its bypass rate is shown but
#: not alerted on — two bypasses out of three is noise, not a trend.
MIN_GATED = 20
#: The job is nightly. Parameters older than this mean it has stopped running.
STALE_AFTER = timedelta(days=2)

LOG_ENV = "M05_EXPOSURE_LOG"
PARAMS_ENV = "M05_EXPOSURE_PARAMS"
_DATA = Path(__file__).resolve().parents[1] / "data"
DEFAULT_LOG = _DATA / "exposure_log.jsonl"
DEFAULT_PARAMS = _DATA / "exposure_params.json"

_lock = threading.Lock()
T = TypeVar("T")


def log_path() -> Path:
    return Path(os.environ.get(LOG_ENV) or DEFAULT_LOG)


def params_path() -> Path:
    return Path(os.environ.get(PARAMS_ENV) or DEFAULT_PARAMS)


# ── the parameters ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class Parameters:
    """Each item's `k`. An item the job has not set is 1.0 — always accepted."""

    k: dict[str, float] = field(default_factory=dict)
    computed_at: datetime | None = None
    sessions: int = 0

    def of(self, item_id: object) -> float:
        return self.k.get(str(item_id), 1.0)

    @property
    def binding(self) -> bool:
        """Whether the control limits anything at all: some item below 1.0."""
        return any(value < 1.0 for value in self.k.values())


def load_parameters() -> Parameters:
    """The job's last output, or all-ones when it has never run."""
    try:
        raw = json.loads(params_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Parameters()
    try:
        computed = datetime.fromisoformat(raw["computed_at"]) if raw.get("computed_at") else None
        k = {str(item): float(value) for item, value in (raw.get("k") or {}).items()}
        return Parameters(k=k, computed_at=computed, sessions=int(raw.get("sessions") or 0))
    except (TypeError, ValueError, KeyError):
        log.warning("M05: exposure parameters at %s are unreadable; gating nothing", params_path())
        return Parameters()


def save_parameters(params: Parameters) -> None:
    target = params_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "computed_at": params.computed_at.isoformat() if params.computed_at else None,
        "sessions": params.sessions,
        "cap": CAP,
        "k": dict(sorted(params.k.items())),
    }
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")
    tmp.replace(target)  # never a half-written file under a live selector


# ── the gate ─────────────────────────────────────────────────────────────


@dataclass
class Gate:
    """Sympson–Hetter's accept/reject, over a ranking already in order."""

    params: Parameters
    rng: random.Random = field(default_factory=random.Random)

    def choose(self, ranked: Sequence[T], item_id: Callable[[T], object]) -> tuple[T, bool]:
        """The first candidate the gate accepts, and whether it was bypassed.

        `random() < 1.0` always holds, so an item with no parameter (k = 1.0)
        is always accepted. When every candidate is refused, the best one is
        administered anyway (EC-5.10) and the second value is True.
        """
        if not ranked:
            raise ValueError("an empty ranking has nothing to gate")
        for candidate in ranked:
            if self.rng.random() < self.params.of(item_id(candidate)):
                return candidate, False
        return ranked[0], True


# ── the log ──────────────────────────────────────────────────────────────


def record(
    item_id: object,
    concept: str,
    session_id: object,
    *,
    gated: bool,
    bypassed: bool,
    at: datetime | None = None,
) -> None:
    """One administration. Never raises: a count is not worth a failed interview.

    `gated` is False for the paths the gate does not see — a forced re-test, a
    relaxed repeat, the fallback playlist — which still count toward exposure.
    """
    line = {
        "item_id": str(item_id),
        "concept": concept,
        "session_id": str(session_id),
        "gated": gated,
        "bypassed": bypassed,
        "at": (at or datetime.now(UTC)).isoformat(),
    }
    try:
        target = log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with _lock, target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except OSError as exc:
        log.warning("M05: exposure not recorded for %s: %s", item_id, exc)


@dataclass(frozen=True)
class Event:
    item_id: str
    concept: str
    session_id: str
    gated: bool
    bypassed: bool
    at: datetime


def events(*, since: datetime | None = None) -> list[Event]:
    out: list[Event] = []
    try:
        fh = log_path().open(encoding="utf-8")
    except OSError:
        return out
    with fh:
        for raw in fh:
            try:
                row = json.loads(raw)
                at = datetime.fromisoformat(row["at"])
                event = Event(
                    item_id=str(row["item_id"]),
                    concept=str(row.get("concept") or ""),
                    session_id=str(row["session_id"]),
                    gated=bool(row.get("gated")),
                    bypassed=bool(row.get("bypassed")),
                    at=at,
                )
            except (ValueError, KeyError, TypeError):
                continue
            if since is None or event.at >= since:
                out.append(event)
    return out


# ── the nightly pass ─────────────────────────────────────────────────────


def exposure_rates(window: Iterable[Event]) -> tuple[dict[str, float], int]:
    """Each item's share of the window's interviews, and how many interviews."""
    seen = list(window)
    sessions = {e.session_id for e in seen}
    if not sessions:
        return {}, 0
    reached: dict[str, set[str]] = defaultdict(set)
    for event in seen:
        reached[event.item_id].add(event.session_id)
    return {item: len(s) / len(sessions) for item, s in reached.items()}, len(sessions)


def recompute(
    previous: Parameters,
    window: Iterable[Event],
    *,
    now: datetime | None = None,
    cap: float = CAP,
) -> Parameters:
    """Move each `k` toward the cap, the operational Sympson–Hetter update.

    An item administered in a share `P(A)` of interviews under parameter `k`
    was picked by the ranking about `P(A) / k` of the time, so the `k` that
    would have held it at the cap is `cap * k / P(A)`, never above 1. An item
    nobody met in the window goes back to 1.0.
    """
    now = now or datetime.now(UTC)
    rates, sessions = exposure_rates(window)
    if sessions < MIN_SESSIONS:
        return Parameters(k={}, computed_at=now, sessions=sessions)
    k: dict[str, float] = {}
    for item, rate in rates.items():
        value = min(1.0, cap * previous.of(item) / rate) if rate > 0 else 1.0
        if value < 1.0:
            k[item] = round(value, 4)
    return Parameters(k=k, computed_at=now, sessions=sessions)


# ── the report (FR-5.28) ─────────────────────────────────────────────────


def report(*, now: datetime | None = None, params: Parameters | None = None) -> dict:
    """`exposure_bypass_rate`, per concept and overall, with alerts in words."""
    now = now or datetime.now(UTC)
    params = params or load_parameters()
    window = events(since=now - timedelta(days=WINDOW_DAYS))

    gated: Counter[str] = Counter()
    bypassed: Counter[str] = Counter()
    for event in window:
        if event.gated:
            gated[event.concept] += 1
            bypassed[event.concept] += int(event.bypassed)

    concepts = []
    alerts: list[str] = []
    for concept in sorted(gated, key=lambda c: (-bypassed[c] / gated[c], c)):
        rate = bypassed[concept] / gated[concept]
        alert = rate >= BYPASS_ALERT and gated[concept] >= MIN_GATED
        concepts.append(
            {
                "concept": concept,
                "gated": gated[concept],
                "bypassed": bypassed[concept],
                "exposure_bypass_rate": round(rate, 4),
                "alert": alert,
            }
        )
        if alert:
            alerts.append(
                f"Exposure control has stopped binding on {concept}: {rate:.0%} of this "
                f"week's selections there bypassed it (AC-5.17 allows under "
                f"{BYPASS_ALERT:.0%}). The bank is too thin on it."
            )

    rates, sessions = exposure_rates(window)
    over = (
        sorted(
            ({"item_id": i, "exposure": round(r, 4)} for i, r in rates.items() if r > CAP),
            key=lambda row: -row["exposure"],
        )
        if sessions >= MIN_SESSIONS
        else []
    )
    if over:
        alerts.append(
            f"{len(over)} item(s) reached more than {CAP:.0%} of this week's interviews (AC-5.6)."
        )

    if params.computed_at is None:
        alerts.append(
            "No exposure parameters yet: the nightly job (jobs/exposure.py) has never run, "
            "so exposure control is not limiting anything."
        )
    elif now - params.computed_at > STALE_AFTER:
        days = (now - params.computed_at).days
        alerts.append(
            f"Exposure parameters are {days} days old: the nightly job has stopped running."
        )

    total_gated = sum(gated.values())
    total_bypassed = sum(bypassed.values())
    return {
        "window_days": WINDOW_DAYS,
        "sessions": sessions,
        "exposure_bypass_rate": round(total_bypassed / total_gated, 4) if total_gated else 0.0,
        "gated": total_gated,
        "bypassed": total_bypassed,
        "concepts": concepts,
        "items_over_cap": over,
        "parameters": {
            "computed_at": params.computed_at.isoformat() if params.computed_at else None,
            "items_limited": len(params.k),
            "binding": params.binding,
        },
        "thresholds": {
            "cap": CAP,
            "bypass_alert": BYPASS_ALERT,
            "min_sessions": MIN_SESSIONS,
            "min_gated": MIN_GATED,
        },
        "alerts": alerts,
    }


__all__ = [
    "BYPASS_ALERT",
    "CAP",
    "MIN_GATED",
    "MIN_SESSIONS",
    "WINDOW_DAYS",
    "Event",
    "Gate",
    "Parameters",
    "events",
    "exposure_rates",
    "load_parameters",
    "recompute",
    "record",
    "report",
    "save_parameters",
]
