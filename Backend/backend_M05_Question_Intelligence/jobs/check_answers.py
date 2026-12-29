"""Which stored answers somebody has checked for facts, and when (26 Dec 2026).

A stored answer is what a student is marked against and what their notes show
as "one strong answer". Approving an item in the review queue says it may be
asked; it never said the answer was right. 292 answers drafted by a model went
out that way, and 182 had to change once somebody read them. Many were only loose,
but others were wrong: "scaling helps boosted trees because of the leaf weights", a
subnet twice the size it needs, a red-black deletion with at most two rotations.

`bank/checked.json` keeps a fingerprint of each answer as it was when it was
read. `tests/test_checked_answers.py` fails when an item that has to be read is
new or has changed since, so an edit is read again before it reaches a student.
Two kinds have to be: every item in a checked track, whoever wrote it, and every
item a model drafted (`drafted_by`), whatever its track.

    python -m backend_M05_Question_Intelligence.jobs.check_answers  # what still needs reading
    python -m backend_M05_Question_Intelligence.jobs.check_answers show LABEL
    python -m backend_M05_Question_Intelligence.jobs.check_answers stamp LABEL [LABEL ...]

Stamp an item only after reading its answer, key points and hints in full.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date

import yaml

from .. import bank as bank_module
from ..contracts import Question

#: JSON, because every `*.yaml` in the bank is read as questions. `tracks` are the
#: ones where every item must be here. Never edit a fingerprint by hand.
CHECKED = bank_module.BANK_DIR / "checked.json"


def fingerprint(question: Question) -> str:
    """Of everything about the item that states a fact."""
    said = {
        "stem": question.stem,
        "answer": question.reference_answer,
        "key_points": [[k.statement, k.required] for k in question.key_points],
        "hints": question.hint_ladder,
        "follow_ups": [f.template for f in question.follow_ups],
        "misconceptions": question.misconceptions,
    }
    text = " ".join(json.dumps(said, ensure_ascii=False, sort_keys=True).split())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read() -> dict:
    return json.loads(CHECKED.read_text(encoding="utf-8"))


def write(record: dict) -> None:
    record["items"] = dict(sorted(record["items"].items()))
    CHECKED.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")


def in_files() -> dict[str, dict]:
    """Every item by the name it has in its file, as it is written there."""
    out: dict[str, dict] = {}
    for path in sorted(bank_module.BANK_DIR.glob("*.yaml")):
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=bank_module.YAML_LOADER)  # noqa: S506
        out |= (raw or {}).get("items") or {}
    return out


def labelled() -> dict[str, Question]:
    """Every item by the name it has in its file, as students are asked it."""
    bank = bank_module.load()
    by_id = {q.id: q for q in (*bank.questions, *bank.playlist)}
    return {
        label: question
        for label in in_files()
        if (question := by_id.get(bank_module.item_id(label))) is not None
    }


def drafted() -> set[str]:
    """The items a model wrote: `jobs/draft_items.py` says which one on each."""
    return {label for label, item in in_files().items() if item.get("drafted_by")}


def unread(
    by_label: dict[str, Question], record: dict, by_a_model: set[str] | None = None
) -> dict[str, str]:
    """Items that have to be read and were not, as they stand: label → why."""
    tracks, items = set(record["tracks"]), record["items"]
    by_a_model = drafted() if by_a_model is None else by_a_model
    out = {}
    for label, question in by_label.items():
        if question.rubric_round_type not in tracks and label not in by_a_model:
            continue
        seen = items.get(label)
        if seen is None:
            out[label] = "never read"
        elif seen["print"] != fingerprint(question):
            out[label] = f"changed since it was read on {seen['read']}"
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("do", nargs="?", default="list", choices=["list", "show", "stamp"])
    parser.add_argument("labels", nargs="*")
    args = parser.parse_args(argv)
    by_label, record = labelled(), read()
    unknown = [label for label in args.labels if label not in by_label]
    if unknown:
        parser.error(f"no such item: {', '.join(unknown)}")
    if args.do == "list":
        waiting = unread(by_label, record)
        for label, why in waiting.items():
            print(f"{label}: {why}")
        print(f"{len(waiting)} to read; {len(record['items'])} read.")
        return 1 if waiting else 0
    for label in args.labels:
        question = by_label[label]
        if args.do == "show":
            print(f"{label}\nQ: {question.stem}\nA: {question.reference_answer}")
            print("\n".join(f" - {k.statement}" for k in question.key_points))
        else:
            record["items"][label] = {
                "print": fingerprint(question),
                "read": date.today().isoformat(),
            }
    if args.do == "stamp":
        write(record)
        print(f"{len(args.labels)} stamped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
