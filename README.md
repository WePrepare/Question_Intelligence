# M05 · Question Intelligence

What to ask next: the question bank, the item models, and the selection that lets a 40-minute interview learn more than a 90-minute fixed test.

| | |
|---|---|
| Port | API 8105 ([PORTS.txt](PORTS.txt)) |
| Spec | [plan_in_depth/M05_Question_Intelligence.md](plan_in_depth/M05_Question_Intelligence.md) (Revision 2) |
| Review | [plan_in_depth/M05_REVIEW.md](plan_in_depth/M05_REVIEW.md) |

No API key is needed and no model is called anywhere in this milestone. Selection, the item models, the cold start and the simulation are all arithmetic. Generation is the only part that will need a key, and it lands in M6.

## Run

```bat
start_questions.bat
cd Backend && python -m pytest
```

To run the full simulation: `python -m backend_M05_Question_Intelligence.jobs.simulate`.

## Built (milestones M0 to M4)

| Milestone | What landed |
|---|---|
| M0 Contracts | `ai_core.concepts` consumed, `grounded_for_candidate`, `theta_provisional`, `predicted_score`, `module.json`, `/health` and `/v1/deps` |
| M1 Bank and fallback | YAML loader that validates at load, 12 seed items, and the 8-item fallback playlist |
| M2 Simulation | 500 synthetic students and the mis-specification grid, built before the estimators |
| M3 Item models | 2PL, GRM and 3PL behind one interface, band-to-logit table, Elo location with a threshold spacing prior, EAP |
| M4 Selection v1 | Hard filters (candidate scoping, freshness bypass), warm-up, stretch, WPM coverage, stopping precedence |
| Seam | The session's provisional theta: seed, observe, close, reconcile |

75 tests and 11 release gates pass, ruff is clean, and no test opens a socket or calls a model.

## Not built

Generation and the G1 to G5 gates, the review queue, nightly MML recalibration, Sympson-Hetter exposure control and the bank-health console (milestones M6 to M8). They are absent, not stubbed, so no caller can write against a placeholder.

Nothing in the bank is calibrated. Every parameter set comes from the band table and spacing prior, and `params_source` says `prior` on every selection.

## Design decisions worth knowing

- **The cold start must produce a usable parameter set.** Elo gives only a location, but GRM needs a threshold vector. Without the spacing prior, information is unevaluable for most of the bank and ranking silently falls back to penalties (AC-5.14). See `models_irt.py`.
- **A grounded item never leaves the student it came from.** A question built from someone's repo carries their service names. `grounded_for_candidate` is a hard filter and a contract validator (AC-5.11). See `selection.py`.
- **The provisional theta cannot be persisted by accident.** `SessionState.__getstate__` raises and there is no `GET` for it. See `session.py`.
- **`MisSpecification` makes AC-5.4 meaningful.** Driving both arms with the model the CAT assumes would make the CAT win by construction. See `simulation.py`.

## Conventions

- Everything fails at load, not at selection. Concept ids are checked against the ontology.
- `round_types` is eligibility. `round_type` is administration.
- At most one primary and two secondary concepts per item, so one answer is not counted several times in M04.
- A repeat is always disclosed, never silent.

## Layout

```
Backend/backend_M05_Question_Intelligence/
  contracts.py     shapes five other modules read
  models_irt.py    2PL, GRM, 3PL, cold start, EAP
  simulation.py    500 students and the mis-specification grid
  selection.py     filters, ranking, fallback, stopping
  session.py       the provisional theta
  bank.py          the loader
  bank/*.yaml      items and the fallback playlist
  ontology.py      concepts, from M04 or the snapshot
  ontology/        120-concept snapshot (do not hand-edit)
  jobs/simulate.py the full AC-5.4 and AC-5.5 run
```

## Next

1. Author items. The bank has 12 and the playlist 8. Phase 1 targets 1,200, and `GET /v1/bank/health` currently reports all 120 concepts as thin.
2. Settle open decision 7 with E2: the `ProbeStrategist` verdict stays in M06.
3. Settle open decision 8: how information is compared across concepts.
4. Populate the band-to-logit table from a real calibration sitting (open decision 6).
