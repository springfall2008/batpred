# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Tests for AnnualPredictor.run()'s orchestration: the single-tariff tail, fast mode,
the weather caveats, postcode resolution, per-day failure handling, run_day()'s plans
capture and the load source.

Nothing here touches the network or builds a real Predbat instance: the engine globals
run() reaches through (AnnualTariff, select_samples, run_day, AnnualWeather,
resolve_postcode, create_headless_predbat, _run_scenarios) are swapped for stubs for the
duration of each run, in the same style as test_annual_export_sweep's run() test. The
stubs fail or succeed on sentinel config keys so each test drives exactly one branch.
"""

import asyncio
import contextlib
from datetime import date

import annual
from annual import SCENARIO_FIELDS, SCENARIO_KEYS, AnnualConfigError, AnnualPredictor
from annual_interpolate import ANCHOR_MONTHS


class _StubHeadlessPredbat:
    """Stands in for create_headless_predbat()'s return value; nothing reads it here."""


class _StubTariff:
    """An AnnualTariff stand-in driven by a sentinel key in its config.

    "sentinel": "FAIL" makes every fetch_month fail (the month is unavailable); anything
    else succeeds with empty rates, which reads as "stable" and keeps fast mode viable.
    """

    def __init__(self, config, log=None, predbat=None, storage=None, timezone=None):
        """Read the sentinel and set up the bookkeeping the run() loop expects."""
        self.sentinel = config.get("sentinel")
        self.fallback_months = set()
        self.unpaid_export_months = set()
        self.standing_charge_p_per_day = 50.0
        self.fetch_month_calls = []

    async def fetch_month(self, year, month):
        """Record the call and report availability according to the sentinel."""
        self.fetch_month_calls.append((year, month))
        return self.sentinel != "FAIL"

    def rates_for(self, midnight_utc, minutes):
        """Return empty import rates and no export rates, the "stable tariff" case."""
        return {}, {}


class _VolatileStubTariff(_StubTariff):
    """A _StubTariff whose rates scale with the day of the month, so fast mode declines.

    Every anchor month contributes ~15 daily means spanning 10-290 p/kWh, a coefficient of
    variation far above the 0.10 limit, which is exactly the day-to-day price movement the
    fast-mode check exists to catch (an Agile-like tariff, where interpolated months would
    be tens of percent out).
    """

    def rates_for(self, midnight_utc, minutes):
        """Return import rates proportional to the day of the month; no export rates."""
        return {minute: float(midnight_utc.day * 10) for minute in range(minutes)}, {}


class _StubWeatherClient:
    """An AnnualWeather stand-in whose fetch() hands back a pre-canned weather year.

    forecast_available and fallback_months are class attributes read through the instance,
    so a test selects a variant by passing the subclass, never by mutating a stub instance
    that run() constructs itself.
    """

    forecast_available = False
    fallback_months = frozenset()

    def __init__(self, solar, latitude=None, longitude=None, log=None, storage=None, p10_fallback=None, months=None):
        """Accept exactly the arguments run() passes, and remember the location it resolves to."""
        self.solar = solar
        self.latitude = latitude
        self.longitude = longitude

    async def fetch(self, year):
        """Return a stub weather year carrying the canned forecast/fallback state."""
        weather = _StubWeatherYear()
        weather.forecast_available = self.forecast_available
        weather.fallback_months = self.fallback_months
        return weather

    async def fetch_json(self, *args, **kwargs):
        """Fail loudly: a lat/long location must never reach postcode resolution."""
        raise AssertionError("a lat/long location must not trigger postcode resolution")


class _CoveredStubWeatherClient(_StubWeatherClient):
    """A _StubWeatherClient variant whose archive covered the year but fell back on month 6."""

    forecast_available = True
    fallback_months = frozenset({6})


class _StubWeatherYear:
    """A WeatherYear stand-in exposing only the two attributes run() reads."""

    def __init__(self):
        """Start with the forecast unavailable and no fallback months."""
        self.forecast_available = False
        self.fallback_months = frozenset()


def _fake_select_samples(weather, year, month, samples_per_month, has_solar=True, sampling="percentile"):
    """Return exactly one fixed sample day for the month, regardless of weather."""
    return [(date(year, month, 15), 1.0)]


def _fake_run_day(predbat, config, weather, tariff, load_source, day, midnight_utc, plans=None, baseline_tariff=None):
    """Return the zeroed scenario dict the month rows need; the real run_day() is sync."""
    return {key: {field: 0.0 for field in SCENARIO_FIELDS} for key in SCENARIO_KEYS}


def base_config(**overrides):
    """Return a minimal valid annual config, with top-level annual overrides applied."""
    config = {
        "location": {"latitude": 51.5, "longitude": -0.1},
        "battery": {"size_kwh": 9.5, "inverter_kw": 5.0},
        "load": {"annual_kwh": 3800},
        "tariff": {"rates_import": [{"rate": 25.0}]},
    }
    config.update(overrides)
    return {"annual": config}


@contextlib.contextmanager
def _stubbed_engine(tariff=_StubTariff, select_samples=_fake_select_samples, run_day=_fake_run_day, weather_client=None, postcode=None):
    """Swap annual's engine globals for stubs for the duration of the block, then restore them.

    Only the globals a test actually needs to change are replaced; the rest keep their
    defaults so a test cannot accidentally depend on a stub another test installed.
    """
    original = (annual.AnnualTariff, annual.select_samples, annual.run_day, annual.AnnualWeather, annual.resolve_postcode, annual.create_headless_predbat)
    annual.AnnualTariff = tariff
    annual.select_samples = select_samples
    annual.run_day = run_day
    annual.create_headless_predbat = lambda work_dir, timezone, log: _StubHeadlessPredbat()
    if weather_client is not None:
        annual.AnnualWeather = weather_client
    if postcode is not None:
        annual.resolve_postcode = postcode
    try:
        yield
    finally:
        annual.AnnualTariff, annual.select_samples, annual.run_day, annual.AnnualWeather, annual.resolve_postcode, annual.create_headless_predbat = original


class _LogCollector:
    """Collects the log lines a run emits, list-style, so assertions read like the rest of the suite."""

    def __init__(self):
        """Start with an empty line list."""
        self.lines = []

    def __call__(self, line):
        """Append one log line."""
        self.lines.append(line)


def test_annual_run_single(my_predbat):
    """run()'s single-tariff path: the month loop, the baseline-fallback caveat, the car-overflow
    warning and the terminal progress event - none of which the sweep test exercises.

    The config carries an explicit month subset (which validate_config forces fast_mode off
    for anyway), a baseline tariff whose every fetch fails (so the run-wide baseline-fallback
    caveat must appear) and a car whose sessions cannot fit the six-hour cap (so the overflow
    warning must be logged once and carried as a caveat).
    """
    failed = False

    config = base_config(months=[6])
    config["annual"]["load"]["car_charging_kwh"] = 8000
    config["annual"]["load"]["car_rate_kw"] = 3.0
    config["annual"]["baseline_tariff"] = {"rates_import": [{"rate": 25.0}], "sentinel": "FAIL"}
    predictor = AnnualPredictor(config, log=_LogCollector())

    progress_events = []

    def progress(completed, total, message):
        """Record the run's progress events."""
        progress_events.append((completed, total, message))

    with _stubbed_engine():
        results = asyncio.run(predictor.run(progress=progress))

    print("Test: the single-tariff run plans exactly the requested month")
    if results["annual"]["months_included"] != 1 or results["annual"]["months_excluded"] != []:
        print("  ERROR: expected 1 included month and none excluded, got {} / {}".format(results["annual"]["months_included"], results["annual"]["months_excluded"]))
        failed = True
    if results["months_requested"] != [6]:
        print("  ERROR: an explicit month subset should be recorded in the document, got {}".format(results.get("months_requested")))
        failed = True
    row = results["months"][0]
    if row["month"] != 6 or row["status"] != "ok":
        print("  ERROR: expected June to plan ok, got {}".format(row))
        failed = True
    if "plans" in row:
        print("  ERROR: a non-debug run must capture no plans, got {}".format(row.get("plans")))
        failed = True

    print("Test: the failing baseline tariff raises the run-wide baseline-fallback caveat")
    caveats = " ".join(results["caveats"])
    if "No baseline-tariff rates were available for month(s) [6]" not in caveats:
        print("  ERROR: the baseline-fallback caveat should name month 6, got {}".format(results["caveats"]))
        failed = True

    print("Test: a car whose sessions cannot fit the six-hour cap warns once, per run")
    if "car charging needs" not in caveats:
        print("  ERROR: the car-overflow warning should be carried as a caveat, got {}".format(results["caveats"]))
        failed = True
    logged = " ".join(predictor.log.lines)
    if "car charging needs" not in logged:
        print("  ERROR: the car-overflow warning should also be logged, got {}".format(predictor.log.lines))
        failed = True
    if logged.count("car charging needs") != 1:
        print("  ERROR: the car-overflow warning must be emitted exactly once per run, not once per sampled day, got {} occurrences".format(logged.count("car charging needs")))
        failed = True

    print("Test: the single-tariff path closes its progress bar with a terminal (total, total, 'Complete') event")
    if not progress_events or progress_events[-1][0] != progress_events[-1][1] or progress_events[-1][2] != "Complete":
        print("  ERROR: expected a final (total, total, 'Complete') progress event, got {}".format(progress_events[-1] if progress_events else None))
        failed = True
    if any(total != 1 for _, total, _ in progress_events):
        print("  ERROR: a one-month single-tariff run should report total=1 throughout, got {}".format(progress_events))
        failed = True

    return failed


def test_annual_run_fast_mode(my_predbat):
    """run()'s fast-mode body: the interpolation path, the abandoned-fast-mode fallback and the
    variability check that declines fast mode on a volatile tariff.

    Three runs over the same stubs, differing only in what the stub tariff serves: empty
    rates (stable, so fast mode proceeds and the eight non-anchor months are interpolated
    from the four anchors), and day-of-month-scaled rates (volatile, so the variability
    check declines fast mode and the run becomes a full twelve-month run).
    """
    failed = False

    print("Test: a stable tariff interpolates the eight non-anchor months from the four anchors")
    config = base_config()
    config["annual"]["fast_mode"] = True
    predictor = AnnualPredictor(config, log=_LogCollector())
    progress_events = []

    def progress(completed, total, message):
        """Record the run's progress events."""
        progress_events.append((completed, total, message))

    with _stubbed_engine():
        results = asyncio.run(predictor.run(progress=progress))

    annual_block = results["annual"]
    if annual_block["fast_mode"] is not True:
        print("  ERROR: a stable tariff should keep fast mode on, got {}".format(annual_block["fast_mode"]))
        failed = True
    if annual_block["months_interpolated"] != 8:
        print("  ERROR: expected 8 interpolated months, got {}".format(annual_block["months_interpolated"]))
        failed = True
    if annual_block["months_included"] != 12:
        print("  ERROR: the interpolated months should complete the year to 12 included, got {}".format(annual_block["months_included"]))
        failed = True
    if len(results["months"]) != 12:
        print("  ERROR: expected 12 month rows, got {}".format(len(results["months"])))
        failed = True
    months_on_record = [entry["month"] for entry in results["months"]]
    if months_on_record != sorted(months_on_record):
        print("  ERROR: the month rows should be sorted after interpolation, got {}".format(months_on_record))
        failed = True
    interpolated_rows = [entry for entry in results["months"] if entry["status"] == "interpolated"]
    if len(interpolated_rows) != 8:
        print("  ERROR: expected 8 rows carrying status 'interpolated', got {}".format(len(interpolated_rows)))
        failed = True
    for entry in interpolated_rows:
        if entry.get("standing_charge_p") is None:
            print("  ERROR: an interpolated month should carry its standing charge, got {}".format(entry))
            failed = True
            break
        if entry["scenarios"]["with_predbat"].get("export_credit_p_estimate") is None:
            print("  ERROR: an interpolated month should carry an export credit estimate, got {}".format(entry["scenarios"]["with_predbat"]))
            failed = True
            break
    caveats = " ".join(results["caveats"])
    if "only Mar, Jun, Sep, Dec were planned" not in caveats:
        print("  ERROR: the fast-mode caveat should name the four anchor months, got {}".format(results["caveats"]))
        failed = True
    if not progress_events or progress_events[-1] != (5, 5, "Complete"):
        print("  ERROR: the interpolation run should close at (5, 5, 'Complete'), got {}".format(progress_events[-1] if progress_events else None))
        failed = True
    interpolating_events = [event for event in progress_events if "Interpolating" in event[2]]
    if len(interpolating_events) != 1 or interpolating_events[0][2] != "Interpolating 8 month(s)":
        print("  ERROR: expected one 'Interpolating 8 month(s)' progress event, got {}".format(interpolating_events))
        failed = True

    print("Test: fewer than two usable anchor months abandons fast mode and plans all twelve instead")

    # The anchor months sample no usable weather days, so each becomes an "unavailable" row;
    # with zero usable anchors the interpolation cannot proceed and run() falls back to a
    # full run over every month it was asked about.
    def empty_anchor_samples(weather, year_arg, month, samples_per_month, has_solar=True, sampling="percentile"):
        """Return no samples for the anchor months, one for every other month."""
        if month in ANCHOR_MONTHS:
            return []
        return [(date(year_arg, month, 15), 1.0)]

    predictor = AnnualPredictor(base_config(fast_mode=True), log=_LogCollector())
    with _stubbed_engine(select_samples=empty_anchor_samples):
        results = asyncio.run(predictor.run())

    annual_block = results["annual"]
    if annual_block["fast_mode"] is not False:
        print("  ERROR: an abandoned fast-mode run should report fast_mode False, got {}".format(annual_block["fast_mode"]))
        failed = True
    if annual_block["months_interpolated"] != 0:
        print("  ERROR: an abandoned fast-mode run interpolates nothing, got {}".format(annual_block["months_interpolated"]))
        failed = True
    if annual_block["months_included"] != 8:
        print("  ERROR: the abandoned run should include the eight planned months, got {}".format(annual_block["months_included"]))
        failed = True
    if annual_block["months_excluded"] != sorted(ANCHOR_MONTHS):
        print("  ERROR: the abandoned run should exclude exactly the anchor months, got {}".format(annual_block["months_excluded"]))
        failed = True
    caveats = " ".join(results["caveats"])
    if "Fast mode was abandoned" not in caveats:
        print("  ERROR: the abandonment should be reported as a caveat, got {}".format(results["caveats"]))
        failed = True

    print("Test: a tariff whose daily prices move too much declines fast mode before any planning")
    predictor = AnnualPredictor(base_config(fast_mode=True), log=_LogCollector())
    with _stubbed_engine(tariff=_VolatileStubTariff):
        results = asyncio.run(predictor.run())

    annual_block = results["annual"]
    if annual_block["fast_mode"] is not False:
        print("  ERROR: a volatile tariff should become a full run, got fast_mode {}".format(annual_block["fast_mode"]))
        failed = True
    if annual_block["months_included"] != 12:
        print("  ERROR: the declined fast-mode run should plan all twelve months, got {}".format(annual_block["months_included"]))
        failed = True
    caveats = " ".join(results["caveats"])
    if "move too much" not in caveats or "full run" not in caveats:
        print("  ERROR: the variability decline should be reported as a caveat, got {}".format(results["caveats"]))
        failed = True
    logged = " ".join(predictor.log.lines)
    if "move too much" not in logged:
        print("  ERROR: the variability decline should also be logged, got {}".format(predictor.log.lines))
        failed = True

    return failed


def test_annual_run_weather(my_predbat):
    """run()'s solar-weather caveats and postcode resolution.

    The weather caveats only fire for a run with a solar array, and the postcode branch of
    _resolve_location only fires for a postcode location, so this test covers both shapes:
    an archive that did not cover the year, one that covered it but fell back on some months,
    and a postcode that resolves (or fails to).
    """
    failed = False

    print("Test: an archive that did not cover the year warns that savings are likely overstated")
    config = base_config(solar=[{"kwp": 5.6}], months=[6])
    predictor = AnnualPredictor(config, log=_LogCollector())
    with _stubbed_engine(weather_client=_StubWeatherClient):
        results = asyncio.run(predictor.run())
    caveats = " ".join(results["caveats"])
    if "did not cover" not in caveats or "overstated" not in caveats:
        print("  ERROR: an uncovered year should warn that savings are likely overstated, got {}".format(results["caveats"]))
        failed = True
    if "systematic model bias" not in caveats:
        print("  ERROR: a solar run should carry the forecast-gap caveat, got {}".format(results["caveats"]))
        failed = True
    if results["annual"]["months_included"] != 1:
        print("  ERROR: the run should still plan its one month, got {}".format(results["annual"]["months_included"]))
        failed = True

    print("Test: an archive that covered the year but fell back on some months warns about the P10 derate")
    config = base_config(solar=[{"kwp": 5.6}], months=[6])
    predictor = AnnualPredictor(config, log=_LogCollector())
    with _stubbed_engine(weather_client=_CoveredStubWeatherClient):
        results = asyncio.run(predictor.run())
    caveats = " ".join(results["caveats"])
    if "Months [6] had too few forecast/actual day pairs" not in caveats:
        print("  ERROR: the P10 fallback caveat should name the affected month, got {}".format(results["caveats"]))
        failed = True
    if "did not cover" in caveats:
        print("  ERROR: a covered year must not also claim the archive missed it, got {}".format(results["caveats"]))
        failed = True

    print("Test: a postcode location is resolved through resolve_postcode")
    config = base_config(location={"postcode": "AB1 2CD"})
    predictor = AnnualPredictor(config)

    async def resolve_ok(postcode, fetch_json, log):
        """Resolve the postcode to fixed coordinates."""
        return 51.5, -0.1

    with _stubbed_engine(postcode=resolve_ok):
        resolved = asyncio.run(predictor._resolve_location(None))
    if resolved != (51.5, -0.1):
        print("  ERROR: the resolved coordinates should come back unchanged, got {}".format(resolved))
        failed = True

    print("Test: a postcode that cannot be resolved fails the run with an actionable error")
    config = base_config(location={"postcode": "NOT A POSTCODE"})
    predictor = AnnualPredictor(config)

    async def resolve_fail(postcode, fetch_json, log):
        """Report the postcode as unresolvable."""
        return None

    with _stubbed_engine(postcode=resolve_fail):
        try:
            asyncio.run(predictor._resolve_location(None))
            print("  ERROR: an unresolvable postcode should raise AnnualConfigError")
            failed = True
        except AnnualConfigError as error:
            if "could not be resolved" not in str(error):
                print("  ERROR: the postcode failure should say it could not be resolved, got '{}'".format(error))
                failed = True

    return failed


def test_annual_run_day_failures(my_predbat):
    """_plan_one_month's per-day failure handling: a failed sampled day is logged, excluded and
    compensated for by the survivors being reweighted; a month whose every day fails is reported
    unavailable; and a debug run captures each surviving day's plans.

    June samples two days and loses the first to a simulated planning failure (degraded month,
    survivors reweighted to represent the whole month); July samples one day and loses it (the
    month is unavailable, with the failed day named).
    """
    failed = False

    year = AnnualPredictor(base_config(months=[6, 7])).config["year"]

    def month_aware_samples(weather, year_arg, month, samples_per_month, has_solar=True, sampling="percentile"):
        """Return the sample days each month's failure scenario needs."""
        if month == 6:
            return [(date(year_arg, 6, 10), 1.0), (date(year_arg, 6, 20), 1.0)]
        return [(date(year_arg, month, 10), 1.0)]

    def failing_run_day(predbat, config, weather, tariff, load_source, day, midnight_utc, plans=None, baseline_tariff=None):
        """Fail every day-of-month-10 sample; capture a plan for each day that survives."""
        if day.day == 10:
            raise RuntimeError("simulated planning failure")
        if plans is not None:
            plans.append({"leg": "single", "scenarios": {}})
        return {key: {field: 0.0 for field in SCENARIO_FIELDS} for key in SCENARIO_KEYS}

    config = base_config(months=[6, 7], debug=True)
    predictor = AnnualPredictor(config, log=_LogCollector())
    with _stubbed_engine(select_samples=month_aware_samples, run_day=failing_run_day):
        results = asyncio.run(predictor.run())

    june_row = next(entry for entry in results["months"] if entry["month"] == 6)
    july_row = next(entry for entry in results["months"] if entry["month"] == 7)

    print("Test: a month that lost one sampled day is degraded, not failed, and names the day")
    if june_row["status"] != "degraded":
        print("  ERROR: June should be degraded after losing one sampled day, got {}".format(june_row["status"]))
        failed = True
    if june_row["failed_days"] != ["{}-06-10".format(year)]:
        print("  ERROR: June should name its failed day, got {}".format(june_row["failed_days"]))
        failed = True
    if june_row["sampled_days"] != ["{}-06-20".format(year)]:
        print("  ERROR: June should carry only the surviving sample day, got {}".format(june_row["sampled_days"]))
        failed = True

    print("Test: the degraded month is included rather than excluded, and the dead month is excluded")
    if results["annual"]["months_included"] != 1 or results["annual"]["months_excluded"] != [7]:
        print("  ERROR: the degraded June should be included and the dead July excluded, got {} / {}".format(results["annual"]["months_included"], results["annual"]["months_excluded"]))
        failed = True

    print("Test: a month whose every sampled day fails is unavailable, naming the failed days")
    if july_row["status"] != "unavailable" or july_row["reason"] != "every sampled day failed to plan":
        print("  ERROR: July should be unavailable with the every-day-failed reason, got {}".format(july_row))
        failed = True
    if july_row["failed_days"] != ["{}-07-10".format(year)]:
        print("  ERROR: July should name its failed day, got {}".format(july_row["failed_days"]))
        failed = True

    print("Test: each failed sampled day is logged once, with the exception type")
    logged = " ".join(predictor.log.lines)
    if logged.count("failed to plan/cost") != 2:
        print("  ERROR: expected two failure warnings (June and July), got {}".format(predictor.log.lines))
        failed = True
    if "RuntimeError" not in logged or "simulated planning failure" not in logged:
        print("  ERROR: the failure warning should carry the exception type and message, got {}".format(predictor.log.lines))
        failed = True

    print("Test: a debug run captures each surviving day's plans on the month row")
    if june_row.get("plans") != [{"leg": "single", "scenarios": {}, "day": "{}-06-20".format(year)}]:
        print("  ERROR: June's row should carry the surviving day's captured plan, got {}".format(june_row.get("plans")))
        failed = True
    if "plans" in july_row:
        print("  ERROR: an unavailable month should carry no plans, got {}".format(july_row.get("plans")))
        failed = True

    return failed


def test_annual_run_day_plans(my_predbat):
    """run_day()'s plans capture: a no-car day appends one "single" leg; a car day appends the
    "with_car" then "without_car" pair, in that order, each leg planned at its own car energy.

    _run_scenarios is stubbed so the capture contract (leg names, leg order, and the car
    energy each leg was asked to plan) is pinned without the real planning engine.
    """
    failed = False

    seen_car_kwh = []
    fake_payload = {"with_predbat": {"cost_p": 0.0}}

    def fake_run_scenarios(predbat, config, weather, tariff, load_source, day, midnight_utc, car_kwh=0.0, car_rate_kw=0.0, plans=None, baseline_tariff=None):
        """Record the car energy this leg was asked to plan and fill the plans dict it was handed."""
        seen_car_kwh.append(car_kwh)
        if plans is not None:
            plans.update(fake_payload)
        return {key: {field: 0.0 for field in SCENARIO_FIELDS} for key in SCENARIO_KEYS}

    original = annual._run_scenarios
    annual._run_scenarios = fake_run_scenarios
    try:
        print("Test: a no-car day captures exactly one 'single' leg")
        config = base_config()
        plans = []
        annual.run_day(None, config["annual"], None, None, None, date(2025, 6, 15), None, plans=plans)
        if len(plans) != 1 or plans[0]["leg"] != "single":
            print("  ERROR: a no-car day should capture one 'single' leg, got {}".format(plans))
            failed = True
        elif plans[0]["scenarios"] != fake_payload:
            print("  ERROR: the leg entry should carry the scenarios the engine returned, got {}".format(plans[0]))
            failed = True
        if seen_car_kwh != [0.0]:
            print("  ERROR: the no-car leg should be planned at zero car energy, got {}".format(seen_car_kwh))
            failed = True

        print("Test: a car day captures the 'with_car' then 'without_car' pair, each at its own energy")
        seen_car_kwh.clear()
        config = base_config()
        config["annual"]["load"] = {"annual_kwh": 0, "car_charging_kwh": 8000, "car_rate_kw": 3.0}
        plans = []
        annual.run_day(None, config["annual"], None, None, None, date(2025, 6, 15), None, plans=plans)
        if [entry["leg"] for entry in plans] != ["with_car", "without_car"]:
            print("  ERROR: a car day should capture the with_car/without_car pair in order, got {}".format(plans))
            failed = True
        expected_session = 8000 / 52.0 / 7
        if len(seen_car_kwh) != 2 or abs(seen_car_kwh[0] - expected_session) > 1e-9 or seen_car_kwh[1] != 0.0:
            print("  ERROR: the legs should be planned at one session ({:.4f} kWh) then zero, got {}".format(expected_session, seen_car_kwh))
            failed = True
    finally:
        annual._run_scenarios = original

    return failed


def test_annual_run_load_source(my_predbat):
    """AnnualPredictor._build_load_source: the synthetic fallback for a manual annual_kwh, the
    Octopus consumption profile for an octopus load block, and the hard failure when an
    Octopus download cannot be completed.
    """
    failed = False

    print("Test: a manual annual_kwh load builds the synthetic profile")
    predictor = AnnualPredictor(base_config())
    source = asyncio.run(predictor._build_load_source())
    if type(source).__name__ != "SyntheticLoadProfile":
        print("  ERROR: a manual load should build a SyntheticLoadProfile, got {}".format(type(source).__name__))
        failed = True

    print("Test: an octopus load block builds the Octopus consumption profile")
    config = base_config()
    config["annual"]["load"] = {"octopus": {"api_key": "sk_test", "account_id": "A-TEST"}}
    predictor = AnnualPredictor(config)
    built = []

    class _StubOctopusSource:
        """An OctopusConsumptionLoadProfile stand-in whose fetch() can be told to fail."""

        def __init__(self, api_key=None, account_id=None, log=None, storage=None, fallback=None):
            """Remember the constructor arguments so the test can prove they were passed."""
            built.append({"api_key": api_key, "account_id": account_id, "fallback": fallback})

        async def fetch(self, year):
            """Report the download as complete."""
            return True

    original = annual.OctopusConsumptionLoadProfile
    annual.OctopusConsumptionLoadProfile = _StubOctopusSource
    try:
        source = asyncio.run(predictor._build_load_source())
    finally:
        annual.OctopusConsumptionLoadProfile = original
    if not isinstance(source, _StubOctopusSource):
        print("  ERROR: an octopus load should build the Octopus consumption profile, got {}".format(type(source).__name__))
        failed = True
    if len(built) != 1 or built[0]["api_key"] != "sk_test" or built[0]["account_id"] != "A-TEST":
        print("  ERROR: the Octopus profile should carry the configured credentials, got {}".format(built))
        failed = True
    if built[0]["fallback"] is None:
        print("  ERROR: the Octopus profile should be backed by a synthetic fallback profile")
        failed = True

    print("Test: an Octopus download that fails outright raises rather than substituting the synthetic profile")

    class _FailingOctopusSource:
        """An OctopusConsumptionLoadProfile stand-in whose fetch() always fails."""

        def __init__(self, api_key=None, account_id=None, log=None, storage=None, fallback=None):
            """Accept the constructor arguments and ignore them."""

        async def fetch(self, year):
            """Report the download as failed."""
            return False

    original = annual.OctopusConsumptionLoadProfile
    annual.OctopusConsumptionLoadProfile = _FailingOctopusSource
    try:
        asyncio.run(predictor._build_load_source())
        print("  ERROR: a failed Octopus download should raise AnnualConfigError")
        failed = True
    except AnnualConfigError as error:
        if "could not be downloaded" not in str(error):
            print("  ERROR: the failure should say the data could not be downloaded, got '{}'".format(error))
            failed = True
    finally:
        annual.OctopusConsumptionLoadProfile = original

    return failed
