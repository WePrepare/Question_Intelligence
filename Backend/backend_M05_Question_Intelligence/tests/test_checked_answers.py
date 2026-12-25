"""A stored answer somebody has read stays the answer they read (26 Dec 2026).

55 of the 72 ML and deep-learning answers a model had drafted needed correcting,
and all 72 had been approved and were being used to mark students. Every item in a
checked track is read once and fingerprinted; an edit or a new item fails here
until it is read (`jobs/check_answers.py`).
"""

from __future__ import annotations

from backend_M05_Question_Intelligence.jobs import check_answers


def test_every_answer_in_a_checked_track_has_been_read_as_it_stands():
    record = check_answers.read()
    assert {"ml_verbal", "dl_verbal"} <= set(record["tracks"])
    waiting = check_answers.unread(check_answers.labelled(), record)
    assert waiting == {}, "read these, then: python -m ...jobs.check_answers stamp LABEL"


def test_an_edited_answer_or_key_point_has_to_be_read_again():
    by_label = check_answers.labelled()
    label = "logistic_regression__q1"
    question = by_label[label]
    record = {
        "tracks": ["ml_verbal"],
        "items": {label: {"print": check_answers.fingerprint(question), "read": "2026-12-26"}},
    }
    assert check_answers.unread({label: question}, record) == {}
    for edited in (
        question.model_copy(update={"reference_answer": "Imbalance lowers the ROC-AUC."}),
        question.model_copy(update={"key_points": question.key_points[:2]}),
        question.model_copy(update={"stem": "Why is the AUC low?"}),
    ):
        assert "changed" in check_answers.unread({label: edited}, record)[label]
    assert check_answers.unread({"brand_new": question}, record) == {"brand_new": "never read"}


def test_the_roc_answer_no_longer_blames_imbalance_for_a_low_auc():
    """The one a student was marked on: ROC-AUC does not depend on the class balance, so
    resampling was never the fix for 0.62."""
    question = check_answers.labelled()["logistic_regression__q1"]
    assert "ROC-AUC does not depend on the class balance" in question.reference_answer
    required = " ".join(k.statement for k in question.key_points if k.required)
    assert "ranks" in required and "resampling" not in required
