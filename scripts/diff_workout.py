#!/usr/bin/env python3
"""Verify planner.py's Garmin workout-service payload schema against a live
round-trip — the check planner.py's module docstring flags as "not yet
verified against a live upload".

The payload fit *sends* is built offline by planner.build_plan and saved in
each plan file's "payload" field. This script fetches what Garmin *stored*
for that workout and reports every field fit sent whose name or value did not
survive the round-trip — exactly the target-value field names
(targetValueOne / targetValueTwo) and step numbering the docstring is unsure
about. A clean run (no differences) is the evidence needed to stamp the
docstring with a verified date.

The diff is deliberately one-directional: it walks the *payload* (what we
meant) and looks each leaf up in the fetched workout, ignoring the many extra
fields Garmin adds on its own (ids, timestamps, author, defaults). A field we
sent that comes back missing means Garmin renamed or dropped it; a field that
comes back with a different value means Garmin reinterpreted it. Both are
schema drift to fix in planner.py.

Usage:
    # Live: log in, fetch the workout the plan was pushed as, diff it.
    scripts/diff_workout.py ~/.fit/plans/2026-07-03T09:15:02.json

    # A training-plan session instead of a `fit plan` file. Sessions store
    # `params`, not a payload, so the payload is rebuilt with
    # planner.build_plan first — the diff is otherwise identical.
    scripts/diff_workout.py --session 2026-09-20 [--sport cycle]

    # Offline: diff against a previously-saved get_workout() dump instead of
    # logging in (e.g. JSON you already pulled from the Garmin web app).
    scripts/diff_workout.py <plan.json> --fetched fetched-workout.json

Lists (e.g. workoutSteps) are aligned by index — Garmin may renumber
stepOrder or nest differently, so treat list-length or ordering differences
as a prompt to eyeball the raw dicts, not a hard failure.
"""

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path


def _diff(
    sent: object, stored: object, path: str = ""
) -> Iterator[tuple[str, object, object]]:
    """Yield (path, sent_value, stored_value_or_sentinel) for every leaf in
    `sent` that is missing from or unequal in `stored`. One-directional:
    extra keys present only in `stored` are ignored."""
    if isinstance(sent, dict):
        if not isinstance(stored, dict):
            yield (path or "<root>", sent, stored)
            return
        for key, sent_value in sent.items():
            here = f"{path}.{key}" if path else key
            if key not in stored:
                yield (here, sent_value, _MISSING)
            else:
                yield from _diff(sent_value, stored[key], here)
    elif isinstance(sent, list):
        if not isinstance(stored, list):
            yield (path, sent, stored)
            return
        if len(sent) != len(stored):
            yield (f"{path}[len]", len(sent), len(stored))
        for i, sent_item in enumerate(sent):
            here = f"{path}[{i}]"
            if i < len(stored):
                yield from _diff(sent_item, stored[i], here)
            else:
                yield (here, sent_item, _MISSING)
    else:
        if not _values_match(sent, stored):
            yield (path, sent, stored)


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


_MISSING = _Missing()


def _values_match(sent: object, stored: object) -> bool:
    """Equality that tolerates Garmin echoing our numbers back as int<->float
    or as a stringified number, which is not real schema drift."""
    if sent == stored:
        return True
    if isinstance(sent, (int, float)) and isinstance(stored, (int, float)):
        return abs(sent - stored) < 1e-6
    if isinstance(sent, (int, float)) and isinstance(stored, str):
        try:
            return abs(float(stored) - sent) < 1e-6
        except ValueError:
            return False
    return False


def _load_plan(plan_path: Path) -> dict:
    plan = json.loads(plan_path.read_text())
    if "payload" not in plan:
        sys.exit(f"error: {plan_path} has no 'payload' field — not a saved plan?")
    return plan


def _load_session(session_date: str, sport: str | None) -> dict:
    """The training plan's session on `session_date`, in the same shape a
    `fit plan` file has — "payload", "workout_name", "garmin_workout_id" — so
    everything downstream of here treats the two sources identically.

    plan.json stores no schedule — only {spec, created, volume, pushed} — so
    the session is re-derived here the way every `fit train` command derives
    it, then overlaid with the ledger. That overlay matters: for a session
    already pushed it restores the `params` that were *actually sent*, so the
    payload rebuilt below is the one Garmin was given rather than one built
    from today's loads.
    """
    from datetime import date as date_cls

    from fit import planner, storage, training

    stored = storage.read_training_plan()
    if stored is None:
        sys.exit("error: no active training plan — import one with `fit train import`.")
    activities, _ = storage.read_activities_with_warnings()
    derived = training.expand_plan(
        stored["spec"],
        activities,
        date_cls.today(),
        volume=stored.get("volume"),
    )
    sessions = training.apply_pushed(derived["sessions"], stored["pushed"])
    matches = [
        s
        for s in sessions
        if s.get("date") == session_date and (sport is None or s.get("sport") == sport)
    ]
    if not matches:
        sys.exit(
            f"error: no session dated {session_date}"
            + (f" for sport {sport}" if sport else "")
            + " — check `fit train show`."
        )
    if len(matches) > 1:
        sports = ", ".join(sorted({s.get("sport", "?") for s in matches}))
        sys.exit(
            f"error: {len(matches)} sessions dated {session_date} ({sports}) — "
            "narrow it with --sport."
        )
    session = matches[0]
    args = training.session_to_build_args(session)
    # Dated as `train sync` sends it. Sessions pushed before 2026-10-13 went
    # out undated, so diffing one of those shows a workoutName-only difference.
    built = planner.build_plan(*args, session["date"], session["date"])
    return {
        "payload": built["payload"],
        "workout_name": session.get("workout_name", built["workout_name"]),
        "garmin_workout_id": session.get("garmin_workout_id"),
    }


def _fetch_stored(plan: dict, fetched_path: Path | None) -> dict:
    if fetched_path is not None:
        return json.loads(fetched_path.read_text())
    workout_id = plan.get("garmin_workout_id")
    if workout_id is None:
        sys.exit(
            "error: no 'garmin_workout_id' — this was never pushed, so there "
            "is nothing to fetch. Push it first (fit plan / fit train sync) or "
            "pass --fetched with a saved workout dump."
        )
    # Imported lazily so the offline --fetched path needs no garminconnect.
    from fit import garmin

    client = garmin.login()
    return garmin.get_workout(client, workout_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "plan",
        type=Path,
        nargs="?",
        help="path to a ~/.fit/plans/<id>.json file",
    )
    parser.add_argument(
        "--session",
        default=None,
        metavar="YYYY-MM-DD",
        help="diff a training-plan session on this date instead of a plan file",
    )
    parser.add_argument(
        "--sport",
        default=None,
        help="with --session, pick between two sessions sharing that date",
    )
    parser.add_argument(
        "--fetched",
        type=Path,
        default=None,
        help="diff against this saved get_workout() JSON instead of logging in",
    )
    parser.add_argument(
        "--dump",
        type=Path,
        default=None,
        help="also write the fetched workout dict here (for later offline re-diffs)",
    )
    args = parser.parse_args()

    if (args.plan is None) == (args.session is None):
        parser.error("give either a plan file path or --session YYYY-MM-DD, not both")
    if args.plan is not None:
        plan = _load_plan(args.plan)
        source = str(args.plan)
    else:
        plan = _load_session(args.session, args.sport)
        source = f"training plan session {args.session}"
    stored = _fetch_stored(plan, args.fetched)

    if args.dump is not None:
        args.dump.write_text(json.dumps(stored, indent=2))
        print(f"wrote fetched workout to {args.dump}")

    differences = list(_diff(plan["payload"], stored))
    print(f"\nplan:    {source}")
    print(f"workout: {plan.get('workout_name', '(unnamed)')}\n")

    if not differences:
        print("✓ every field fit sent survived the round-trip unchanged.")
        print("  Safe to stamp planner.py's docstring with today's date.")
        return 0

    print(f"✗ {len(differences)} field(s) fit sent did not round-trip cleanly:\n")
    for field_path, sent_value, stored_value in differences:
        if stored_value is _MISSING:
            print(f"  {field_path}: sent {sent_value!r}, MISSING from stored workout")
        else:
            print(f"  {field_path}: sent {sent_value!r}, stored {stored_value!r}")
    print(
        "\nFields missing from the stored workout are likely renamed by Garmin "
        "(e.g. targetValueOne/Two) — reconcile against get_workout output and "
        "fix planner.py, then re-run."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
