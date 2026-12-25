"""M05 → M04: retract what a flagged question taught (FR-5.24, EC-5.9).

A flag excludes the item at once. This is the other half: every observation
M04 holds from that question, for every student, is retracted and the affected
beliefs recomputed from what survives.

M04 is `required: false` for M05, and a flag must not fail because the memory
service is restarting. So a send that cannot complete is not dropped and not
pretended: it is written to a pending file, the response says `retraction_sent:
false` with `retraction_pending: true`, and `jobs/retry_retractions.py` sends
it later. The receiving route is idempotent, so a retry after a half-finished
send is safe.

Stdlib only (`urllib`), as `jobs/draft_items.py` is: no new runtime dependency.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from ai_core.service import headers as service_headers

from .dependencies import deps

log = logging.getLogger(__name__)

TIMEOUT_S = 3.0
DEFAULT_PENDING = Path(__file__).resolve().parents[1] / "data" / "pending_retractions.jsonl"


#: One writer at a time: a retry rewrites the file a flag may be adding to.
_queue_lock = threading.Lock()


def pending_path() -> Path:
    return Path(os.environ.get("M05_PENDING_RETRACTIONS") or DEFAULT_PENDING)


def m04_base_url() -> str:
    override = os.environ.get("M04_URL")
    if override:
        return override.rstrip("/")
    dep = deps().get("M04")
    return (dep.base_url if dep else "http://127.0.0.1:8104").rstrip("/")


@dataclass(frozen=True)
class RetractionResult:
    sent: bool
    pending: bool
    retracted: int | None = None
    detail: str = ""


def _post(url: str, body: dict) -> dict:
    """The one network call, separate so tests replace it."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **service_headers()},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
        return json.loads(response.read().decode("utf-8"))


def _enqueue(question_id: uuid.UUID, reason: str) -> None:
    path = pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"question_id": str(question_id), "reason": reason})
    with _queue_lock, path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def retract(question_id: uuid.UUID, reason: str = "question_flagged") -> RetractionResult:
    """Ask M04 to retract; on any failure, queue it and say so."""
    url = f"{m04_base_url()}/v1/questions/{question_id}/retract"
    try:
        out = _post(url, {"reason": reason})
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        log.warning("M04 retraction for %s not sent (%s); queued", question_id, exc)
        _enqueue(question_id, reason)
        return RetractionResult(sent=False, pending=True, detail=str(exc))
    # M04 is answering, so send what it missed. Nothing schedules the retry job
    # on the server, and a queue nobody empties is a promise nobody keeps.
    if pending_path().exists():
        retry_soon()
    return RetractionResult(sent=True, pending=False, retracted=int(out.get("retracted", 0)))


def pending() -> list[dict]:
    path = pending_path()
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # blank, or torn by a crash
        if isinstance(row, dict) and row.get("question_id"):
            rows.append(row)
    return rows


def retry_pending() -> tuple[int, int]:
    """Send what is queued. Returns (sent, still_pending); keeps only failures.

    What was sent is taken out of the file as it stands afterwards, so a flag
    raised while this is sending is never overwritten."""
    with _queue_lock:
        rows = pending()
    done: list[dict] = []
    for row in rows:
        url = f"{m04_base_url()}/v1/questions/{row['question_id']}/retract"
        try:
            _post(url, {"reason": row.get("reason", "question_flagged")})
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            continue
        done.append(row)
    with _queue_lock:
        path = pending_path()
        kept = [r for r in pending() if r not in done]
        if kept:
            path.write_text("".join(json.dumps(r) + "\n" for r in kept), encoding="utf-8")
        elif path.exists():
            path.unlink()
    return len(done), len(kept)


def retry_soon() -> threading.Thread:
    """`retry_pending` without making anybody wait for it."""

    def run() -> None:
        try:
            sent, left = retry_pending()
            log.info("M05: sent %d queued retractions to M04, %d still waiting", sent, left)
        except Exception as exc:  # noqa: BLE001 - a background courtesy, never a crash
            log.warning("M05: queued retractions not sent: %s", exc)

    thread = threading.Thread(target=run, name="m05-retractions", daemon=True)
    thread.start()
    return thread
