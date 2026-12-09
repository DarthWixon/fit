"""Tests for cli.py. Only what the engine tests cannot see: how commands
compose, where getting it wrong writes to a live Garmin account."""

import sys
from datetime import date

import pytest
from typer.testing import CliRunner

from fit import cli, garmin, storage, training

pytest.importorskip("yaml", reason="parse_plan_spec needs the optional [train] extra")

TODAY = date(2026, 8, 24)
SPEC = "start_date: 2026-08-24\nend_date: 2026-11-15\n"


class _FixedDate(date):
    @classmethod
    def today(cls):
        return TODAY


def test_refresh_re_pushes_what_it_unschedules(tmp_path, monkeypatch):
    """`refresh` runs `clear` then `sync` as plain function calls, where an
    omitted option is typer's OptionInfo default — truthy. Leaving out
    dry_run made it unschedule every future session, push none back and exit
    0: the emptied calendar `refresh` exists to avoid."""
    monkeypatch.setenv("FIT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "date_cls", _FixedDate)
    # Every Garmin call is stubbed; this blocks a real one if a stub is missed.
    monkeypatch.setitem(sys.modules, "garminconnect", None)

    spec = training.parse_plan_spec(SPEC)
    plan = training.expand_plan(spec, [], TODAY)
    due = plan["sessions"][:2]
    ledger = [training.ledger_entry(s, 100 + i, 200 + i) for i, s in enumerate(due)]
    storage.ensure_data_dir()
    storage.write_training_plan(
        {
            "spec": spec,
            "created": TODAY.isoformat(),
            "volume": plan["volume"],
            "pushed": ledger,
        }
    )

    unscheduled, deleted, pushed = [], [], []
    monkeypatch.setattr(garmin, "login", lambda: object())
    monkeypatch.setattr(garmin, "api_errors", lambda: (OSError,))
    monkeypatch.setattr(
        garmin, "unschedule_workout", lambda client, sid: unscheduled.append(sid)
    )
    monkeypatch.setattr(
        garmin, "delete_workout", lambda client, wid: deleted.append(wid)
    )

    def push(client, payload):
        pushed.append(payload)
        return {"workoutId": 1000 + len(pushed)}

    monkeypatch.setattr(garmin, "push_workout", push)
    monkeypatch.setattr(
        garmin,
        "schedule_workout",
        lambda client, workout_id, day: {"workoutScheduleId": workout_id + 1},
    )

    result = CliRunner().invoke(cli.app, ["train", "refresh", "--yes"])
    assert result.exit_code == 0, result.output

    assert unscheduled == [200, 201]
    # The cleared workouts leave the library too, not just the calendar.
    assert deleted == [100, 101]
    stored = storage.read_training_plan()
    assert stored is not None
    after = {training.ledger_key(e): e for e in stored["pushed"]}
    for entry in ledger:
        back = after.get((entry["date"], entry["sport"]))
        assert back is not None and back["workout_id"] > 1000


def test_garmin_sync_deletes_only_finished_workouts(tmp_path, monkeypatch):
    """Deleting from the library takes a workout off the watch, so deleting one
    too early takes it away before it is done. Finished means run, or in a week
    that has ended — not merely past its date, since Monday's lift may still
    be done on Wednesday. And each is deleted once, not on every sync."""
    today = date(2026, 9, 2)  # a Wednesday, in the plan's second week

    class _Today(date):
        @classmethod
        def today(cls):
            return today

    monkeypatch.setenv("FIT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "date_cls", _Today)
    monkeypatch.setitem(sys.modules, "garminconnect", None)

    spec = training.parse_plan_spec(SPEC)
    sessions = training.expand_plan(spec, [], today)["sessions"]
    last_week = sessions[0]  # Mon 24/08, never lifted
    this_week = next(s for s in sessions if s["date"] == "2026-08-31")
    storage.ensure_data_dir()
    storage.write_training_plan(
        {
            "spec": spec,
            "created": "2026-08-24",
            "volume": {"start_scale": 1.0, "why": "test"},
            "pushed": [
                training.ledger_entry(last_week, 100, 200),
                training.ledger_entry(this_week, 101, 201),
            ],
        }
    )
    plan = {"sport": "run", "workout_type": "easy", "params": {}, "payload": {}}
    for created, workout_id, scheduled in [
        ("2026-08-20T10:00:00", 501, "2026-08-28"),  # last week: finished
        ("2026-08-20T10:00:01", 502, None),  # unscheduled, but run below
        ("2026-08-20T10:00:02", 503, None),  # unscheduled, never run: kept
        ("2026-08-20T10:00:03", 504, "2026-09-01"),  # this week, not run: kept
    ]:
        storage.write_plan(
            {
                **plan,
                "id": created,
                "workout_name": f"w{workout_id}",
                "garmin_workout_id": workout_id,
                "scheduled_date": scheduled,
            }
        )

    deleted = []
    monkeypatch.setattr(garmin, "login", lambda: object())
    monkeypatch.setattr(
        garmin,
        "list_recent_activities",
        lambda client, start, end: [{"activityId": 1, "workoutId": 502}],
    )
    monkeypatch.setattr(garmin, "download_activity_fit", lambda client, aid: b"")
    monkeypatch.setattr(
        cli.importers,
        "import_fit",
        lambda path, max_hr: {
            "id": "2026-09-01T07:00:00",
            "type": "run",
            "date": "2026-09-01",
            "distance_km": 5.0,
            "duration_seconds": 1800,
            "source": "garmin",
        },
    )
    monkeypatch.setattr(
        garmin, "delete_workout", lambda client, wid: deleted.append(wid)
    )
    monkeypatch.setattr(garmin, "api_errors", lambda: (OSError,))

    result = CliRunner().invoke(cli.app, ["garmin-sync"])
    assert result.exit_code == 0, result.output
    assert sorted(deleted) == [100, 501, 502]

    deleted.clear()
    result = CliRunner().invoke(cli.app, ["garmin-sync"])
    assert result.exit_code == 0, result.output
    assert deleted == []
