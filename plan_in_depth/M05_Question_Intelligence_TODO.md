# M05 — TODO · Question Intelligence


> **Completion: 95%** — 25 of 28 functional requirements met, 3 partially (FR-5.24 met 2026-12-15: a flag now retracts every observation made from the item through M04's `POST /v1/questions/{id}/retract`, queued and retried if M04 is down; before that, 24 of 28 and 4 partly, 93%; 2026-12-02, per-requirement table below — the first time this file has one). Built that day: cohort exposure control (FR-5.12, Sympson–Hetter in the live selector) and its bypass-rate report (FR-5.28, `GET /v1/exposure`), plus tests for content balancing (FR-5.10) and the 300 ms selection budget (FR-5.16; measured p95 2.6 ms over 1,133 items). Partial: IRT calibration from responses (FR-5.8), nightly re-calibration and drift (FR-5.17) and item quality stats (FR-5.18) all wait on persisted outcomes, which M05 still keeps in memory.
>
> _Method: `(met + ½ × partial) ÷ total`, audited against shipped code, 2026-08-28; re-checked 2026-10-04: unchanged; re-checked 2026-10-17: FR-5.6 built (84% → 88%). Re-audited 2026-12-02 requirement by requirement against code and tests (88% → 93%). One measure applied the same way to all nineteen modules so they compare; it counts requirements, not screens or gates._

Running list for **M05 Question Intelligence**.
Spec: [M05_Question_Intelligence.md](M05_Question_Intelligence.md)

> **Read this first when starting a session on M05.** It is the running state
> of the module: what is done, what is next, and what is deliberately deferred.
> Update it as things land — a stale list is worse than no list, because the
> next session trusts it.

- **Phase:** 1-2 · **Owner:** E3 · **Ports:** API `8105`, web `5205`
- **Repo:** `Question_Intelligence`

Legend: ✅ done · 🟡 partly done · ⬜ not started

### 2026-09-17 — two seams M06 found on its first real call

- **`/questions/select` now fills the provisional θ itself** from the seeded
  session, when the caller sends none. It used to require the caller to pass
  it, which put M06 in an impossible position: §6.10 says the estimate is
  ours, is never persisted and dies at close — and M06 checkpoints its own
  state after every step, so passing it back meant writing it down.
  `ProvisionalIsNotDurable` exists to prevent exactly that. An explicit
  `theta_provisional` still wins, because the simulator passes one.
- **`Bank.get()` searches the fallback playlist too.** `select()` falls back to
  it by design (§6.8 step 5) and the id it returned then 404'd on
  `GET /questions/{id}` — so a caller handed a playlist item had to treat a
  working bank as an absent one, which is what M06 did.

Both are covered by `tests/test_session_seam.py`, and both mutations fail it.

### 2026-10-02 — asks from M06

- ✅ **`POST /questions/{id}/flag` takes any caller** — fixed 2026-10-02. M05 is on
  Platform_Core v0.11.0 with `candidate_guard` on its router. A session's
  routes answer only its owner, and `seed`, `select` and the ⚑ check the
  student their body names. `select` also refuses to read another student's
  seeded estimate. `tests/test_guard.py` covers it, and two mutations fail it.
- ✅ **`GET /questions/{id}` served the answer key to any caller** — fixed
  2026-10-02 on Platform_Core v0.12.0. A browser gets the stem and metadata;
  `reference_answer`, `key_points`, `follow_ups` and `hint_ladder` come back
  empty with `X-Answer-Key: withheld`. A module holding the platform secret
  (`ai_core.service`) or an admin gets the whole item; `/package` is
  service-only. Found on the way: a GROUNDED item (FR-5.22) was readable by
  any student holding its id, though `select` never served it to them — it is
  now its own student's only. `tests/test_answer_key.py`; three mutations fail it.
  M06 and M13 send the secret.
- ✅ **EC-5.9's retraction is wired** (2026-12-15, FR-5.24). `m04_client.retract` calls M04's
  `POST /v1/questions/{id}/retract`, which retracts every student's observations from the item and
  recomputes each affected belief. M04 down: the request is queued (`data/pending_retractions.jsonl`)
  and `jobs/retry_retractions.py` sends it; the flag response says `retraction_pending`. Schedule
  that job. Observations written before M04's `question_id` column need its `jobs/backfill_questions`.

- ✅ (standing, M06 review Part 5) `difficulty_offset` on `SelectionRequest` — built
  2026-10-22 (`offset_for`, `tests/test_selection.py`); this line had not been updated.
- ✅ (standing) Per-round-type counts on `/bank/health` — built 2026-12-14
  (`by_round_type`: approved, drafts, concepts for each track), tested against `/bank/tracks`.

### 2026-10-07/08 — tracks, drafted questions, and not the same question again

- ✅ **Tracks** (`aecd45b`): `GET /v1/bank/tracks` names each round type the
  bank can serve — its title, group, blurb, `kind` (technical or
  behavioural) and counts of approved and drafted items. M06's setup page
  offers exactly these.
- ✅ **Drafted questions for every track** (`c438329`): 292 items written by
  `jobs/draft_items.py` into `bank/*.drafted.yaml`, **unreviewed**. A caller
  that sends `allow_drafts` may be served one when nothing approved fits; the
  response says `scored_use: false`, and M06 asks it, never scores it, never
  moves θ for it. Approving them is FR-5.6's queue — built 2026-10-14 (below);
  the approving is the team's decision, not code's.
- ✅ **The ontology snapshot** (`67023fe`): M04's 156 concepts, the 36
  machine-learning ones included (M04 `f710a2c`, the user's decision).
- ✅ **Not the last question again** (`e62ddee`, `tests/test_variety.py`): a
  selection request may carry `asked_this_session`; an item on the concept
  just asked is weighed ×0.3, each repeat of a concept in the session halves
  it again, and a stem whose content words overlap one already asked by a
  quarter or more (Jaccard ≥ 0.25) is weighed ×0.2.

### 2026-10-13/14 — the human review queue (FR-5.6), and tracks that name their concepts

- ✅ **FR-5.6, the human review queue** (`f5b520e`, abhinav): `review.py`, with
  `GET /v1/review/queue`, `/review/progress`, `/review/{id}/history` and
  `POST /review/{id}/decision`. Approve; reject, which needs a reason (G3
  failures are how a generation prompt gets fixed, EC-5.7); or edit, which
  keeps the item in the queue and records the diff (uneditable fields are
  refused). Decisions append to a JSONL log replayed over the bank at load,
  so an approval survives a restart and is an auditable fact: who, when, what
  changed, why. Approval is the only thing that moves a drafted item into
  scored use, and `/bank/health` counts what awaits review. The dedicated
  `reviewer` role or staff decide; a researcher cannot. `tests/test_review.py`,
  15 tests.
- ✅ **Platform_Core v0.38.0** (`da969e1`): the `reviewer` role the queue reads
  was missing from the pinned v0.12.0, so M05 failed to start. The pin moved,
  and the queue takes an `offset`, so a reviewer can skip an item without
  deciding it.
- ✅ **The queue has a screen**: Platform_Shell's Question review page
  (`/questions/review`, shell `88852f8`) — each track's progress, for the
  reviewer role and staff; a reviewer's Today leads with it.
- ✅ **Tracks name their concepts** (`dfb002a`): `/v1/bank/tracks` carries each
  track's `concept_ids`, so M06 can tell which tracks a student's courses
  cover.
- ✅ **`Backend/data/review_log.jsonl` is in git** (6 Dec): approvals of a whole
  batch ship with the bank. Decisions made on the review page go to
  `review_decisions.jsonl`, which git ignores (26 Dec): in the tracked file, one
  approval on the server stopped the auto-deploy.

### 2026-10-22 — what the bank carries today (an audit for the demo)

Counted by loading the bank (`bank.load()`), not by reading this file.

| | Items | Reference answer | Key points (avg) | `follow_ups` | `hint_ladder` |
|---|---|---|---|---|---|
| Reviewed (scored use) | 12 — 11 `dsa_verbal`, 1 `dsa_verbal` + `dbms_verbal` | 12 | 2.6 | **0** | **1** |
| Drafted (unreviewed) | 292 — every track | 292 | 3.7 | **0** | 292 |

- ⬜ **No item has follow-ups.** M06 reads `follow_ups: [{depth, template}]`
  as the probe ladder's own rungs. With none, every rung on a bank question is
  M06's generic one, and M06 allows each interviewer 0–2 generic rungs — so 33
  of its 39 interviewers ask at most one follow-up on a bank question. Author
  2–3 per item, the 12 reviewed first, and have the drafting prompt write them
  for new drafts.
- ⬜ **Only DSA has reviewed items.** M06 sends θ observations, and M13 scores,
  only for reviewed items. On every other track nothing is scored and the next
  question does not depend on how the last answer went. About ten reviewed per
  track through the FR-5.6 queue makes that track scored and adaptive.
- ⬜ **Hints on reviewed items: 1 of 12.** On the other eleven, the student's
  Hint has nothing to give.
- Difficulty is still the authors' band (cold start, `BAND_TABLE_VERSION`
  1.0.0); nothing is calibrated from responses yet.

### 2026-10-22/23 — M06's asks: a pitch per topic, and a focus that holds (`bb4b3fe`)

From M06's realism overhaul (`Mock_Interview_Engine/plan_in_depth/M06_OVERHAUL.md`).

- ✅ **`difficulty_offset` and `difficulty_shift`** on `SelectionRequest`:
  where to pitch the next item, in logits from the provisional θ, per concept
  (M06's per-topic level in this interview) plus a shift for every concept
  (the mode's). They move the TARGET (`target_theta`), never the estimate,
  and are bounded at ±2. M06's long-standing ask, now taken.
- ✅ **`only_concepts`**: a focus the student chose is a hard filter on any
  concept an item measures (Rabin-Karp is hashing), applied in eligibility
  and in the last-resort playlist, and never relaxed — when none is left the
  round ends (§6.8 step 5). Found live: "Focus: Hashing" was asked about
  hashing once, then whatever ranked highest, because `coverage_debt`'s ×1.8
  lost to the recency and repeat penalties on a second hashing item.
- Tests: 6 in `test_selection.py` — 127 in all, `ruff check` clean.

---

## 0. Ideas and scouting

Things worth building that did not come from the spec — usually from reading
somebody else's implementation. **New ideas go at the top of this section.**

The rule we keep arriving at: borrow a **technique**, not a **component**. The
platform's contracts — character offsets, per-fact provenance, permanent
evidence — are more demanding than general-purpose tools assume, so integration
usually costs more than reimplementing the one idea we actually wanted.

### ⬜ Reciprocal Rank Fusion for question selection

From [rohitg00/agentmemory](https://github.com/rohitg00/agentmemory), via M04 —
see [M04_Skill_Graph_Memory_TODO.md](M04_Skill_Graph_Memory_TODO.md) for the
full verdict on the tool itself.

Question selection has several ranking signals and no principled way to combine
them: IRT information at the candidate's theta, resume-claim relevance, recency
of exposure, company-format match from M15. RRF fuses ranked lists without
needing them on a common scale — score each candidate `1 / (k + rank)` summed
across the lists it appears in, k=60.

That last property is the useful one. Normalising an IRT information value
against a cosine similarity against a "days since last asked" is a fudge; RRF
sidesteps it by using only the ordering.

About fifteen lines. No dependency.

---

## 1. Where the module stands

| | |
|---|---|
| Status | **Built.** FR coverage was audited on 2026-08-28 (the header's counts) and re-checked on 2026-10-04 and 2026-10-17. The per-requirement table was never written into this file, and the §13 acceptance gates have not been walked one by one |
| Backend tests passing | **166** |
| Release gates (`-m gate`) | **12** |
| Frontend | **none of its own** — M05 is a service; M06 and M13 are its callers, and the review queue's screen is the shell's (`/questions/review`) |

*Counted 2026-12-02 by running the suite, not by reading this file.*

> **Re-checked 2026-10-17:** FR-5.6 (the human review queue, a P0) is built
> (2026-10-14). FR-5.28 (exposure-bypass reporting) still has no route.


### Requirement by requirement (audited 2026-12-02)

| FR | State | Evidence |
|---|---|---|
| 5.1 packages | ✅ | `contracts.Question`; `test_every_seed_item_is_scorable`, `test_the_package_matches_what_m13_parses` |
| 5.2 modalities | ✅ | `Modality`; the `modality_allowed` filter in `selection.eligible` |
| 5.3 tags | ✅ | concepts, archetypes, provenance on `Question`; `test_goal_bank`, `test_drafts` |
| 5.4 grounded generation | ✅ | `jobs/draft_items.py`; `test_repo_grounding_needs_m03_to_vouch_for_authorship` |
| 5.5 verification gates | ✅ | `review.automatic_checks`, `jobs/audit_bank.py`; `test_review`, `test_drafts` |
| 5.6 review queue | ✅ | `review.py` (2026-10-14); `test_review`, `test_review_by_use` |
| 5.7 online Elo | ✅ | `models_irt`; `test_an_item_everyone_passes_gets_easier` and neighbours |
| 5.8 IRT calibration at n ≥ 30 | 🟡 | 2PL/GRM/3PL models built and tested; nothing fits them from responses, because responses are not kept |
| 5.9 Fisher-information CAT | ✅ | `selection.rank`; `test_selection_ranks_on_information_with_a_cold_bank` |
| 5.10 content balancing | ✅ | `coverage_gain`; `test_balancing_and_latency.py` (2026-12-02) |
| 5.11 freshness | ✅ | `recent_item_ids` filter + disclosure; `test_a_relaxed_repeat_is_disclosed`, `test_selection_never_repeats_within_a_session` |
| 5.12 exposure control, cap 0.25 | ✅ | `exposure.py` gate in `selection.select`, `jobs/exposure.py` (2026-12-02); `test_exposure.py`. **Run the job nightly** — no scheduler yet |
| 5.13 one stretch item | ✅ | `should_stretch`; `test_the_stretch_item_lands_in_its_window_and_only_once` |
| 5.14 near-duplicates | ✅ | `audit_bank` near_duplicate, `alike`; `test_goal_bank`, `test_variety` |
| 5.15 stopping rule | ✅ | `should_stop`; `test_a_round_stops_when_it_has_stopped_learning` |
| 5.16 p95 < 300 ms | ✅ | `test_selection_p95_is_under_300_ms_on_the_real_bank` (gate, 2026-12-02) |
| 5.17 nightly re-calibration + drift | 🟡 | ontology-snapshot drift is reported; item re-calibration has no data to run on (see 5.8) |
| 5.18 item quality stats | 🟡 | `flagged_broken`, `mean_time_s` exist; discrimination, misfire rate, realism votes and abandonment are not computed |
| 5.19 never a flagged item | ✅ | `eligible`; `test_flagging_excludes_the_item_and_is_honest_about_what_it_cannot_do` |
| 5.20 provisional θ in session only | ✅ | `session.py`; `test_the_provisional_estimate_is_not_readable_over_http` |
| 5.21 select from `ProvisionalOutcome` | ✅ | `test_a_verdict_moves_what_the_next_selection_is_given` |
| 5.22 grounded items stay with their subject | ✅ | `visible_to`; the AC-5.11 gates |
| 5.23 forced items, disclosed | ✅ | `test_a_forced_retest_outranks_freshness` |
| 5.24 retract via M04 on a flag | ✅ | `m04_client.py` → M04 `POST /v1/questions/{id}/retract`; queued and retried when M04 is down; `tests/test_m04_retraction.py` |
| 5.25 coverage debt outranks SE | ✅ | `test_a_round_does_not_stop_measured_with_required_coverage_open` |
| 5.26 ≤ 1 primary + 2 secondary | ✅ | `test_an_item_cannot_declare_more_than_three_concepts` |
| 5.27 standalone on a snapshot | ✅ | `test_the_module_runs_without_m04` |
| 5.28 `exposure_bypass_rate` + alerts | ✅ | `exposure.report`, `GET /v1/exposure` (staff), `jobs/exposure.py` prints it (2026-12-02); `test_exposure.py` |

---

## 2. Next

1. ✅ ~~FR-5.28, exposure-bypass reporting~~ — built 2026-12-02 with FR-5.12's gate (above).
2. ✅ ~~Tests for the requirements coded without one~~ — 2026-12-02: FR-5.10 and FR-5.16
   tested; the table above names every requirement's evidence.
2a. **Schedule `jobs/exposure.py` nightly.** Until it runs, every `k` is 1.0 and the gate
   limits nothing — `GET /v1/exposure` says so in its alerts.
2b. **Persist administrations and outcomes** (THINGS_TO_ADD I1) — unblocks FR-5.8, 5.17
   and 5.18. The exposure log is the first persisted administration record.
2c. ✅ ~~FR-5.24~~ — built 2026-12-15. **Schedule `jobs/retry_retractions.py`.**
3. **Review the drafted items in the queue** — the team's work, not code's;
   each approval moves one item into scored use. About ten per track first:
   today only DSA has any (2026-10-22).
4. **Write `follow_ups` and `hint_ladder`s** — no item has follow-ups, and 1 of
   the 12 reviewed has hints (2026-10-22). The drafting prompt should write
   follow-ups too.
5. §8.2's bank console: the review queue is its first screen; exposure and
   calibration views are still to build.

---

## 3. Deferred — inter-module

Not gaps in M05. Each needs a module that is not built or not wired yet, and
each is listed so it is not mistaken for an oversight.

_To fill in._
