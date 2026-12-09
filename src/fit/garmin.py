"""Garmin Connect API boundary. Returns raw bytes/dicts only — never fit's
activity shape, never the data dir.

Token lives at ~/.garminconnect, outside the data dir, so a zipped backup of
~/.fit carries no login. garminconnect is imported lazily (optional extra).
"""

import io
import zipfile
from datetime import date
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # For annotations only: the import itself stays lazy (optional extra).
    from garminconnect import Garmin

TOKEN_STORE = "~/.garminconnect"

INSTALL_HINT = (
    "fit garmin-sync needs the optional 'garminconnect' dependency.\n"
    "Install it with: pip install -e '.[garmin]'"
)


class GarminAuthError(Exception):
    pass


def _garminconnect() -> ModuleType:
    try:
        import garminconnect
    except ImportError as exc:
        raise GarminAuthError(INSTALL_HINT) from exc
    return garminconnect


def login() -> "Garmin":
    """Resume the saved session, else prompt for credentials (and MFA) and save
    one. Raises GarminAuthError on failure."""
    import typer

    gc = _garminconnect()

    try:
        client = gc.Garmin()
        client.login(TOKEN_STORE)
        return client
    except (gc.GarminConnectAuthenticationError, FileNotFoundError):
        pass  # no usable saved session - fall through to credential login

    email = typer.prompt("Garmin Connect email")
    password = typer.prompt("Garmin Connect password", hide_input=True)
    try:
        client = gc.Garmin(
            email=email,
            password=password,
            prompt_mfa=lambda: typer.prompt("MFA code").strip(),
        )
        client.login(TOKEN_STORE)
    except gc.GarminConnectAuthenticationError as exc:
        raise GarminAuthError(f"Garmin Connect login failed: {exc}") from exc
    return client


def get_exercise_sets(client: "Garmin", garmin_activity_id: int) -> list[dict]:
    """Raw server-side set records for one strength activity: the Connect-app
    corrections the original FIT export never carries. [] if Garmin has none."""
    response = client.get_activity_exercise_sets(garmin_activity_id)
    return response.get("exerciseSets", []) if response else []


def push_workout(client: "Garmin", workout_payload: dict) -> dict:
    """Upload one planner-built payload. Raw response contains "workoutId"."""
    return client.upload_workout(workout_payload)


def get_workout(client: "Garmin", workout_id: int) -> dict:
    """Fetch one workout back. Diffing this against what was pushed is how
    planner.py's schema notes get verified (scripts/diff_workout.py)."""
    return client.get_workout_by_id(workout_id)


def schedule_workout(client: "Garmin", workout_id: int, date_str: str) -> dict:
    """Place one pushed workout on one date. Atomic by design: a multi-week
    plan calls this per session. date_str must be pre-validated by the caller
    (planner.parse_schedule_date) — no date logic here."""
    return client.schedule_workout(workout_id, date_str)


def unschedule_workout(client: "Garmin", scheduled_workout_id: int) -> object:
    """Takes the *schedule* id from schedule_workout, not the workout id — one
    workout can sit on several dates."""
    return client.unschedule_workout(scheduled_workout_id)


def api_errors() -> tuple[type[Exception], ...]:
    """What a failed call to Garmin raises: garminconnect's own errors, or
    requests' (OSError subclasses) when the network drops. For a caller that
    records a failure rather than crashing on it, so a bug in fit still does."""
    gc = _garminconnect()
    return (
        gc.GarminConnectConnectionError,
        gc.GarminConnectTooManyRequestsError,
        gc.GarminConnectAuthenticationError,
        OSError,
    )


def delete_workout(client: "Garmin", workout_id: int) -> object:
    """Remove one workout from the Garmin library. Takes the *workout* id.

    A workout already gone counts as deleted: Garmin answers 404
    (NotFoundException, seen 2026-12-08), and the library ends up as asked.
    garminconnect raises it with no status attribute, only the message, so
    the message is what is matched."""
    try:
        return client.delete_workout(workout_id)
    except Exception as exc:
        if str(exc).startswith("API Error 404"):
            return None
        raise


def list_recent_activities(
    client: "Garmin", start_date: date, end_date: date
) -> list[dict]:
    """Raw activity summaries in range — not yet fit's activity shape."""
    return client.get_activities_by_date(start_date.isoformat(), end_date.isoformat())


def download_activity_fit(client: "Garmin", garmin_activity_id: int) -> bytes:
    """Raw FIT bytes. Garmin's "original" export zips the .fit, so unwrap."""
    gc = _garminconnect()
    # The library declares a str id; Garmin's summaries carry an int.
    raw = client.download_activity(
        str(garmin_activity_id), dl_fmt=gc.Garmin.ActivityDownloadFormat.ORIGINAL
    )
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".fit")]
            if not names:
                raise ValueError(
                    f"no .fit file inside Garmin download for activity {garmin_activity_id}"
                )
            return zf.read(names[0])
    return raw
