"""The nightly exposure pass (FR-5.12, spec §6.6): recompute every item's `k`.

Reads the last week of administrations from the exposure log, moves each
item's Sympson–Hetter parameter toward the 25% cap, and writes the parameters
the selector's gate reads on its next call. Then prints the week's report:
the bypass rate per concept (FR-5.28) and any alerts.

    python -m backend_M05_Question_Intelligence.jobs.exposure            # recompute and save
    python -m backend_M05_Question_Intelligence.jobs.exposure --dry-run  # show, change nothing

Run it once a night. Until it first runs, every `k` is 1.0 and the gate
limits nothing; the report says so. Below 20 interviews in the week it
computes no limits at all, because one interview makes every item it asked
look "in 100% of interviews".
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from .. import exposure


def run(*, dry_run: bool = False, now: datetime | None = None) -> exposure.Parameters:
    now = now or datetime.now(UTC)
    previous = exposure.load_parameters()
    window = exposure.events(since=now - timedelta(days=exposure.WINDOW_DAYS))
    params = exposure.recompute(previous, window, now=now)
    if not dry_run:
        exposure.save_parameters(params)
    return params


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="compute and print, save nothing")
    args = parser.parse_args()

    params = run(dry_run=args.dry_run)
    print(
        f"{params.sessions} interviews this week; {len(params.k)} item(s) held below k = 1"
        + (" (dry run: nothing saved)" if args.dry_run else f" -> {exposure.params_path()}")
    )
    for item, value in sorted(params.k.items(), key=lambda kv: kv[1])[:10]:
        print(f"  k = {value:.3f}  {item}")
    body = exposure.report(params=params)
    print(f"exposure_bypass_rate this week: {body['exposure_bypass_rate']:.1%}")
    for alert in body["alerts"]:
        print(f"  ! {alert}")


if __name__ == "__main__":
    main()
