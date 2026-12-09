"""Rich terminal rendering. No I/O, no arithmetic — any maths a view needs is
delegated to compute.py.
"""

from collections.abc import Callable
from datetime import date

from rich.console import Console
from rich.table import Table
from rich.text import Text

from fit import compute

console = Console()

_SPARK_CHARS = "▁▂▃▄▅▆▇█"

# Z1..Z5, cool -> hot.
_HR_ZONE_COLORS = ["blue", "green", "yellow", "dark_orange", "red"]
_HR_ZONE_BAR_WIDTH = 10


def render_warnings(messages: list[str]) -> None:
    for message in messages:
        console.print(f"warning: {message}")


def render_usage() -> None:
    console.print(
        "fit dashboard [--sport S] [--timerange 3m]     summary, sparkline, PBs\n"
        "fit dash [--sport S] [--timerange 3m]          = dashboard --minimal (no PBs)\n"
        "fit pbs [--months N]                           personal bests table\n"
        "fit stats [--week|--month|--year]              totals + breakdown by type\n"
        "fit import <path>                              FIT file, or a folder of them\n"
        "fit garmin-sync [--days N]                     pull recent Garmin activities\n"
        "fit gs                                         = garmin-sync --days 7\n"
        "fit plan --sport S --type T [--no-push]        build a workout, push to Garmin\n"
        "fit plan ... --schedule YYYY-MM-DD             also schedule it on Garmin\n"
        "fit train import <plan.yaml> [--weeks N]       date the plan from a description\n"
        "fit train show [--weeks N]                     the plan, with what's done\n"
        "fit train sync [--days N] [--yes] [--dry-run]  push + schedule what is next\n"
        "fit train clear                                take future sessions off Garmin\n"
        "fit train refresh [--days N] [--yes]           clear + sync at current loads\n"
        "fit history [N]                                last N activities (default 10)\n"
        "fit calendar                                   active days, last 2 months\n"
        "fit usage                                      this screen\n"
        "\n"
        "Data dir: ~/.fit  (override: FIT_DATA_DIR=path fit ...)\n"
        "Config:   ~/.fit/config  (hand-editable, see comments in the file)"
    )


def render_sparkline(data: list[float], label: str, partial_last: bool = False) -> None:
    """partial_last dims the final bar: a week that is only low because it is
    not over yet."""
    if not data:
        console.print(f"{label}: [dim](no data)[/dim]")
        return

    lo, hi = min(data), max(data)
    if hi == lo:
        # A flat line: mid-height for steady volume, the floor for none at all.
        indices = [len(_SPARK_CHARS) // 2 if hi else 0] * len(data)
    else:
        indices = [round((v - lo) / (hi - lo) * (len(_SPARK_CHARS) - 1)) for v in data]
    spark = "".join(_SPARK_CHARS[i] for i in indices)
    if partial_last:
        spark = f"{spark[:-1]}[dim]{spark[-1]}[/dim]"

    console.print(f"[cyan]{label}[/cyan]: {spark}  ({lo:.1f}–{hi:.1f})")


def _format_volume(activity: dict) -> str:
    """How much was done, in the sport's own unit: tonnage for a gym session,
    distance for anything that covers ground."""
    if activity.get("type") == "strength":
        tonnage = compute.total_weight_lifted(activity)
        return f"{tonnage:,.0f}kg" if tonnage else "—"
    if activity.get("type") in compute.NO_DISTANCE_TYPES:
        return "—"
    distance_km = activity.get("distance_km", 0) or 0
    return f"{distance_km:.2f}km"


def _format_effort(activity: dict) -> str:
    """Avg power for a ride that has it, else pace or speed; "—" for a sport
    with no such thing."""
    if activity.get("type") == "cycle" and activity.get("avg_power") is not None:
        return f"{round(activity['avg_power'])}W avg"
    distance_km = activity.get("distance_km", 0) or 0
    duration_seconds = activity.get("duration_seconds", 0) or 0
    return compute.calc_pace(distance_km, duration_seconds, activity.get("type", ""))


def _format_hr_zones(activity: dict) -> Text | str:
    """Segmented colour bar, width proportional to each zone's share. "—" when
    the activity has no hr_zones (pre-feature, CSV-only Strava import, or max HR
    unset)."""
    percentages = compute.hr_zone_percentages(activity.get("hr_zones"))
    if percentages is None:
        return "—"
    bar = Text()
    allocated = 0
    for i in range(1, 6):
        if i < 5:
            width = round(percentages[f"zone{i}"] / 100 * _HR_ZONE_BAR_WIDTH)
        else:
            width = _HR_ZONE_BAR_WIDTH - allocated
        width = max(width, 0)
        allocated += width
        if width:
            bar.append("█" * width, style=_HR_ZONE_COLORS[i - 1])
    return bar


def render_history_table(activities: list[dict], n: int) -> None:
    recent = sorted(activities, key=lambda a: a.get("date", ""), reverse=True)[:n]
    if not recent:
        console.print("[dim]No activities yet.[/dim]")
        return

    table = Table(title=f"Last {len(recent)} Activities")
    table.add_column("Date")
    table.add_column("Type")
    # "Volume", not "Distance": tonnage for strength.
    table.add_column("Volume", justify="right")
    table.add_column("Duration", justify="right")
    # "Effort", not "Pace": power for a ride that records it.
    table.add_column("Effort", justify="right")
    table.add_column("HR Zones", justify="left")

    for activity in recent:
        duration_seconds = activity.get("duration_seconds", 0) or 0
        table.add_row(
            compute.display_date(activity.get("date")),
            activity.get("type", ""),
            _format_volume(activity),
            _format_duration(duration_seconds),
            _format_effort(activity),
            _format_hr_zones(activity),
        )
    console.print(table)


def render_pbs_table(
    pbs: dict,
    sports: list[str] | None = None,
    window_months: int = 0,
    window_label: str | None = None,
) -> None:
    if window_label:
        title = f"Personal Bests ({window_label})"
    elif window_months:
        months = "Month" if window_months == 1 else f"{window_months} Months"
        title = f"Personal Bests (Last {months})"
    else:
        title = "Personal Bests"
    if not any(value for key, value in pbs.items() if key != "computed_from"):
        console.print(f"[dim]{title}: none yet.[/dim]")
        return
    table = Table(title=title)
    table.add_column("Type")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_column("Date")

    for activity_type, type_pbs in pbs.items():
        if activity_type in ("computed_from", "strength"):
            continue
        if sports and activity_type not in sports:
            continue
        collapsed = compute.best_pb_per_label(type_pbs)
        for key, value in collapsed.items():
            if key.endswith("_date"):
                continue
            pb_date = compute.display_date(collapsed.get(_date_key_for(key)))
            label, formatted = _format_pb_metric(key, value)
            table.add_row(activity_type, label, formatted, pb_date)

    console.print(table)

    # Its own table: strength PBs are keyed by exercise, not distance label, so
    # one row per exercise carries both metrics side by side.
    if pbs.get("strength") and not (sports and "strength" not in sports):
        _render_strength_pbs_table(pbs["strength"], f"Strength {title}")


def _humanise_exercise(name: str) -> str:
    """ "shoulder_press" -> "Shoulder press"."""
    return name.replace("_", " ").capitalize()


def _format_kg_with_date(value: float | None, pb_date: str | None) -> str:
    """ "120kg (01/08/2026)". Both metrics carry their own date, so a shared
    Date column would have to pick one."""
    if value is None:
        return "—"
    weight = f"{value:g}kg"
    shown = compute.display_date(pb_date)
    return f"{weight} [dim]({shown})[/dim]" if shown else weight


def _render_strength_pbs_table(strength_pbs: dict, title: str) -> None:
    table = Table(title=title)
    table.add_column("Exercise")
    table.add_column("Heaviest Set", justify="right")
    table.add_column("Best e1RM", justify="right")
    for name in sorted(strength_pbs):
        exercise_pbs = strength_pbs[name]
        table.add_row(
            _humanise_exercise(name),
            _format_kg_with_date(
                exercise_pbs.get("heaviest_set_kg"),
                exercise_pbs.get("heaviest_set_date"),
            ),
            _format_kg_with_date(
                exercise_pbs.get("best_e1rm_kg"), exercise_pbs.get("best_e1rm_date")
            ),
        )
    console.print(table)


def _render_type_summary_table(activities: list[dict], title: str) -> None:
    table = Table(title=title)
    table.add_column("Type")
    table.add_column("Count", justify="right")
    table.add_column("Time", justify="right")
    table.add_column("Distance", justify="right")
    for row in compute.summarize_by_type(activities):
        distance = (
            "—"
            if row["type"] in compute.NO_DISTANCE_TYPES
            else f"{row['distance_km']:.1f}km"
        )
        table.add_row(
            row["type"],
            str(row["count"]),
            _format_duration(row["duration_seconds"]),
            distance,
        )
    console.print(table)


def render_sports_summary(activities: list[dict]) -> None:
    """Callers must not pre-filter by sport; by date is fine."""
    _render_type_summary_table(activities, title="Sports Summary")


def _render_month_block(month: dict) -> Text:
    lines = [f"[bold]{month['label']}[/bold]", "[dim]Mo Tu We Th Fr Sa Su[/dim]"]
    active = set(month["active_days"])
    for week in month["weeks"]:
        cells = []
        for day in week:
            if not day:
                cells.append("  ")
            elif day in active:
                cells.append(f"[bold green]{day:2d}[/bold green]")
            else:
                cells.append(f"{day:2d}")
        lines.append(" ".join(cells))
    return Text.from_markup("\n".join(lines))


def render_calendar(months: list[dict]) -> None:
    """activity_calendar's grids, side by side. Active days bold green."""
    grid = Table.grid(padding=(0, 2, 0, 0))
    for _ in months:
        grid.add_column()
    grid.add_row(*(_render_month_block(month) for month in months))
    console.print(grid)


def _last_week_partial(weekly: list[dict], today: date) -> bool:
    """Does the series end on the still-in-progress current week?"""
    return bool(weekly) and compute.is_current_week(weekly[-1]["week"], today)


def render_stats(activities: list[dict], today: date) -> None:
    if not activities:
        console.print("[dim]No activities yet.[/dim]")
        return

    totals = compute.stats_totals(compute.summarize_by_type(activities))
    noun = "activity" if totals["count"] == 1 else "activities"
    console.print(
        f"[bold]{totals['count']}[/bold] {noun}, "
        f"[bold]{_format_duration(totals['duration_seconds'])}[/bold] total time, "
        f"[bold]{totals['distance_km']:.1f}km[/bold] total"
    )

    _render_type_summary_table(activities, title="By type")

    weekly = compute.weekly_volumes(activities, through=today)
    render_sparkline(
        [w["duration_seconds"] / 3600 for w in weekly],
        "Weekly volume (hours)",
        partial_last=_last_week_partial(weekly, today),
    )


def render_dashboard(
    activities: list[dict],
    pbs: dict,
    config: dict,
    today: date,
    sports: list[str] | None = None,
    window_months: int = 0,
    window_label: str | None = None,
) -> None:
    """Blocks: volume sparkline -> time-range banner -> history -> calendar ->
    PBs -> sports summary.

    Sports summary renders last over the *unfiltered* list, so it shows every
    type even when the sport filter matches nothing else on the page.
    The sparkline caps to config["dashboard_weeks"] unless --timerange drives it."""
    # --timerange, when given, wins over the config cap.
    weeks_cap = 0 if window_label else config["dashboard_weeks"]

    if not activities:
        if window_label:
            console.print(f"[dim]No activities in {window_label}.[/dim]")
        else:
            console.print(
                "[dim]No activities logged yet. Use `fit import <path>` to add one.[/dim]"
            )
        return

    filtered = compute.filter_by_types(activities, sports) if sports else activities
    if not filtered:
        console.print("[dim]No activities match the configured sport filter.[/dim]")
        console.print()
    else:
        if config["show_sparkline"]:
            weekly = compute.weekly_volumes(filtered, through=today)
            volume_label = "Weekly volume (hours)"
            if weeks_cap:
                weekly = weekly[-weeks_cap:]
                volume_label += f" (last {weeks_cap} wks)"
            render_sparkline(
                [w["duration_seconds"] / 3600 for w in weekly],
                volume_label,
                partial_last=_last_week_partial(weekly, today),
            )
            console.print()

        if window_label:
            console.print(f"[dim]Time range: {window_label}[/dim]")
            console.print()

        render_history_table(filtered, config["history_count"])
        console.print()

        if config["show_calendar"]:
            render_calendar(compute.activity_calendar(filtered, today))
            console.print()

        if config["show_pbs"]:
            render_pbs_table(
                pbs,
                sports=sports,
                window_months=window_months,
                window_label=window_label,
            )
            console.print()

    if config["show_sports_summary"]:
        render_sports_summary(activities)


def _format_duration(total_seconds: float) -> str:
    minutes, seconds = divmod(round(total_seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m{seconds:02d}s"


def _format_seconds_colon(total_seconds: float) -> str:
    """mm:ss for "New PB" messages, distinct from the tables' _format_duration."""
    minutes, seconds = divmod(round(total_seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _parse_pb_key(key: str) -> dict:
    """The pbs.json key-naming convention in one place ->
    {"category", "label", "date_key"}."""
    date_key = None
    for suffix in ("_seconds", "_km", "_m", "_kg"):
        if key.endswith(suffix):
            date_key = key[: -len(suffix)] + "_date"
            break

    # "{exercise}_heaviest_set_kg" — the exercise may itself contain
    # underscores, so it is whatever precedes the metric suffix.
    for suffix, category in (
        ("_heaviest_set_kg", "strength_heaviest"),
        ("_best_e1rm_kg", "strength_e1rm"),
    ):
        if key.endswith(suffix):
            return {
                "category": category,
                "label": key[: -len(suffix)],
                "date_key": date_key,
            }

    if key.startswith("fastest_") and key.endswith("_seconds"):
        label = key[len("fastest_") : -len("_seconds")]
        if label.endswith("_split"):
            category, label = "split", label[: -len("_split")]
        else:
            category = "milestone"
    elif key == "longest_distance_km":
        category, label = "longest_distance", None
    elif key == "most_elevation_gain_m":
        category, label = "elevation", None
    else:
        category, label = "unknown", None

    return {"category": category, "label": label, "date_key": date_key}


def _date_key_for(key: str) -> str | None:
    return _parse_pb_key(key)["date_key"]


def _pb_label(parsed: dict) -> str | None:
    """The PB's name in lower case, shared by the PB table and the "New ..."
    messages; None for a key neither knows."""
    category, label = parsed["category"], parsed["label"]
    if category == "milestone":
        return f"fastest {label}"
    if category == "split":
        return f"fastest {label} split"
    if category == "longest_distance":
        return "longest distance"
    if category == "elevation":
        return "most elevation gain"
    if category == "strength_heaviest":
        return f"heaviest {label.replace('_', ' ')}"
    if category == "strength_e1rm":
        return f"best {label.replace('_', ' ')} e1RM"
    return None


def _format_pb_value(
    category: str, value: float, format_time: Callable[[float], str]
) -> str:
    """format_time differs by caller: the table's 21m40s, the messages' 21:40."""
    if category in ("milestone", "split"):
        return format_time(value)
    if category == "longest_distance":
        return f"{value:.1f}km"
    if category == "elevation":
        return f"{value:.0f}m"
    return f"{value:g}kg"


def _format_pb_metric(key: str, value: float) -> tuple[str, str]:
    parsed = _parse_pb_key(key)
    label = _pb_label(parsed)
    if label is None:
        return key, str(value)
    return (
        label[0].upper() + label[1:],
        _format_pb_value(parsed["category"], value, _format_duration),
    )


def render_new_pb_messages(new_pbs: list[dict]) -> None:
    """detect_new_pbs' entries as "New fastest 5k: 21:40"-style lines."""
    for pb in new_pbs:
        parsed = _parse_pb_key(pb["key"])
        label = _pb_label(parsed)
        if label is None:
            continue
        value = _format_pb_value(parsed["category"], pb["value"], _format_seconds_colon)
        console.print(f"New {label}: {value}", highlight=False)


def render_plan_recommendations(recs: dict) -> None:
    """recommend_defaults' output; prints nothing when empty."""
    if not recs:
        return
    console.print("[dim]Recommended from your history:[/dim]")
    for rec in recs.values():
        if "default" in rec:
            console.print(f"[dim]  {rec['default']} — {rec['why']}[/dim]")
        else:
            # Either a "derive" rec, whose value resolves in the prompt
            # itself, or a why-only one reporting a rejected measurement.
            # Both have only the why worth showing here.
            console.print(f"[dim]  {rec['why']}[/dim]")


def render_plan_saved(plan: dict, step_lines: list[str]) -> None:
    """step_lines come from planner.describe_plan, already formatted."""
    console.print(f"[bold]{plan['workout_name']}[/bold]")
    for line in step_lines:
        console.print(f"  {line}")
    console.print(f"Saved: plans/{plan['id']}.json")


def render_plan_pushed(plan: dict) -> None:
    console.print(
        f"Pushed to Garmin Connect (workout id {plan.get('garmin_workout_id')}) — "
        "it will appear under Training > Workouts on the watch's next sync"
    )


def render_plan_scheduled(plan: dict) -> None:
    console.print(
        f"Scheduled for {compute.display_date(plan.get('scheduled_date'))} — it "
        "will appear on that "
        "date in the Garmin Connect calendar on the watch's next sync"
    )


# --- training plans (fit train) -------------------------------------------


def _format_lift_target(lift: str, entry: dict) -> str:
    """'Squat 105 → 123kg': a strength target is a journey, not a figure. Both
    are e1RM estimates, so whole kg — a decimal reads as a bar weight."""
    name = lift.replace("_", " ").capitalize()
    if entry.get("goal_e1rm_kg") is None:
        return f"{name} {entry['current_e1rm_kg']:.0f}kg"
    mine = " (your goal)" if entry.get("goal_set") else ""
    return (
        f"{name} {entry['current_e1rm_kg']:.0f} → {entry['goal_e1rm_kg']:.0f}kg{mine}"
    )


def render_training_plan(summary: dict, weeks: list[dict]) -> None:
    """plan_summary's dict + group_by_week's rows. All grouping and counting
    happens there; this only prints."""
    console.print(f"[bold]{summary['title']}[/bold]")

    days = summary["days_to_go"]
    when = (
        f"in {days} days" if days > 0 else "today" if days == 0 else f"{-days} days ago"
    )
    console.print(
        f"{summary['weeks']} weeks from "
        f"{compute.display_date(summary['start_date'], year=False)} · ends "
        f"{compute.display_date(summary['end_date'], year=False)} ({when})"
    )
    console.print(
        f"{summary['completed']}/{summary['sessions']} sessions done · "
        f"{summary['scheduled']} on the Garmin calendar"
    )
    targets = " · ".join(
        _format_lift_target(lift, entry)
        for lift, entry in summary.get("targets", {}).items()
    )
    if targets:
        # A projected goal is the ceiling, not a forecast: it assumes every
        # session to the plan's end succeeds.
        console.print(
            "[dim]Lifts (e1RM now → plan's end if every session succeeds): "
            f"{targets}[/dim]"
        )
    volume = summary.get("volume") or {}
    if volume.get("why"):
        scale = round(volume.get("start_scale", 1) * 100)
        console.print(f"[dim]Starting volume: {scale}% — {volume['why']}[/dim]")
    if summary.get("stale"):
        console.print(
            f"[dim]{summary['stale']} session(s) marked * were pushed at an "
            "earlier load and can't be updated — Garmin has no edit endpoint. "
            "`fit train clear` removes them so they re-push at current loads.[/dim]"
        )
    for warning in summary.get("warnings", []):
        console.print(f"[yellow]note:[/yellow] {warning}")

    table = Table(title="Training Plan")
    table.add_column("Week")
    table.add_column("Date")
    table.add_column("Session")
    table.add_column("Garmin")
    table.add_column("Done", justify="center")

    for week in weeks:
        table.add_section()
        for index, session in enumerate(week["sessions"]):
            day = date.fromisoformat(session["date"])
            table.add_row(
                "" if index else str(week["week"]),
                f"{day.strftime('%a')} {day.strftime('%d/%m')}",
                session["workout_name"],
                _format_session_garmin(session),
                _format_session_done(session),
            )
    console.print(table)


def _format_session_garmin(session: dict) -> str:
    """A pushed session is a frozen copy on the account; "stale" means the live
    derivation has moved on from what the watch holds."""
    if session.get("deleted"):
        return "[dim]removed[/dim]"
    if session.get("stale"):
        return "[yellow]on watch*[/yellow]"
    if session.get("pushed"):
        return "[green]on watch[/green]"
    return "[dim]planned[/dim]"


def _format_session_done(session: dict) -> str:
    return "[green]✓[/green]" if session.get("completed") else "[dim]·[/dim]"


def render_training_sync_preview(sessions: list[dict]) -> None:
    """What sync is about to push, printed before it asks to go ahead."""
    console.print(
        f"[bold]About to push {len(sessions)} workout(s) to Garmin Connect[/bold] "
        f"({compute.display_date(sessions[0]['date'], year=False)} to "
        f"{compute.display_date(sessions[-1]['date'], year=False)}):"
    )
    for session in sessions:
        day = compute.display_date(session["date"], year=False)
        console.print(f"  {day}  {session.get('workout_name', '')}")


def render_followed_other_session(mismatches: list[dict]) -> None:
    """Rides that ran another day's workout (training.followed_other_session)."""

    def day(iso: str) -> str:
        return compute.display_date(iso, year=False)

    for m in mismatches:
        followed = m["followed"]
        meant = m["scheduled"]
        instead = (
            f", not {day(meant['date'])}'s {meant['workout_name']}" if meant else ""
        )
        console.print(
            f"warning: your {day(m['date'])} {followed['sport']} followed the "
            f"{day(followed['date'])} workout ({followed['workout_name']}){instead}. "
            "The device was likely holding an old calendar: sync it before "
            "the next session."
        )


def render_training_synced(summary: dict) -> None:
    """{scheduled, already, window_days, failed}."""
    console.print(
        f"Scheduled {summary['scheduled']} session(s) on the Garmin calendar "
        f"for the next {summary['window_days']} days "
        f"({summary['already']} already scheduled)"
    )
    for failure in summary.get("failed", []):
        console.print(f"warning: {failure}")
    if summary["scheduled"]:
        console.print(
            "[dim]They will appear in the Garmin Connect calendar on the "
            "watch's next sync.[/dim]"
        )


def render_training_cleared(summary: dict) -> None:
    console.print(
        f"Unscheduled {summary['cleared']} future session(s) from the Garmin calendar"
    )
    for failure in summary.get("failed", []):
        console.print(f"warning: {failure}")


def render_workouts_deleted(summary: dict) -> None:
    """{deleted, failed}: garmin-sync's clean-up of finished workouts."""
    if summary["deleted"]:
        console.print(
            f"Deleted {summary['deleted']} finished workout(s) from the Garmin library"
        )
    for failure in summary["failed"]:
        console.print(f"warning: {failure}")


def render_training_missing() -> None:
    console.print(
        "No active training plan. Create one with:\n  fit train import <plan.yaml>"
    )
