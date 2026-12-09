"""Typer app. One function per subcommand: storage -> compute -> display."""

import tempfile
from datetime import date as date_cls
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from fit import (
    compute,
    display,
    garmin,
    importers,
    planner,
    storage,
    training,
)

if TYPE_CHECKING:
    # For annotations only: garminconnect is an optional extra.
    from garminconnect import Garmin

app = typer.Typer()


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context) -> None:
    """Bare `fit` shows the cheat sheet rather than typer's "Missing command"."""
    if ctx.invoked_subcommand is None:
        display.render_usage()


def _load_activities() -> list[dict]:
    """ensure_data_dir -> read -> surface corrupt-file warnings."""
    storage.ensure_data_dir()
    activities, warnings = storage.read_activities_with_warnings()
    display.render_warnings(warnings)
    return activities


def _load_plans() -> list[dict]:
    """`fit plan`'s saved workouts, surfacing corrupt-file warnings."""
    plans, warnings = storage.read_plans_with_warnings()
    display.render_warnings(warnings)
    return plans


def _read_config() -> dict:
    """read -> parse -> surface values that did not parse."""
    config, warnings = compute.parse_config(
        storage.read_config_text(), storage.DEFAULTS
    )
    display.render_warnings(warnings)
    return config


def _recompute_and_write_pbs(activities: list[dict]) -> dict:
    pbs = compute.all_personal_bests(activities)
    pbs["computed_from"] = len(activities)
    storage.write_pbs(pbs)
    return pbs


def _get_fresh_pbs(activities: list[dict]) -> dict:
    pbs = storage.read_pbs()
    if not compute.pbs_cache_is_valid(pbs, len(activities)):
        return _recompute_and_write_pbs(activities)
    return pbs


def _windowed_pbs(activities: list[dict], start: str, end: str) -> dict:
    windowed = compute.filter_by_date(activities, start, end)
    return compute.all_personal_bests(windowed)


def _pbs_for_window(activities: list[dict], months: int, today: date_cls) -> dict:
    """Cached all-time when months is 0, windowed fresh-compute otherwise."""
    if not months:
        return _get_fresh_pbs(activities)
    start = compute.months_ago(today, months)
    return _windowed_pbs(activities, start, today.isoformat())


def _dashboard_window(
    all_activities: list[dict],
    timerange: str | None,
    config_months: int,
    today: date_cls,
) -> dict:
    """--timerange beats pbs_window_months beats all-time ->
    {activities, pbs, window_months, window_label}."""
    if timerange is not None:
        start, end = compute.parse_timerange(timerange, today)
        activities = compute.filter_by_date(all_activities, start, end)
        return {
            "activities": activities,
            "pbs": _windowed_pbs(activities, start, end),
            "window_months": 0,
            "window_label": f"last {timerange.strip().lower()}",
        }
    return {
        "activities": all_activities,
        "pbs": _pbs_for_window(all_activities, config_months, today),
        "window_months": config_months,
        "window_label": None,
    }


@app.command()
def dashboard(
    sport: str = typer.Option(
        None,
        "--sport",
        help="Only show this sport for this run: run, cycle, walk, hike, swim, "
        "squash, canoe, strength (overrides the sports config)",
    ),
    timerange: str = typer.Option(
        None,
        "--timerange",
        help="Rolling window ending today, e.g. 10d, 2w, 3m, 1y (overrides pbs_window_months for this run)",
    ),
    minimal: bool = typer.Option(
        False,
        "--minimal",
        help="Show only the sparklines and recent activities for this run",
    ),
) -> None:
    all_activities = _load_activities()
    config = _read_config()
    if minimal:
        config = {**config, "show_pbs": False, "show_sports_summary": False}

    today = date_cls.today()
    try:
        window = _dashboard_window(
            all_activities, timerange, config["pbs_window_months"], today
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    if sport is not None and sport not in compute.ACTIVITY_TYPES:
        typer.echo(
            f"Unknown sport {sport!r}: expected one of "
            f"{', '.join(sorted(compute.ACTIVITY_TYPES))}",
            err=True,
        )
        raise typer.Exit(code=1)
    sports = [sport] if sport is not None else (config["sports"] or None)
    display.render_dashboard(
        window["activities"],
        window["pbs"],
        config,
        today,
        sports=sports,
        window_months=window["window_months"],
        window_label=window["window_label"],
    )


@app.command()
def dash(
    sport: str = typer.Option(
        None,
        "--sport",
        help="Only show this sport for this run: run, cycle, walk, hike, swim, "
        "squash, canoe, strength (overrides the sports config)",
    ),
    timerange: str = typer.Option(
        None,
        "--timerange",
        help="Rolling window ending today, e.g. 10d, 2w, 3m, 1y (overrides pbs_window_months for this run)",
    ),
) -> None:
    """Shorthand for `fit dashboard --minimal`."""
    dashboard(sport=sport, timerange=timerange, minimal=True)


@app.command()
def pbs(
    months: int = typer.Option(
        None,
        "--months",
        help="Only consider activities from the last N months (0 = all-time)",
    ),
) -> None:
    activities = _load_activities()
    config = _read_config()
    window = months if months is not None else config["pbs_window_months"]
    current_pbs = _pbs_for_window(activities, window, date_cls.today())
    display.render_pbs_table(
        current_pbs, sports=config["sports"] or None, window_months=window
    )


@app.command()
def stats(week: bool = False, month: bool = False, year: bool = False) -> None:
    activities = _load_activities()

    today = date_cls.today()
    window = "week" if week else "month" if month else "year" if year else None
    date_range = compute.stats_date_range(window, today)
    if date_range is not None:
        activities = compute.filter_by_date(activities, *date_range)

    display.render_stats(activities, today)


def _import_and_report(new_activities: list[dict]) -> list[dict]:
    """Every import path's tail: dedupe, write, announce PBs, recompute cache.
    Returns what was written."""
    pbs_before_import = storage.read_pbs()

    written = []
    skipped = 0
    for activity in new_activities:
        if storage.activity_exists(activity["id"]):
            skipped += 1
            continue
        storage.write_activity(activity)
        written.append(activity)

    # Once for the batch, not once per activity: nine paddles once announced
    # nine "longest distance" PBs, in file order.
    display.render_new_pb_messages(compute.detect_new_pbs(written, pbs_before_import))

    imported = len(written)
    if imported:
        _recompute_and_write_pbs(_load_activities())

    typer.echo(
        f"Imported {imported} new {'activity' if imported == 1 else 'activities'}, "
        f"skipped {skipped} {'duplicate' if skipped == 1 else 'duplicates'}"
    )
    return written


@app.command(name="import")
def import_activity(path: str) -> None:
    storage.ensure_data_dir()
    max_hr = _read_config()["max_heart_rate"]
    source = Path(path)
    if not source.exists():
        typer.echo(f"No such file or folder: {path}", err=True)
        raise typer.Exit(code=1)
    if not source.is_dir() and source.suffix.lower() != ".fit":
        typer.echo(
            f"Unsupported file type: {source.suffix or path} — fit imports Garmin "
            ".fit files, or a folder of them",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        if source.is_dir():
            new_activities = importers.import_directory(str(source), max_hr)
        else:
            new_activities = [importers.import_fit(str(source), max_hr)]
    except ValueError as exc:
        # Nothing is written: one bad file in a folder stops the batch, so
        # moving it aside and re-running imports the rest in one go.
        typer.echo(f"Import failed: {exc}. Nothing was imported.", err=True)
        raise typer.Exit(code=1) from None
    if not new_activities:
        # Only a folder can come back empty: a wrong path to a watch's mount
        # point would otherwise pass as "Imported 0".
        typer.echo(f"No .fit files in {path}", err=True)
        raise typer.Exit(code=1)

    _import_and_report(new_activities)


@app.command()
def gs() -> None:
    """Shorthand for `garmin-sync --days = 7`."""
    garmin_sync(days=7)


@app.command(name="garmin-sync")
def garmin_sync(
    days: int = typer.Option(
        14, "--days", help="Look back this many days for new activities"
    ),
) -> None:
    storage.ensure_data_dir()
    max_hr = _read_config()["max_heart_rate"]

    try:
        client = garmin.login()
    except garmin.GarminAuthError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    end = date_cls.today()
    start = end - timedelta(days=days)
    summaries = garmin.list_recent_activities(client, start, end)
    typer.echo(
        f"Found {len(summaries)} activities on Garmin Connect since "
        f"{compute.display_date(start.isoformat())}"
    )

    new_activities, tmp_paths, unreadable = [], [], []
    workout_ids = {}  # activity id -> the Garmin workout the device ran
    try:
        for summary in summaries:
            fit_bytes = garmin.download_activity_fit(client, summary["activityId"])
            with tempfile.NamedTemporaryFile(suffix=".fit", delete=False) as tmp:
                tmp.write(fit_bytes)
                tmp_paths.append(tmp.name)
            # Skipped, not fatal: one bad download must not lose the rest, and
            # the next sync retries it, since imported activities are deduped.
            try:
                activity = importers.import_fit(tmp_paths[-1], max_hr)
            except ValueError as exc:
                # fitparse's own error, where there is one: the wrapper's
                # message names a temporary file that is already gone.
                unreadable.append(
                    f"{compute.display_date(summary.get('startTimeLocal'))} "
                    f"{summary.get('activityName', '')} "
                    f"(Garmin activity {summary['activityId']}): "
                    f"{exc.__cause__ or exc}"
                )
                continue
            if activity["type"] == "strength":
                # Connect-app corrections live only in the server-side record;
                # the original FIT keeps the watch's own guess.
                activity = importers.apply_garmin_exercise_sets(
                    activity, garmin.get_exercise_sets(client, summary["activityId"])
                )
            new_activities.append(activity)
            workout_ids[activity["id"]] = summary.get("workoutId")

        written = _import_and_report(new_activities)
    finally:
        for tmp_path in tmp_paths:
            Path(tmp_path).unlink(missing_ok=True)

    # Only what this run wrote, so a re-sync doesn't repeat the warning.
    # No plan just means nothing to check.
    stored = storage.read_training_plan()
    if stored:
        rides = [
            {"date": a["date"], "workout_id": workout_ids[a["id"]]}
            for a in written
            if workout_ids[a["id"]] is not None
        ]
        display.render_followed_other_session(
            training.followed_other_session(rides, stored["pushed"])
        )

    # Every summary in the window, not only what was written: a workout run
    # before the last sync is just as finished.
    run_ids = {s.get("workoutId") for s in summaries} - {None}
    failed = _delete_finished_workouts(client, stored, run_ids)

    for problem in unreadable:
        typer.echo(f"Not imported: {problem}. Re-run garmin-sync to retry.", err=True)
    if failed or unreadable:
        raise typer.Exit(code=1)


def _delete_finished_workouts(
    client: "Garmin", stored: dict | None, run_ids: set
) -> list[str]:
    """Take finished workouts out of the Garmin library, so they leave the
    watch on its next sync: `fit plan`'s and the training plan's. Each is tried
    once — a failure is recorded on its file and reported, not retried, so
    one bad workout cannot fail every later sync. Returns the
    failures."""
    today = date_cls.today()
    failed = []
    deleted = 0
    # Garmin's failures only: anything else is a bug, and recording it as
    # delete_failed would stop that workout ever being retried.
    errors = garmin.api_errors()

    for plan in planner.finished_plans(_load_plans(), today, run_ids):
        try:
            garmin.delete_workout(client, plan["garmin_workout_id"])
            plan["deleted"] = True
            deleted += 1
        except errors as exc:
            plan["delete_failed"] = str(exc)
            failed.append(f"{plan['workout_name']}: still in the library ({exc})")
        storage.write_plan(plan)

    if stored:
        sessions = _expand(stored, _load_activities())["sessions"]
        for entry in training.finished_pushed(stored["pushed"], today, sessions):
            try:
                garmin.delete_workout(client, entry["workout_id"])
                entry["deleted"] = True
                deleted += 1
            except errors as exc:
                entry["delete_failed"] = str(exc)
                failed.append(
                    f"{entry['date']} {entry.get('workout_name', '')}: "
                    f"still in the library ({exc})"
                )
            # After every row, as train sync does, so a crash can't leave the
            # ledger claiming a workout the library no longer holds.
            storage.write_training_plan(stored)

    display.render_workouts_deleted({"deleted": deleted, "failed": failed})
    return failed


def _prompt_params(specs: list[dict]) -> dict:
    """Prompt each spec, re-prompting on ValueError. A "derive" spec computes
    its default at prompt time from the answers so far."""
    params = {}
    for spec in specs:
        default = spec["derive"](params) if "derive" in spec else spec["default"]
        while True:
            raw = typer.prompt(spec["label"], default=str(default))
            try:
                params[spec["key"]] = spec["parse"](str(raw))
                break
            except ValueError as exc:
                typer.echo(f"invalid value: {exc}", err=True)
    return params


def _prompt_optional_value(spec: dict, default: str) -> object:
    """Blank -> None, which is how a repeated group knows it is finished."""
    while True:
        raw = str(typer.prompt(spec["label"], default=default)).strip()
        if not raw:
            return None
        try:
            return spec["parse"](raw)
        except ValueError as exc:
            typer.echo(f"invalid value: {exc}", err=True)


def _prompt_repeated_params(specs: list[dict]) -> list[dict]:
    """Prompt whole groups into a list until the first field is blank.
    planner.repeated_param_specs says which combos loop, so this never names
    one itself."""
    first, rest = specs[0], specs[1:]
    entries: list[dict] = []
    while True:
        value = _prompt_optional_value(
            (
                first
                if not entries
                else {**first, "label": f"{first['label']}, or blank to finish"}
            ),
            str(first["default"]) if not entries else "",
        )
        if value is None:
            if entries:
                return entries
            typer.echo("at least one is needed", err=True)
            continue
        entries.append({first["key"]: value, **_prompt_params(rest)})


@app.command()
def plan(
    sport: str = typer.Option(..., "--sport", help="run | swim | cycle | strength"),
    type: str = typer.Option(
        ...,
        "--type",
        help=(
            "intervals | tempo | baseline | easy | long | endurance | "
            "continuous | straight_sets (availability varies by sport)"
        ),
    ),
    push: bool = typer.Option(
        True, "--push/--no-push", help="Push to Garmin Connect after saving locally"
    ),
    schedule: str = typer.Option(
        None,
        "--schedule",
        metavar="DATE",
        help="Also place the workout on this date (YYYY-MM-DD) in the Garmin calendar",
    ),
) -> None:
    try:
        specs = planner.workout_params(sport, type)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    # Up front, so a typo fails fast and offline. --schedule needs a pushed
    # workout to attach to, so with --no-push it is a contradiction.
    schedule_date = None
    if schedule is not None:
        if not push:
            typer.echo("--schedule cannot be combined with --no-push", err=True)
            raise typer.Exit(code=1)
        try:
            schedule_date = planner.parse_schedule_date(schedule)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from None

    activities = _load_activities()
    recs = planner.recommend_defaults(
        sport, type, activities, _load_plans(), date_cls.today()
    )
    display.render_plan_recommendations(recs)

    params = _prompt_params(planner.apply_recommendations(specs, recs))
    repeated_key, repeated_specs = planner.repeated_param_specs(sport, type)
    if repeated_key:
        params[repeated_key] = _prompt_repeated_params(repeated_specs)
    created = datetime.now().isoformat(timespec="seconds")
    plan_dict = planner.build_plan(sport, type, params, created, schedule_date)
    storage.write_plan(plan_dict)
    display.render_plan_saved(plan_dict, planner.describe_plan(plan_dict))

    if not push:
        return
    try:
        client = garmin.login()
    except garmin.GarminAuthError as exc:
        typer.echo(
            f"{exc}\nThe plan is saved locally — re-run with --no-push to skip Garmin.",
            err=True,
        )
        raise typer.Exit(code=1) from None
    response = garmin.push_workout(client, plan_dict["payload"])
    plan_dict["garmin_workout_id"] = response.get("workoutId")
    storage.write_plan(plan_dict)
    display.render_plan_pushed(plan_dict)

    if schedule_date is None:
        return
    workout_id = plan_dict["garmin_workout_id"]
    if workout_id is None:
        typer.echo(
            "Pushed, but Garmin returned no workout id, so it can't be scheduled.",
            err=True,
        )
        raise typer.Exit(code=1)
    garmin.schedule_workout(client, workout_id, schedule_date)
    plan_dict["scheduled_date"] = schedule_date
    storage.write_plan(plan_dict)
    display.render_plan_scheduled(plan_dict)


@app.command()
def history(n: int = typer.Argument(10)) -> None:
    display.render_history_table(_load_activities(), n)


@app.command()
def calendar() -> None:
    activities = _load_activities()
    display.render_calendar(compute.activity_calendar(activities, date_cls.today()))


@app.command()
def usage() -> None:
    display.render_usage()


# --- fit train: the training plan ------------------------------------------

train_app = typer.Typer(help="The training plan: StrongLifts 5x5 with easy riding")
app.add_typer(train_app, name="train")


def _stored_plan() -> dict:
    """The stored {spec, created, volume, pushed}, or exit with the
    how-to-create-one message."""
    storage.ensure_data_dir()
    stored = storage.read_training_plan()
    if not stored:
        display.render_training_missing()
        raise typer.Exit(code=1)
    return stored


def _expand(stored: dict, activities: list[dict]) -> dict:
    """Re-derive the schedule from the stored description, overlay the Garmin
    ledger, and mark what has been completed. Every `fit train` command starts
    here — the plan is never read back off disk, so its loads always reflect
    what was actually lifted (see training.expand_plan)."""
    plan = training.expand_plan(
        stored["spec"],
        activities,
        date_cls.today(),
        volume=stored.get("volume"),
    )
    sessions = training.apply_pushed(plan["sessions"], stored["pushed"])
    plan["sessions"] = training.match_completion(sessions, activities)
    return plan


def _show_plan(plan: dict, weeks: int | None) -> None:
    grouped = training.group_by_week(plan["sessions"])
    if weeks:
        grouped = grouped[:weeks]
    display.render_training_plan(training.plan_summary(plan, date_cls.today()), grouped)


def _login_or_exit() -> "Garmin":
    try:
        return garmin.login()
    except garmin.GarminAuthError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None


@train_app.command(name="import")
def train_import(
    path: str = typer.Argument(..., help="YAML plan description file"),
    weeks: int = typer.Option(
        0, "--weeks", help="Only show the first N weeks after importing (0 = all)"
    ),
) -> None:
    """Expand a YAML plan description into a dated schedule."""
    activities = _load_activities()

    existing = storage.read_training_plan()
    if existing:
        pending = training.future_pushed(existing["pushed"], date_cls.today())
        if pending:
            typer.echo(
                f"The active plan still has {len(pending)} future session(s) on the "
                "Garmin calendar. Run `fit train clear` first, or they will be left "
                "there with nothing tracking them.",
                err=True,
            )
            raise typer.Exit(code=1)

    today = date_cls.today()
    try:
        spec = training.parse_plan_spec(Path(path).read_text())
        # Expanded once here to derive the starting volume, which is pinned:
        # it is a decision about where you were when the plan began, and
        # re-measuring it weekly would rewrite session sizes as you train.
        plan = training.expand_plan(spec, activities, today)
    except (ValueError, OSError) as exc:
        typer.echo(f"Can't import {path}: {exc}", err=True)
        raise typer.Exit(code=1) from None

    stored = {
        "spec": spec,
        "created": today.isoformat(),
        "volume": plan["volume"],
        "pushed": [],
    }
    storage.write_training_plan(stored)
    _show_plan(_expand(stored, activities), weeks)


@train_app.command(name="show")
def train_show(
    weeks: int = typer.Option(
        0, "--weeks", help="Only show the first N weeks (0 = all)"
    ),
) -> None:
    """Show the active plan with each session marked planned or done."""
    _show_plan(_expand(_stored_plan(), _load_activities()), weeks)


@train_app.command(name="sync")
def train_sync(
    days: int = typer.Option(
        0,
        "--days",
        help="Schedule this many days ahead (0 = config train_sync_window_days)",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be pushed, then stop"
    ),
) -> None:
    """Push and schedule the plan's next sessions onto the Garmin calendar."""
    if _sync(days, yes, dry_run):
        raise typer.Exit(code=1)


def _sync(days: int, yes: bool, dry_run: bool) -> list[str]:
    """train_sync's work; returns the sessions that failed to push. A plain
    function with no defaults, so `refresh` cannot call it with typer's
    OptionInfo standing in for an omitted option (which is truthy)."""
    stored = _stored_plan()
    plan = _expand(stored, _load_activities())
    window_days = days or _read_config()["train_sync_window_days"]
    today = date_cls.today()
    due = training.sync_window(plan["sessions"], today, window_days)
    already = training.pushed_in_window(plan["sessions"], today, window_days)
    if not due:
        display.render_training_synced(
            {
                "scheduled": 0,
                "already": already,
                "window_days": window_days,
                "failed": [],
            }
        )
        return []

    # Confirm before touching the account: login() resumes silently and this
    # creates a workout *and* a calendar entry per session, so a whole batch
    # could otherwise go out with no visible step in between.
    display.render_training_sync_preview(due)
    if dry_run:
        typer.echo("Dry run: nothing pushed.")
        return []
    if not yes and not typer.confirm("Push and schedule these?", default=False):
        typer.echo("Nothing pushed.")
        return []

    client = _login_or_exit()
    scheduled, failed = 0, []
    # Garmin's failures only, so one bad session doesn't lose the rest; a bug
    # in fit, building the payload included, still crashes.
    errors = garmin.api_errors()
    for session in due:
        label = f"{session['date']} {session['workout_name']}"
        args = training.session_to_build_args(session)
        built = planner.build_plan(*args, session["date"], session["date"])
        try:
            response = garmin.push_workout(client, built["payload"])
            workout_id = response.get("workoutId")
            if workout_id is None:
                failed.append(f"{label}: Garmin returned no workout id")
                continue
            placed = garmin.schedule_workout(
                client, workout_id, planner.parse_schedule_date(session["date"])
            )
        except errors as exc:
            failed.append(f"{label}: {exc}")
            continue
        stored["pushed"].append(
            training.ledger_entry(session, workout_id, placed.get("workoutScheduleId"))
        )
        scheduled += 1
        # After every session: a crash must never leave the ledger claiming
        # less than what is actually on the calendar.
        storage.write_training_plan(stored)

    display.render_training_synced(
        {
            "scheduled": scheduled,
            "already": already,
            "window_days": window_days,
            "failed": failed,
        }
    )
    return failed


@train_app.command(name="clear")
def train_clear() -> None:
    """Remove the plan's future sessions from the Garmin calendar and library."""
    if _clear():
        raise typer.Exit(code=1)


def _clear() -> list[str]:
    """train_clear's work; returns the sessions that failed to clear."""
    stored = _stored_plan()
    today = date_cls.today()
    sessions = _expand(stored, _load_activities())["sessions"]
    pending = training.future_pushed(stored["pushed"], today, sessions)
    if not pending:
        display.render_training_cleared({"cleared": 0, "failed": []})
        return []

    client = _login_or_exit()
    cleared, failed = 0, []
    errors = garmin.api_errors()  # as _sync: Garmin's failures only
    for entry in pending:
        label = f"{entry['date']} {entry.get('workout_name', '')}"
        try:
            if entry.get("schedule_id") is not None:
                garmin.unschedule_workout(client, entry["schedule_id"])
        except errors as exc:
            failed.append(f"{label}: {exc}")
            continue
        # Dropped from the ledger, so it re-derives as an ordinary planned
        # session again — there is no per-session state to reset.
        stored["pushed"].remove(entry)
        storage.write_training_plan(stored)
        cleared += 1
        # Unscheduled first, deleted second: whether a library delete also
        # clears the calendar is undocumented, and a calendar entry nothing
        # tracks is worse than a workout left in the library.
        try:
            garmin.delete_workout(client, entry["workout_id"])
        except errors as exc:
            failed.append(
                f"{label}: off the calendar, but still in the library ({exc})"
            )

    display.render_training_cleared({"cleared": cleared, "failed": failed})
    return failed


@train_app.command(name="refresh")
def train_refresh(
    days: int = typer.Option(
        0,
        "--days",
        help="Schedule this many days ahead (0 = config train_sync_window_days)",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt"),
) -> None:
    """Re-push the next sessions at current loads: `clear` then `sync`.

    What is already on the calendar was built against the loads you had when
    it was pushed, and Garmin has no edit endpoint, so replacing it is the only
    way to apply new progress to sessions the watch already holds. Run it after
    `fit garmin-sync` has imported the sessions that moved them.
    """
    stored = _stored_plan()
    sessions = _expand(stored, _load_activities())["sessions"]
    pending = training.future_pushed(stored["pushed"], date_cls.today(), sessions)
    # Confirm before the clear, not between the two steps: `sync` asks for
    # itself, and answering no there would leave the calendar already emptied.
    if not yes and not typer.confirm(
        f"Unschedule {len(pending)} future session(s) and re-push at current loads?",
        default=False,
    ):
        typer.echo("Nothing changed.")
        return
    # Both run before any exit: a session that failed to clear must not stop
    # the rest being re-pushed.
    failed = _clear()
    failed += _sync(days, yes=True, dry_run=False)
    if failed:
        raise typer.Exit(code=1)
