"""Send retractions M04 could not take when the flag was raised (FR-5.24).

    python -m backend_M05_Question_Intelligence.jobs.retry_retractions

Safe to re-run and to schedule: M04's route is idempotent, and only the
requests that fail again stay queued.
"""

from __future__ import annotations

from .. import m04_client


def main() -> int:
    sent, left = m04_client.retry_pending()
    print(f"sent {sent}, still pending {left}")
    return 0 if left == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
