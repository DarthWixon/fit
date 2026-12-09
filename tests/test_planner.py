"""Tests for planner.py: input parsing, target-zone math, Garmin payload
structure, and the history-derived recommended defaults."""

from datetime import date

import pytest

from fit import planner

# --- parsing -------------------------------------------------------------------


@pytest.mark.parametrize(
    "parse,good,bad",
    [
        (
            "parse_pace",
            {"4:30": 270, " 10:05 ": 605},
            ["430", "4:5", "4:xx", "-4:30", "4:75", "0:00", ""],
        ),
        ("parse_duration", {"90": 90, "2:00": 120}, ["", "0", "-90", "1.5", "abc"]),
        (
            "parse_schedule_date",
            {"2026-08-28": "2026-08-28", " 2026-08-28 ": "2026-08-28"},
            ["", "2026-8-28", "28-08-2026", "2026/08/28", "2026-13-01", "2026-02-30"],
        ),
        (
            "parse_distance_km",  # prompted in km, stored as metres
            {"16": 16000, " 16.5 ": 16500},
            ["", "0", "-5", "abc", "16km"],
        ),
    ],
)
def test_the_prompt_parsers_accept_only_what_they_should(parse, good, bad):
    fn = getattr(planner, parse)
    for text, expected in good.items():
        assert fn(text) == expected
    for text in bad:
        with pytest.raises(ValueError):
            fn(text)


# --- workout_params ------------------------------------------------------------


def test_workout_params_invalid_combos_raise():
    with pytest.raises(ValueError):
        planner.workout_params("swim", "tempo")
    with pytest.raises(ValueError):
        planner.workout_params("squash", "intervals")


def test_workout_params_returns_copies():
    specs = planner.workout_params("run", "intervals")
    specs[0]["default"] = 99
    assert planner.workout_params("run", "intervals")[0]["default"] != 99


# --- payload structure ---------------------------------------------------------


def _params(sport, workout_type, **overrides):
    params = {
        spec["key"]: spec["parse"](str(spec["default"]))
        for spec in planner.workout_params(sport, workout_type)
        if str(spec["default"])
    }
    params.update(overrides)
    return params


def test_run_intervals_payload():
    plan = planner.build_plan(
        "run", "intervals", _params("run", "intervals"), "2026-07-03T09:00:00"
    )
    payload = plan["payload"]
    assert payload["sportType"]["sportTypeId"] == 1
    assert payload["estimatedDurationInSecs"] > 0

    assert len(payload["workoutSegments"]) == 1
    steps = payload["workoutSegments"][0]["workoutSteps"]
    assert [s["type"] for s in steps] == [
        "ExecutableStepDTO",
        "RepeatGroupDTO",
        "ExecutableStepDTO",
    ]
    assert [s["stepOrder"] for s in steps] == [1, 2, 5]

    warmup, repeat, cooldown = steps
    assert warmup["stepType"]["stepTypeKey"] == "warmup"
    assert warmup["endCondition"]["conditionTypeKey"] == "time"
    assert warmup["endConditionValue"] == 600.0
    assert cooldown["stepType"]["stepTypeKey"] == "cooldown"

    assert repeat["numberOfIterations"] == 6
    assert repeat["endConditionValue"] == 6.0
    interval, recovery = repeat["workoutSteps"]
    assert interval["endCondition"]["conditionTypeKey"] == "distance"
    assert interval["endConditionValue"] == 800.0
    assert interval["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    assert interval["targetValueOne"] < interval["targetValueTwo"]
    assert recovery["stepType"]["stepTypeKey"] == "recovery"
    assert recovery["endCondition"]["conditionTypeKey"] == "time"
    assert recovery["targetType"]["workoutTargetTypeKey"] == "no.target"

    assert plan["workout_name"] == "Run intervals 6x800m @ 4:30/km"


def test_baseline_efforts_have_no_target():
    baseline = planner.build_plan("run", "baseline", _params("run", "baseline"), "t")
    test_step = baseline["payload"]["workoutSegments"][0]["workoutSteps"][1]
    assert test_step["endCondition"]["conditionTypeKey"] == "distance"
    assert test_step["targetType"]["workoutTargetTypeKey"] == "no.target"


def test_swim_intervals_payload():
    """Swim is the one sport whose recoveries are `rest` steps, not
    `recovery` — and the only pace target measured per 100m. A mistake in
    either only shows up on the watch, so it is checked here."""
    plan = planner.build_plan("swim", "intervals", _params("swim", "intervals"), "t")
    assert plan["payload"]["sportType"]["sportTypeId"] == 4
    warmup, repeat, cooldown = plan["payload"]["workoutSegments"][0]["workoutSteps"]
    assert warmup["endCondition"]["conditionTypeKey"] == "distance"
    assert cooldown["endCondition"]["conditionTypeKey"] == "distance"

    interval, rest = repeat["workoutSteps"]
    assert rest["stepType"]["stepTypeKey"] == "rest"
    # The blank pace default leaves the target open.
    assert interval["targetType"]["workoutTargetTypeKey"] == "no.target"

    paced = planner.build_plan(
        "swim", "intervals", _params("swim", "intervals", target_pace_100m=110), "t"
    )
    paced_interval = paced["payload"]["workoutSegments"][0]["workoutSteps"][1][
        "workoutSteps"
    ][0]
    assert paced_interval["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    assert paced["workout_name"] == "Swim intervals 10x100m @ 1:50/100m"


def test_cycle_intervals_power_zone():
    plan = planner.build_plan("cycle", "intervals", _params("cycle", "intervals"), "t")
    interval = plan["payload"]["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][
        0
    ]
    assert interval["targetType"]["workoutTargetTypeKey"] == "power.zone"
    assert interval["targetValueOne"] == 190
    assert interval["targetValueTwo"] == 210
    assert plan["payload"]["sportType"]["sportTypeId"] == 2


def test_cycle_intervals_in_sets_are_sibling_repeats_with_a_rest_between():
    params = {
        "warmup_minutes": 15,
        "sets": 3,
        "reps": 13,
        "work": 30,
        "recovery": 15,
        "set_recovery": 180,
        "cooldown_minutes": 10,
        "target_watts": 250,
    }
    plan = planner.build_plan("cycle", "intervals", params, "t")
    steps = plan["payload"]["workoutSegments"][0]["workoutSteps"]
    shape = [
        (s["stepOrder"], s["stepType"]["stepTypeKey"], s.get("numberOfIterations"))
        for s in steps
    ]
    assert shape == [
        (1, "warmup", None),
        (2, "repeat", 13),
        (5, "recovery", None),
        (6, "repeat", 13),
        (9, "recovery", None),
        (10, "repeat", 13),
        (13, "cooldown", None),
    ]
    assert [c["stepOrder"] for c in steps[3]["workoutSteps"]] == [7, 8]
    assert steps[2]["endConditionValue"] == 180.0
    assert plan["workout_name"] == "Cycle intervals 3x13x0:30 @ 250W"


def test_describe_plan_run_intervals():
    plan = planner.build_plan(
        "run", "intervals", _params("run", "intervals"), "2026-07-03T09:00:00"
    )
    lines = planner.describe_plan(plan)
    assert lines == [
        "Warmup 10:00",
        "6 x 800m @ 4:20–4:40/km, 2:00 recovery",
        "Cooldown 10:00",
    ]


# --- recommend_defaults --------------------------------------------------------

REFERENCE = date(2026, 7, 3)


def _run(date_iso, distance_km, duration_seconds, **extra):
    return {
        "type": "run",
        "date": date_iso,
        "distance_km": distance_km,
        "duration_seconds": duration_seconds,
        **extra,
    }


def test_run_interval_pace_from_best_recent_5k():
    activities = [
        _run("2026-05-14", 5.05, 1330),  # dedicated 5k, 22:10
        _run("2026-06-01", 10.0, 3000, splits={"5k_seconds": 1300}),  # faster split 5k
        _run("2025-01-01", 5.0, 1100),  # outside 6-month window
    ]
    recs = planner.recommend_defaults("run", "intervals", activities, [], REFERENCE)
    # split (1300s) beats dedicated (1330s); the default is rep-length
    # dependent, so it's a derive callable rather than a static value
    rec = recs["target_pace"]
    assert "default" not in rec
    assert rec["derive"]({"rep_distance_m": 800}) == "4:12"  # 260 * 0.97 = 252
    assert rec["derive"]({"rep_distance_m": 1600}) == "4:20"  # plain 5k pace
    assert rec["derive"]({}) == "4:12"  # falls back to the 800m default
    assert "5k" in rec["why"]


def test_run_tempo_pace_is_slower_and_rounded():
    activities = [_run("2026-05-14", 5.0, 1300)]
    recs = planner.recommend_defaults("run", "tempo", activities, [], REFERENCE)
    # 260 * 1.07 = 278.2 -> rounded to 280 = 4:40
    assert recs["target_pace"]["default"] == "4:40"


def test_run_pace_fallback_to_fastest_recent_run():
    activities = [_run("2026-06-20", 4.0, 1120)]  # no ~5k activity; 4:40/km
    recs = planner.recommend_defaults("run", "intervals", activities, [], REFERENCE)
    assert recs["target_pace"]["derive"]({"rep_distance_m": 1600}) == "4:40"
    assert "fastest recent run pace" in recs["target_pace"]["why"]


def test_run_no_history_returns_empty():
    assert planner.recommend_defaults("run", "intervals", [], [], REFERENCE) == {}


def test_swim_css_from_500m_and_1k():
    activities = [
        {
            "type": "swim",
            "date": "2026-06-10",
            "distance_km": 2.0,
            "duration_seconds": 2900,
            "splits": {"500m_seconds": 480, "1k_seconds": 1000},
        }
    ]
    recs = planner.recommend_defaults("swim", "intervals", activities, [], REFERENCE)
    # CSS = (1000 - 480) / 5 = 104 -> 1:44
    assert recs["target_pace_100m"]["default"] == "1:44"
    assert "CSS" in recs["target_pace_100m"]["why"]


def test_swim_fallback_to_1k_pace_then_median():
    only_1k = [
        {
            "type": "swim",
            "date": "2026-06-10",
            "distance_km": 1.0,
            "duration_seconds": 1080,
        }
    ]
    recs = planner.recommend_defaults("swim", "intervals", only_1k, [], REFERENCE)
    assert recs["target_pace_100m"]["default"] == "1:48"

    no_milestones = [
        {
            "type": "swim",
            "date": "2026-06-10",
            "distance_km": 0.8,
            "duration_seconds": 960,
        }
    ]
    recs = planner.recommend_defaults("swim", "intervals", no_milestones, [], REFERENCE)
    assert recs["target_pace_100m"]["default"] == "2:00"
    assert "median" in recs["target_pace_100m"]["why"]


def test_cycle_watts_from_recent_rides():
    activities = [
        {
            "type": "cycle",
            "date": "2026-06-01",
            "distance_km": 30.0,
            "duration_seconds": 3600,
            "avg_power": 187,
        },
        {
            "type": "cycle",
            "date": "2026-06-05",
            "distance_km": 10.0,
            "duration_seconds": 900,
            "avg_power": 320,
        },  # < 20 min: ignored
        {
            "type": "cycle",
            "date": "2026-06-08",
            "distance_km": 40.0,
            "duration_seconds": 5000,
        },  # no power: ignored
    ]
    recs = planner.recommend_defaults("cycle", "intervals", activities, [], REFERENCE)
    # No best_power on these rides, so the whole-ride average stands
    # unadjusted — 187 to the nearest 5. The 95% correction belongs to a real
    # 20-minute effort, not to a ride average that is already sub-threshold.
    assert recs["target_watts"]["default"] == 185


def test_rep_progression_from_previous_plans():
    plans = [
        {
            "id": "2026-06-01T08:00:00",
            "sport": "run",
            "workout_type": "intervals",
            "params": {"reps": 6},
        },
        {
            "id": "2026-06-15T08:00:00",
            "sport": "run",
            "workout_type": "intervals",
            "params": {"reps": 7},
        },
        {
            "id": "2026-06-20T08:00:00",
            "sport": "cycle",
            "workout_type": "intervals",
            "params": {"reps": 3},
        },  # other sport: ignored
    ]
    recs = planner.recommend_defaults("run", "intervals", [], plans, REFERENCE)
    assert recs["reps"]["default"] == 8

    capped = [
        {
            "id": "2026-06-15T08:00:00",
            "sport": "run",
            "workout_type": "intervals",
            "params": {"reps": 10},
        }
    ]
    recs = planner.recommend_defaults("run", "intervals", [], capped, REFERENCE)
    assert "reps" not in recs


# --- steady sessions (easy / long / endurance / continuous) --------------------


@pytest.mark.parametrize(
    "sport,workout_type,params",
    [
        ("run", "easy", {"duration_minutes": 40, "target_pace": 360}),
        ("run", "long", {"distance_m": 16000, "target_pace": 345}),
        ("cycle", "endurance", {"duration_minutes": 90}),
        ("cycle", "long", {"distance_m": 60000}),
        ("swim", "continuous", {"distance_m": 1500, "target_pace_100m": 110}),
    ],
)
def test_steady_workouts_are_a_single_block(sport, workout_type, params):
    """Unlike the quality types, steady sessions have no warmup/cooldown — one
    step, carrying the target band the whole way, or none for an easy ride."""
    plan = planner.build_plan(sport, workout_type, params, "2026-08-24T10:00:00")
    steps = plan["payload"]["workoutSegments"][0]["workoutSteps"]
    assert len(steps) == 1
    assert steps[0]["type"] == "ExecutableStepDTO"
    expected = "no.target" if sport == "cycle" else "pace.zone"
    assert steps[0]["targetType"]["workoutTargetTypeKey"] == expected
    assert plan["payload"]["estimatedDurationInSecs"] > 0


def test_steady_targets_use_the_wider_band():
    tight = planner.build_plan(
        "run",
        "tempo",
        {
            "warmup_minutes": 10,
            "tempo_minutes": 20,
            "target_pace": 300,
            "cooldown_minutes": 10,
        },
        "x",
    )["payload"]["workoutSegments"][0]["workoutSteps"][1]
    wide = planner.build_plan(
        "run", "easy", {"duration_minutes": 40, "target_pace": 300}, "x"
    )["payload"]["workoutSegments"][0]["workoutSteps"][0]
    tight_span = tight["targetValueTwo"] - tight["targetValueOne"]
    wide_span = wide["targetValueTwo"] - wide["targetValueOne"]
    assert wide_span > tight_span


def test_swim_continuous_without_a_pace_target():
    plan = planner.build_plan("swim", "continuous", {"distance_m": 1500}, "x")
    step = plan["payload"]["workoutSegments"][0]["workoutSteps"][0]
    assert step["targetType"]["workoutTargetTypeKey"] == "no.target"


# --- guarded derivations and benchmark payloads --------------------------------


def test_swim_css_rejects_two_incomparable_efforts():
    """The real bug: a 500m from a 2021 drill session (3:56/100m) against a 1k
    from 2025 (2:15/100m) gave 35s/100m — faster than the world record. The
    shorter effort must actually be faster per 100m for the model to mean
    anything."""
    # Dates deliberately within CSS_PAIR_MAX_DAYS, so recency cannot be what
    # rejects the pair — the per-100m ratio has to be.
    swims = [
        {
            "type": "swim",
            "date": "2026-07-01",
            "distance_km": 0.81,
            "duration_seconds": 2461,
            "splits": {"500m_seconds": 1179.9},
        },
        {
            "type": "swim",
            "date": "2026-08-01",
            "distance_km": 1.0,
            "duration_seconds": 1355,
        },
    ]
    derived = planner.derive_swim_css(swims)
    assert derived is not None
    css, why = derived
    assert css == 136  # falls through to 1k pace
    assert "1k pace" in why


def test_swim_css_pair_must_be_close_in_time():
    def same_pair(d1: str, d2: str) -> list[dict]:
        return [
            {"type": "swim", "date": d1, "distance_km": 0.5, "duration_seconds": 480},
            {"type": "swim", "date": d2, "distance_km": 1.0, "duration_seconds": 1000},
        ]

    near = planner.derive_swim_css(same_pair("2026-08-01", "2026-08-08"))
    far = planner.derive_swim_css(same_pair("2026-01-01", "2026-08-08"))
    assert near is not None and "CSS from" in near[1]
    assert far is not None and "CSS from" not in far[1]


def test_derive_target_guards_a_measurement_before_returning_it():
    """A derived target outside PLAUSIBLE_TARGETS comes back as None with a
    reason, so a rejected reading is never silently swapped for a default."""

    def five_k(duration_seconds):
        return [
            {
                "type": "run",
                "date": "2026-08-01",
                "distance_km": 5.0,
                "duration_seconds": duration_seconds,
            }
        ]

    impossible = planner.derive_target("run", five_k(400))
    assert impossible["value"] is None
    assert "outside the plausible" in impossible["why"]
    assert planner.derive_target("run", five_k(1500))["value"] == 1500


def _ride(**fields):
    return {"type": "cycle", "date": "2026-08-01", "duration_seconds": 4000, **fields}


def test_ftp_prefers_a_real_twenty_minute_window_over_a_ride_average():
    """95% is the convention for a 20-minute best effort, so it applies to
    best_power's 20min figure and not to a whole-ride average — which is
    already sub-threshold, and would stack two conservative estimates. The
    window wins even when another ride posted a higher average."""
    windowed = _ride(avg_power=150, best_power={"20min": 200})
    derived = planner.derive_ride_watts([_ride(avg_power=260), windowed])
    assert derived is not None
    watts, why = derived
    assert watts == 190  # 200 * 0.95, not 260
    assert "20min power" in why

    derived = planner.derive_ride_watts([_ride(avg_power=200, duration_seconds=1200)])
    assert derived is not None
    watts, why = derived
    assert watts == 200  # unadjusted
    assert "no 20min power recorded" in why


@pytest.mark.parametrize("seconds,counts", [(1139, False), (1140, True), (1199, True)])
def test_a_bare_twenty_minute_test_is_not_disqualified_by_a_second(seconds, counts):
    """A watch stopped on the beep records 1199s, and rejecting a test that was
    actually done is the worst failure available — the default would ignore it
    and never say why."""
    ride = [
        {
            "type": "cycle",
            "date": "2026-08-01",
            "avg_power": 200,
            "duration_seconds": seconds,
        }
    ]
    assert (planner.derive_ride_watts(ride) is not None) is counts


@pytest.mark.parametrize(
    "sport,bare,wrapped",
    [
        (
            "cycle",
            {"test_minutes": 20},
            {"warmup_minutes": 20, "test_minutes": 20, "cooldown_minutes": 10},
        ),
        (
            "swim",
            {"test_distance_m": 1000},
            {"warmup_m": 200, "test_distance_m": 1000, "cooldown_m": 100},
        ),
    ],
)
def test_bare_baselines_omit_warmup_and_cooldown(sport, bare, wrapped):
    """A zero-length step is not a valid workout, so the wrapping is dropped
    entirely — and the remaining steps stay contiguously numbered."""
    bare_steps = planner.build_plan(sport, "baseline", bare, "x")["payload"][
        "workoutSegments"
    ][0]["workoutSteps"]
    assert len(bare_steps) == 1
    assert bare_steps[0]["stepOrder"] == 1
    assert bare_steps[0]["targetType"]["workoutTargetTypeKey"] == "no.target"

    full = planner.build_plan(sport, "baseline", wrapped, "x")["payload"][
        "workoutSegments"
    ][0]["workoutSteps"]
    assert [s["stepOrder"] for s in full] == [1, 2, 3]


def test_a_bare_test_carries_its_instruction_in_the_name():
    """The name is what the athlete reads on the watch, and nothing else in the
    payload can carry 'warm up before you start recording'."""
    assert "warm up first" in planner.workout_name(
        "cycle", "baseline", {"test_minutes": 20}
    )
    assert "warm up first" not in planner.workout_name(
        "cycle",
        "baseline",
        {"warmup_minutes": 20, "test_minutes": 20, "cooldown_minutes": 10},
    )


# --- strength -------------------------------------------------------------


def _straight_sets_params(**overrides):
    params = {
        "rest": 90,
        "exercises": [
            {"exercise": "deadlift", "sets": 3, "reps": 10, "target_weight_kg": 60.0},
            {"exercise": "squat", "sets": 3, "reps": 10, "target_weight_kg": 50.0},
        ],
    }
    params.update(overrides)
    return params


def _steps(sport, workout_type, params):
    plan = planner.build_plan(sport, workout_type, params, "2026-09-05T10:00:00")
    return plan["payload"]["workoutSegments"][0]["workoutSteps"]


def test_straight_sets_payload_matches_the_live_schema():
    """Field-for-field against a workout dumped from Connect on 2026-09-05
    (scripts/dump_workout.py): one repeat group per exercise, reps as
    the end condition, load on the step with targetType left no.target."""
    steps = _steps("strength", "straight_sets", _straight_sets_params())

    # Ramp sets and their rests ahead of each working group: three for the
    # deadlift (1-6), which starts at 40kg, four for the squat.
    assert [s["stepOrder"] for s in steps] == [*range(1, 8), *range(10, 19)]
    first, second = [s for s in steps if s["type"] == "RepeatGroupDTO"]
    assert first["stepOrder"] == 7
    assert first["numberOfIterations"] == 3

    lift, rest = first["workoutSteps"]
    assert lift["stepOrder"] == 8 and rest["stepOrder"] == 9
    assert lift["category"] == "DEADLIFT"
    assert lift["endCondition"]["conditionTypeKey"] == "reps"
    assert lift["endConditionValue"] == 10.0
    assert lift["weightValue"] == 60.0
    assert lift["weightUnit"] == {
        "unitId": 8,
        "unitKey": "kilogram",
        "factor": 1000.0,
    }
    # Weight is not a target — the live workout leaves this at no.target.
    assert lift["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert rest["stepType"]["stepTypeKey"] == "rest"

    # Numbering continues across groups rather than restarting per exercise.
    assert second["stepOrder"] == 18
    assert [s["stepOrder"] for s in second["workoutSteps"]] == [19, 20]


def test_lat_pulldown_goes_as_a_loaded_pull_up_variant_with_no_ramp():
    """Garmin has no pulldown category: it is PULL_UP's LAT_PULLDOWN, and a
    bare PULL_UP would tell the watch to do pull-ups with 35kg on. A cable
    stack has no bar to ramp from."""
    params = _straight_sets_params(
        exercises=[
            {
                "exercise": "lat_pulldown",
                "sets": 3,
                "reps": 10,
                "target_weight_kg": 35.0,
            }
        ]
    )
    steps = _steps("strength", "straight_sets", params)
    assert [s["type"] for s in steps] == ["RepeatGroupDTO"]
    work = steps[0]["workoutSteps"][0]
    assert (work["category"], work["exerciseName"], work["weightValue"]) == (
        "PULL_UP",
        "LAT_PULLDOWN",
        35.0,
    )


def test_warmup_ramps_to_the_working_weight():
    """The ladder is percentages of the work set rounded to 2.5kg, so it has to
    be read off the payload rather than eyeballed. Every rung is strictly
    heavier than the last and strictly lighter than the work set."""
    params = _straight_sets_params(
        exercises=[
            {"exercise": "squat", "sets": 4, "reps": 6, "target_weight_kg": 70.0}
        ]
    )
    steps = _steps("strength", "straight_sets", params)
    ramp = [s for s in steps if s["stepType"]["stepTypeKey"] == "warmup"]

    assert [(s["weightValue"], s["endConditionValue"]) for s in ramp] == [
        (20.0, 5.0),  # the empty bar
        (37.5, 5.0),  # 55%
        (50.0, 3.0),  # 70%
        (60.0, 2.0),  # 85%
    ]
    # A ramp set is a lift, not cardio: same category as the work set.
    assert {s["category"] for s in ramp} == {"SQUAT"}

    # A light lift rounds 55% back onto the bar, and loses that rung rather
    # than prescribing 20kg twice.
    light = _straight_sets_params(
        exercises=[
            {"exercise": "bench_press", "sets": 3, "reps": 5, "target_weight_kg": 35.0}
        ]
    )
    light_ramp = [
        s
        for s in _steps("strength", "straight_sets", light)
        if s["stepType"]["stepTypeKey"] == "warmup"
    ]
    assert [s["weightValue"] for s in light_ramp] == [20.0, 25.0, 30.0]


def test_straight_sets_omit_weight_when_none_given():
    params = _straight_sets_params(
        exercises=[{"exercise": "squat", "sets": 5, "reps": 5}]
    )
    steps = _steps("strength", "straight_sets", params)
    # No load is nothing to ramp to, so the work sets are the whole workout.
    assert [s["type"] for s in steps] == ["RepeatGroupDTO"]
    lift = steps[0]["workoutSteps"][0]
    assert "weightValue" not in lift
    assert "weightUnit" not in lift


def test_blank_rest_becomes_a_press_lap_step():
    params = _straight_sets_params(rest=0)
    group = next(
        s
        for s in _steps("strength", "straight_sets", params)
        if s["type"] == "RepeatGroupDTO"
    )
    assert group["workoutSteps"][1]["endCondition"]["conditionTypeKey"] == "lap.button"


def test_strength_baseline_is_a_bare_untargeted_top_set():
    steps = _steps("strength", "baseline", {"exercise": "deadlift", "reps": 3})
    assert len(steps) == 1
    assert steps[0]["category"] == "DEADLIFT"
    assert "weightValue" not in steps[0]  # an e1RM test prescribes no load
    assert planner.workout_name(
        "strength", "baseline", {"exercise": "deadlift", "reps": 3}
    ) == ("Strength baseline deadlift 3-rep test (warm up first)")


def test_strength_estimate_counts_reps_and_rests():
    params = _straight_sets_params(
        rest=60,
        exercises=[{"exercise": "squat", "sets": 3, "reps": 10}],
    )
    # 3 x (10 reps x 4s + 60s rest)
    assert planner.estimate_seconds("strength", "straight_sets", params) == 300
    # A press-lap rest has no duration to read, so it falls back rather than
    # counting as free — otherwise the payload would understate the session.
    assert planner.estimate_seconds(
        "strength", "straight_sets", {**params, "rest": 0}
    ) == 3 * (40 + planner._FALLBACK_REST_SECONDS)


def test_parse_exercise_rejects_anything_outside_the_four_lifts():
    assert planner.parse_exercise("Bench Press") == "bench_press"
    assert planner.parse_exercise(" SQUAT ") == "squat"
    with pytest.raises(ValueError):
        planner.parse_exercise("bicep curl")


def test_describe_plan_names_each_lift():
    plan = planner.build_plan(
        "strength", "straight_sets", _straight_sets_params(), "2026-09-05T10:00:00"
    )
    assert planner.describe_plan(plan) == [
        # Each ramp set folds its own press-lap rest onto one line. A deadlift
        # starts at 40kg, not the bar, so its 55% rung (32.5kg) drops out.
        "Warmup Deadlift 5 reps @ 40kg, until lap rest",
        "Warmup Deadlift 3 reps @ 42.5kg, until lap rest",
        "Warmup Deadlift 2 reps @ 50kg, until lap rest",
        "3 x Deadlift 10 reps @ 60kg, 1:30 rest",
        "Warmup Squat 5 reps @ 20kg, until lap rest",
        "Warmup Squat 5 reps @ 27.5kg, until lap rest",
        "Warmup Squat 3 reps @ 35kg, until lap rest",
        "Warmup Squat 2 reps @ 42.5kg, until lap rest",
        "3 x Squat 10 reps @ 50kg, 1:30 rest",
    ]
