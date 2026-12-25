"""A stored answer somebody has read stays the answer they read (26 Dec 2026).

182 of the 292 answers a model had drafted had to change once somebody read them, and
all 292 had been approved and were being used to mark students. Every item in a checked track, and
every item a model drafted, is read once and fingerprinted; an edit or a new item
fails here until it is read (`jobs/check_answers.py`).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from ipaddress import ip_network
from itertools import combinations

from backend_M05_Question_Intelligence.jobs import check_answers


def test_every_answer_that_has_to_be_read_has_been_read_as_it_stands():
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


def test_what_a_model_drafts_has_to_be_read_whatever_its_track():
    """A new batch from `jobs/draft_items.py` cannot reach a student unread, even in a
    track nobody has listed."""
    by_label = check_answers.labelled()
    ours = check_answers.drafted()
    assert len(ours & set(by_label)) >= 292
    label = "subnetting__q1"
    assert label in ours
    empty = {"tracks": [], "items": {}}
    question = by_label[label]
    assert check_answers.unread({label: question}, empty) == {label: "never read"}
    assert check_answers.unread({label: question}, empty, by_a_model=set()) == {}


def test_answers_that_can_be_worked_out_say_what_working_them_out_gives():
    """Four that were wrong and can be computed, so they are."""
    by_label = check_answers.labelled()

    def answer(label: str) -> str:
        return by_label[label].reference_answer

    # The smallest block for 300, 120 and 60 hosts, two addresses reserved in each.
    for hosts, block in ((300, "172.16.0.0/23"), (120, "172.16.2.0/25"), (60, "172.16.2.128/26")):
        network = ip_network(block)
        assert network.num_addresses - 2 >= hosts > network.num_addresses // 2 - 2
        assert block in answer("subnetting__q1")

    # The longest non-decreasing run needs the upper bound; the lower one gives 3.
    def longest(values: list[int], bound) -> int:
        tails: list[int] = []
        for value in values:
            tails[(at := bound(tails, value)) : at + 1] = [value]
        return len(tails)

    values = [3, 1, 2, 1, 2, 3]
    assert (longest(values, bisect_left), longest(values, bisect_right)) == (3, 4)
    label = "longest_increasing_subsequence__q1_debugging_lis_implementation"
    assert "upper_bound instead of lower_bound" in answer(label)

    # A → B, BC → D, D → A: which pairs give everything.
    rules = [({"A"}, "B"), ({"B", "C"}, "D"), ({"D"}, "A")]

    def closure(start: tuple[str, ...]) -> set[str]:
        have = set(start)
        while more := {gives for needs, gives in rules if needs <= have} - have:
            have |= more
        return have

    keys = ["".join(pair) for pair in combinations("ABCD", 2) if len(closure(pair)) == 4]
    assert keys == ["AC", "BC", "CD"]
    assert "exactly AC, BC and CD" in answer("functional_dependencies__q1")

    # Fermat's formula modulo 8 is not the inverse of 3.
    assert pow(3, 6, 8) == 1 and pow(3, -1, 8) == 3
    assert "The real inverse of 3 is 3" in answer("modular_arithmetic__fermat_application_debug")


def test_the_roc_answer_no_longer_blames_imbalance_for_a_low_auc():
    """The one a student was marked on: ROC-AUC does not depend on the class balance, so
    resampling was never the fix for 0.62."""
    question = check_answers.labelled()["logistic_regression__q1"]
    assert "ROC-AUC does not depend on the class balance" in question.reference_answer
    required = " ".join(k.statement for k in question.key_points if k.required)
    assert "ranks" in required and "resampling" not in required
