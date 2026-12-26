"""HTTP surface — spec §7.

Only endpoints this module can honestly serve today. Generation, the G1–G5
gates, the review queue and nightly recalibration are milestones M6 and M7 and
are **absent rather than stubbed**: an endpoint that exists and returns a
placeholder is worse than one that does not, because a caller writes against it
and finds out later.

The session endpoints are the interesting half. They exist because M05 owns the
in-session provisional θ (§6.10), and there is deliberately **no**
`GET /v1/sessions/{id}/theta` — the estimate is not displayable and not durable,
and an endpoint returning it is the shortest path to it appearing in a report.

Who may ask (Platform_Core v0.11.0's `candidate_guard`, on the router): a
session's routes answer only the student whose session it is — the id resolves
to its owner — and the routes whose BODY names a student (`seed`, `select`,
the ⚑) check that student in the handler. Until 2026-10-02 none of this
existed, and any caller could exclude any item from selection or read another
student's provisional estimate through `select`.
"""

from __future__ import annotations

import logging
import uuid
from typing import Literal

import yaml
from ai_core import service
from ai_core.guard import candidate_guard, require_candidate
from ai_core.identity import Principal, Role
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import bank as bank_module
from . import exposure as exposure_module
from . import flags as flags_module
from . import m04_client
from . import ontology as ontology_module
from . import review as review_module
from . import selection as selection_module
from . import session as session_module
from . import usage as usage_module
from .contracts import (
    ItemStatus,
    ProvisionalOutcome,
    Question,
    QuestionPackage,
    SelectionRequest,
    SelectionResult,
)
from .dependencies import deps
from .models_irt import BAND_TABLE_VERSION

log = logging.getLogger(__name__)


def _session_owner(session_id: str) -> str | None:
    """The student a seeded session belongs to, or None for one nobody seeded
    — the guard then lets the handler 404 rather than confirm it exists."""
    try:
        state = _SESSIONS.get(uuid.UUID(session_id))
    except ValueError:
        return None
    return str(state.candidate_id) if state is not None else None


guard = candidate_guard({"session_id": _session_owner})
router = APIRouter(prefix="/v1", tags=["questions"], dependencies=[Depends(guard)])

#: Sessions live in memory and die with the process — that is the contract, not
#: a shortcut (§6.10). A restart loses provisional estimates and costs nothing
#: durable, because M04 holds everything that matters.
_SESSIONS: dict[uuid.UUID, session_module.SessionState] = {}


class SeedRequest(BaseModel):
    candidate_id: uuid.UUID
    #: M04's posterior per concept. Absent is the normal case for a new
    #: candidate and for a checkout with no M04 running.
    posterior: dict[str, float] = Field(default_factory=dict)
    snapshot_id: str = "cold"


class ObserveRequest(BaseModel):
    concept_id: str
    outcome: ProvisionalOutcome


class CloseRequest(BaseModel):
    #: M04's recomputed posterior. It wins, silently (§6.10).
    posterior: dict[str, float] = Field(default_factory=dict)


class FlagRequest(BaseModel):
    reason: str
    note: str = ""
    candidate_id: uuid.UUID | None = None


# ── meta ─────────────────────────────────────────────────────────────────


@router.get("/deps")
def dependencies() -> dict:
    """Which upstreams are up, and what breaks without them (§6.11)."""
    concepts = ontology_module.load()
    return {
        "module": "M05",
        "dependencies": [d.model_dump(mode="json") for d in deps().statuses()],
        "degraded": [f.model_dump(mode="json") for f in deps().degraded()],
        "ontology_source": concepts.source,
        "ontology_reviewed": concepts.reviewed,
        "band_table_version": BAND_TABLE_VERSION,
        # No item in the bank has been calibrated. Every parameter set comes
        # from the band table and the spacing prior, and `params_source` on a
        # selection says so per item rather than in aggregate.
        "calibration": "none",
    }


@router.get("/ontology")
def read_ontology() -> dict:
    concepts = ontology_module.load()
    counts = bank_module.load().concept_counts()
    return {
        "version": concepts.version,
        "source": concepts.source,
        "reviewed": concepts.reviewed,
        "n_concepts": len(concepts),
        "granularity": ontology_module.granularity(counts, concepts),
    }


# ── the bank ─────────────────────────────────────────────────────────────


#: The fields that answer the question. A module asking for an item gets them —
#: M06 probes against the key points, M13 scores against the reference — and a
#: browser does not.
ANSWER_KEY = (
    "reference_answer",
    "key_points",
    "follow_ups",
    "hint_ladder",
    "misconceptions",
    "strong_answer",
)


#: Each answer field at its own empty default, read from the model rather than
#: restated, so a field added to `ANSWER_KEY` cannot be blanked with the wrong type.
_WITHHELD = {
    name: Question.model_fields[name].get_default(call_default_factory=True) for name in ANSWER_KEY
}


def _may_have_the_key(request: Request, principal: Principal | None) -> bool:
    return service.is_service(request) or (principal is not None and principal.role is Role.admin)


@router.get("/questions/{question_id}", response_model=Question)
def read_question(
    question_id: uuid.UUID,
    request: Request,
    response: Response,
    principal: Principal | None = Depends(guard),
) -> Question:
    """One item — and its answer key only for a module (or an administrator).

    Until 2026-10-02 this served every item whole to anybody holding its id:
    the reference answer, the key points M06 probes against, the follow-ups
    and the full hint ladder. A student who opened the network tab mid-
    interview had the marking scheme. The stem and the item's metadata are
    still public — they are what the student is being asked — and the four
    answer fields come back empty, with `X-Answer-Key: withheld` saying so
    rather than letting "no key points" pass for a fact about the item.

    A GROUNDED item (FR-5.22) is built from one student's own repository, and
    its stem carries their design decisions. It is theirs: anybody else is
    refused, exactly as `select` already refuses to serve it to them.
    """
    question = bank_module.load().get(question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="no such question")
    keyed = _may_have_the_key(request, principal)
    if question.grounded_for_candidate is not None and not keyed:
        require_candidate(principal, question.grounded_for_candidate)
    if keyed:
        return question
    response.headers["X-Answer-Key"] = "withheld"
    return question.model_copy(update=_WITHHELD)


@router.get(
    "/questions/{question_id}/package",
    response_model=QuestionPackage,
    dependencies=[Depends(service.require_service)],
)
def read_package(question_id: uuid.UUID, round_type: str) -> QuestionPackage:
    """What M13 receives. Its `adapters.QuestionPackage`, exactly.

    Service-only (Platform_Core v0.12.0): a package is the item's answer key
    and nothing else, so only a module holding the platform secret gets one.

    `round_type` is a required query parameter rather than a field on the item,
    because M13 resolves the rubric from a single round type and each rubric
    declares exactly one concept-bearing dimension. An item eligible in two
    round types has two packages, and which one was administered is a fact
    about the turn, not about the item.
    """
    question = bank_module.load().get(question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="no such question")
    if not question.usable_in(round_type):
        raise HTTPException(
            status_code=422,
            detail=f"item is not eligible in {round_type!r}; it allows {question.round_types}",
        )
    return _package(question, round_type)


def _package(question: Question, round_type: str) -> QuestionPackage:
    params = selection_module.parameters_for(question, round_type)
    return QuestionPackage(
        question_id=question.id,
        stem=question.stem,
        reference_answer=question.reference_answer,
        key_points=question.key_points,
        round_type=round_type,
        concepts={c.concept_id: c.weight for c in question.concepts},
        # `item` is what makes an observation θ-eligible in M04. A grounded or
        # coverage-only item sends None, and M04 then updates counts and
        # evidence and leaves the ability estimate alone — which is correct,
        # not a degradation.
        item=(
            {
                "question_id": str(question.id),
                "irt_model": params.model,
                "a": params.a,
                "b": params.b,
                "params_source": str(params.params_source),
                "bank_version": params.bank_version,
            }
            if question.theta_eligible
            else None
        ),
    )


@router.get("/bank/health")
def bank_health() -> dict:
    """§8.2. The exhaustion column is what tells you what to author next —
    without it you write more array questions, because those are easy to write."""
    loaded = bank_module.load()
    counts = loaded.concept_counts()
    gaps = ontology_module.granularity(counts)
    awaiting = sum(1 for q in loaded.questions if review_module.in_queue(q))
    n_concepts = len(ontology_module.load())
    if gaps["thin"]:
        note = (
            f"{len(gaps['thin'])} of {n_concepts} concepts have fewer than "
            f"{ontology_module.MIN_ITEMS_PER_CONCEPT} items, so M04's granularity check "
            "cannot pass yet. Authoring is the long pole and it has no code dependency."
        )
    else:
        # 2026-11-23: the bank reached three items on every concept. Saying
        # "cannot pass yet" then would send someone authoring what is done;
        # the long pole is now the review queue, so the note says that.
        note = (
            f"Every one of the {n_concepts} concepts has at least "
            f"{ontology_module.MIN_ITEMS_PER_CONCEPT} items, so M04's granularity check can pass. "
            f"{awaiting} drafted items still wait for a reviewer before they count toward a score."
        )
    # Per round type, so M06's plan-time probe can ask about one track and a
    # total cannot hide a thin corner of the bank.
    by_round_type: dict[str, dict] = {}
    for question in loaded.questions:
        if question.status.value != "active":
            continue
        for round_type in question.round_types:
            entry = by_round_type.setdefault(
                round_type, {"approved": 0, "drafts": 0, "concepts": set()}
            )
            entry["approved" if question.scored_use_approved else "drafts"] += 1
            entry["concepts"].add(question.primary_concept)
    return {
        "active": len(loaded.questions),
        "by_round_type": {
            rt: {"approved": e["approved"], "drafts": e["drafts"], "concepts": len(e["concepts"])}
            for rt, e in sorted(by_round_type.items())
        },
        "awaiting_review": awaiting,
        "review_decisions_logged": len(review_module.store().history()),
        "playlist": len(loaded.playlist),
        "concepts_covered": len(counts),
        "concepts_total": len(ontology_module.load()),
        "thin": gaps["thin"][:40],
        "n_thin": len(gaps["thin"]),
        "counts": counts,
        "note": note,
    }


@router.get("/bank/coverage")
def bank_coverage() -> dict:
    """Questions per concept: how many, at which difficulties, of which types,
    approved or drafted, in which tracks (2026-11-12). What M22 shows beside a
    goal's competencies, and what its gap list (`/v1/goals/question-gaps`) is
    computed from — the bank's own count, never a copy of it."""
    loaded = bank_module.load()
    concepts: dict[str, dict] = {}
    for question in loaded.questions:
        if question.status.value != "active":
            continue
        entry = concepts.setdefault(
            question.primary_concept,
            {"total": 0, "approved": 0, "drafts": 0, "by_difficulty": {}, "by_type": {},
             "tracks": set(), "facets": set()},
        )
        entry["total"] += 1
        entry["approved" if question.scored_use_approved else "drafts"] += 1
        band = question.difficulty_band.value
        entry["by_difficulty"][band] = entry["by_difficulty"].get(band, 0) + 1
        kind = question.question_type.value
        entry["by_type"][kind] = entry["by_type"].get(kind, 0) + 1
        entry["tracks"].update(question.round_types)
        if question.facet:
            entry["facets"].add(question.facet)
    for entry in concepts.values():
        entry["tracks"] = sorted(entry["tracks"])
        entry["facets"] = sorted(entry["facets"])
    return {"questions": sum(e["total"] for e in concepts.values()), "concepts": concepts}


class QuestionsAsked(BaseModel):
    question_ids: list[uuid.UUID] = Field(max_length=50_000)


@router.post("/bank/topics")
def bank_topics(asked: QuestionsAsked) -> dict:
    """The topic each of these questions is on, and how many questions each of those topics
    holds (2026-12-26). M06 knows which questions its students were asked and not what they are
    about; with this it can tell staff which topics somebody has run out of. A question the
    bank no longer asks is left out of both."""
    names = ontology_module.load().concepts
    wanted = set(asked.question_ids)
    active = [q for q in bank_module.load().questions if q.status.value == "active"]
    questions = {str(q.id): q.primary_concept for q in active if q.id in wanted}
    touched = set(questions.values())
    topics: dict[str, dict] = {}
    for question in active:
        concept_id = question.primary_concept
        if concept_id in touched:
            name = names[concept_id].name if concept_id in names else concept_id
            topics.setdefault(concept_id, {"name": name, "questions": 0})["questions"] += 1
    return {"questions": questions, "topics": topics}


@router.get("/bank/tracks")
def bank_tracks() -> dict:
    """The interview tracks a student can pick (2026-10-07): one per round type
    the bank holds items for — a track with no questions is never offered, so
    picking one always gets an interview in it. Names come from
    `bank/tracks.yaml`; counts say how many items are approved for scoring and
    how many are drafts awaiting review (FR-5.6)."""
    loaded = bank_module.load()
    meta = yaml.safe_load((bank_module.BANK_DIR / "tracks.yaml").read_text(encoding="utf-8")) or {}
    named = meta.get("tracks") or {}
    groups = list(meta.get("groups") or [])
    found: dict[str, dict] = {}
    for question in loaded.questions:
        if question.status.value != "active":
            continue
        for round_type in question.round_types:
            entry = found.setdefault(
                round_type, {"approved": 0, "drafts": 0, "concepts": set()}
            )
            entry["approved" if question.scored_use_approved else "drafts"] += 1
            entry["concepts"].add(question.primary_concept)
    tracks = []
    for round_type, entry in found.items():
        info = named.get(round_type) or {}
        group = info.get("group") or "Other"
        words = round_type.split("_")
        tracks.append(
            {
                "round_type": round_type,
                "title": info.get("title")
                or " ".join(w.upper() if len(w) <= 3 else w.capitalize() for w in words),
                "group": group,
                "blurb": info.get("blurb") or "",
                # What a job posting calls it when the title does not say it (M02
                # grounds a posting's subject in this track's concepts, 2026-12-20).
                "aliases": [str(a) for a in info.get("aliases") or []],
                # Which kind of interviewer runs it (M06 `panel.py`).
                "kind": info.get("kind") or "technical",
                # Asked in a mixed interview when nothing says otherwise
                # (2026-11-13, `tracks.yaml`): no goal, courses or posting.
                "mixed": bool(info.get("mixed")),
                "approved": entry["approved"],
                "drafts": entry["drafts"],
                "concepts": len(entry["concepts"]),
                # Which concepts, not only how many (2026-10-13): M06 plans a
                # mixed interview from the tracks a student's courses have
                # taught, and needs the overlap to know which those are.
                "concept_ids": sorted(entry["concepts"]),
            }
        )
    order = {g: i for i, g in enumerate(groups)}
    tracks.sort(key=lambda t: (order.get(t["group"], len(order)), t["title"]))
    return {"groups": groups, "tracks": tracks}


@router.post("/questions/{question_id}/flag")
def flag_question(
    question_id: uuid.UUID,
    request: FlagRequest,
    principal: Principal | None = Depends(guard),
) -> dict:
    """FR-5.19 / EC-5.9 / FR-5.24 — the cheapest quality signal this module has.

    The item leaves selection at once. Then M04 is asked to retract every
    observation made from it, for every student (`m04_client`); if M04 cannot
    be reached the request is queued and the response says so, because a flag
    must not fail on someone else's restart.
    """
    # A flag excludes the item for everybody, so somebody has to be asking —
    # and when the body says on whose behalf, it has to be them.
    if principal is None:
        raise HTTPException(status_code=401, detail="Sign in to flag a question.")
    if request.candidate_id is not None:
        require_candidate(principal, request.candidate_id)
    question = bank_module.load().get(question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="no such question")
    question.quality.flagged_broken += 1
    # On disk too, or the next restart hands the question straight back.
    flags_module.record(question_id, request.reason)
    log.warning("item %s flagged: %s %s", question_id, request.reason, request.note)
    retraction = m04_client.retract(question_id, reason=f"question_flagged:{request.reason}")
    if retraction.sent:
        note = (
            f"The item is excluded from future selection, and M04 retracted "
            f"{retraction.retracted} observation(s) made from it."
        )
    else:
        note = (
            "The item is excluded from future selection. M04 could not be reached, so the "
            "retraction is queued and is sent with the next one that gets through, or at the "
            "next start; until it is, "
            "the item's earlier answers may still be moving mastery."
        )
    return {
        "question_id": str(question_id),
        "flagged_broken": question.quality.flagged_broken,
        "excluded_from_selection": True,
        "retraction_sent": retraction.sent,
        "retraction_pending": retraction.pending,
        "observations_retracted": retraction.retracted,
        "note": note,
        "student_message": (
            "Thanks — I've pulled that question, and you won't see it again."
        ),
    }


# ── review queue (FR-5.6) ────────────────────────────────────────────────


class DecisionRequest(BaseModel):
    action: Literal["approve", "edit", "reject"]
    reason: str = ""
    #: Only the fields in `review.EDITABLE`; anything else is a 422.
    changes: dict = Field(default_factory=dict)


def _reviewer(principal: Principal | None) -> Principal:
    if principal is None:
        raise HTTPException(status_code=401, detail="Sign in to review questions.")
    if principal.role not in review_module.REVIEWER_ROLES:
        raise HTTPException(status_code=403, detail="Question review is for staff.")
    return principal


def _review_item(question: Question, everything: list[Question]) -> dict:
    return {
        "id": str(question.id),
        "track": review_module.track_of(question),
        "stem": question.stem,
        "reference_answer": question.reference_answer,
        "key_points": [kp.model_dump(mode="json") for kp in question.key_points],
        "difficulty_band": question.difficulty_band.value,
        "time_budget_s": question.time_budget_s,
        "concepts": [c.concept_id for c in question.concepts],
        "provenance": question.provenance.value,
        "status": question.status.value,
        # Why students reported it, oldest first; empty for an ordinary draft.
        "flags": (
            [{"reason": f["reason"], "at": f["at"]} for f in flags_module.history(str(question.id))]
            if question.quality.flagged_broken
            else []
        ),
        "checks": [c.as_dict() for c in review_module.automatic_checks(question, everything)],
        # Said in the payload so the UI cannot imply otherwise.
        "machine_verified_reference": False,
    }


@router.get("/review/queue")
def review_queue(
    track: str | None = None,
    limit: int = 1,
    offset: int = 0,
    order: str = "asked",
    principal: Principal | None = Depends(guard),
) -> dict:
    """The next drafted item(s) awaiting a human. Deterministic order, so two
    reviewers working different tracks never collide and a refresh does not
    reshuffle the page under someone's cursor.

    `offset` skips that many: an item a reviewer is unsure about, or has just
    edited (an edit keeps it in the queue), would otherwise come back first
    every time and stand between them and the rest (2026-10-14 review).

    `order=asked` (the default since 2026-11-22) puts first the drafts
    students have been asked most (usage.py): an hour of review then turns
    the most answers into scored ones. `order=track` is the old order."""
    _reviewer(principal)
    loaded = bank_module.load()
    everything = list(loaded.questions)
    pending = [q for q in everything if review_module.in_queue(q)]
    # The playlist is not reviewed item by item, but one a student reported is.
    pending += [q for q in loaded.playlist if q.quality.flagged_broken]
    if track:
        pending = [q for q in pending if review_module.track_of(q) == track]
    asked = usage_module.counts()
    by_track = (review_module.track_of, lambda q: q.primary_concept, lambda q: str(q.id))
    if order == "track":
        pending.sort(key=lambda q: tuple(f(q) for f in by_track))
    else:
        pending.sort(key=lambda q: (-asked.get(str(q.id), 0), *(f(q) for f in by_track)))
    limit = max(1, min(limit, 20))
    # Past the end wraps to the start: skipping the last item shows the first.
    start = max(0, offset) % len(pending) if pending else 0
    return {
        "remaining": len(pending),
        "offset": start,
        "items": [
            {**_review_item(q, everything), "times_asked": asked.get(str(q.id), 0)}
            for q in pending[start : start + limit]
        ],
        # Drafts students have met and that still count for nothing.
        "asked_pending": sum(1 for q in pending if asked.get(str(q.id), 0)),
    }


@router.get("/review/progress")
def review_progress(principal: Principal | None = Depends(guard)) -> dict:
    _reviewer(principal)
    asked = usage_module.counts()
    tracks: dict[str, dict[str, int]] = {}
    for q in bank_module.load().questions:
        row = tracks.setdefault(
            review_module.track_of(q),
            {"approved": 0, "pending": 0, "rejected": 0, "asked_pending": 0},
        )
        if review_module.in_queue(q):
            row["pending"] += 1
            row["asked_pending"] += 1 if asked.get(str(q.id), 0) else 0
        elif q.scored_use_approved and q.status is ItemStatus.active:
            row["approved"] += 1
        elif q.status is ItemStatus.retired:
            row["rejected"] += 1
    return {
        "tracks": tracks,
        "totals": {
            k: sum(r[k] for r in tracks.values())
            for k in ("approved", "pending", "rejected", "asked_pending")
        },
        "decisions_logged": len(review_module.store().history()),
    }


@router.get("/review/{question_id}/history")
def review_history(
    question_id: uuid.UUID, principal: Principal | None = Depends(guard)
) -> dict:
    _reviewer(principal)
    return {"history": review_module.store().history(str(question_id))}


@router.post("/review/{question_id}/decision")
def review_decision(
    question_id: uuid.UUID,
    request: DecisionRequest,
    principal: Principal | None = Depends(guard),
) -> dict:
    reviewer = _reviewer(principal)
    question = bank_module.load().get(question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="no such question")
    if not review_module.in_queue(question):
        raise HTTPException(status_code=409, detail="this item is not awaiting review")
    try:
        record = review_module.store().decide(
            question,
            action=request.action,
            principal=reviewer,
            reason=request.reason,
            changes=request.changes,
        )
    except review_module.ReviewError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"decision": record, "counts_for_scoring": question.scored_use_approved}


# ── selection ────────────────────────────────────────────────────────────


@router.post("/questions/select", response_model=SelectionResult)
def select(
    request: SelectionRequest, principal: Principal | None = Depends(guard)
) -> SelectionResult:
    """§6.6. The provisional theta comes from THIS module unless the caller says.

    `SelectionRequest.theta_provisional` used to be required of the caller,
    which put a caller in an impossible position: §6.10 says this estimate is
    ours, is never persisted and dies with the session — and any caller that
    checkpoints its own state (M06 does, after every step) would have been
    persisting it to pass it back. `ProvisionalIsNotDurable` exists to stop
    precisely that.

    So: the seeded session's estimate is the default, and an explicit
    `theta_provisional` still wins — the simulator passes one, and a test
    needs to.
    """
    require_candidate(principal, request.candidate_id)
    loaded = bank_module.load()
    state = _SESSIONS.get(request.session_id)
    if state is not None:
        # The seeded estimate is read below; it must be this student's. A
        # stranger naming themselves in the body and somebody else's session
        # id would otherwise be selected for with that person's θ.
        require_candidate(principal, state.candidate_id)
    if state is not None and not request.theta_provisional:
        request = request.model_copy(
            update={
                "theta_provisional": dict(state.theta),
                "se": dict(state.se) or request.se,
                "theta_seeded_from": state.seeded_from,
                "provisional_updates": state.updates,
                # Items already administered in this session, from the state
                # that recorded them. A caller may add its own durable history.
                "seen_item_ids": set(request.seen_item_ids) | set(state.administered),
            }
        )
    try:
        result = selection_module.select(
            loaded.questions,
            request,
            fallback_playlist=loaded.playlist,
            gate=exposure_module.Gate(exposure_module.load_parameters()),
        )
    except selection_module.NoItemAvailable as exc:
        # 409, not 500. The bank being thin for this round type is a known
        # state with a specified behaviour (§6.8 step 5) — the caller ends the
        # round and tells the student honestly, which it cannot do if this
        # looks like a crash.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if request.preview:
        return result
    # A draft served is a draft a student met (usage.py, 2026-11-22): the
    # review queue puts the ones met most first.
    served = loaded.get(result.question_id)
    if served is not None and review_module.in_queue(served):
        usage_module.record(str(result.question_id), result.round_type)
    # Every administration counts toward exposure (FR-5.12), the gated ones
    # toward the bypass rate as well (FR-5.28). The interview, never the student.
    exposure_module.record(
        result.question_id,
        served.primary_concept if served is not None else "",
        request.session_id,
        gated=result.exposure_gated,
        bypassed=result.exposure_bypassed,
    )
    return result


@router.get("/exposure")
def exposure_report(principal: Principal | None = Depends(guard)) -> dict:
    """`exposure_bypass_rate` per concept over the last week (FR-5.28, AC-5.17),
    items over the 25% cap (AC-5.6), and alerts in words when exposure control
    has stopped binding. Staff only: it is about the bank, not a student."""
    _reviewer(principal)
    return exposure_module.report()


# ── the session's provisional θ (§6.10) ──────────────────────────────────


@router.post("/sessions/{session_id}/theta/seed")
def seed_theta(
    session_id: uuid.UUID, request: SeedRequest, principal: Principal | None = Depends(guard)
) -> dict:
    # A new session has no owner for the guard to resolve; the body names one.
    require_candidate(principal, request.candidate_id)
    state = session_module.seed_from_m04(
        session_id,
        request.candidate_id,
        request.posterior or None,
        snapshot_id=request.snapshot_id,
    )
    _SESSIONS[session_id] = state
    return {
        "session_id": str(session_id),
        "seeded_from": state.seeded_from,
        "concepts": len(state.theta),
        "note": (
            "This estimate is session-scoped, is never persisted or displayed, and "
            "is discarded at close. M04 owns the durable posterior."
        ),
    }


@router.post("/sessions/{session_id}/theta/observe")
def observe(session_id: uuid.UUID, request: ObserveRequest) -> dict:
    state = _SESSIONS.get(session_id)
    if state is None:
        raise HTTPException(status_code=404, detail="no such session; seed it first")
    moved = state.observe(request.concept_id, request.outcome)
    return {
        "concept_id": request.concept_id,
        "theta_provisional": moved,
        "updates": state.updates,
    }


@router.post("/sessions/{session_id}/close")
def close_session(session_id: uuid.UUID, request: CloseRequest) -> dict:
    """§6.10 — the posterior wins, silently, and divergence is a signal."""
    state = _SESSIONS.pop(session_id, None)
    if state is None:
        raise HTTPException(status_code=404, detail="no such session")
    divergence = session_module.reconcile(state, request.posterior)
    return {
        "session_id": str(session_id),
        "updates": state.updates,
        "divergence": divergence,
        "note": (
            "Provisional θ discarded. Where M04's posterior disagreed with it, M04 "
            "is right and the student is told nothing — the number was never ours "
            "to set. Divergence beyond 0.5 logits is a calibration signal."
        ),
    }
