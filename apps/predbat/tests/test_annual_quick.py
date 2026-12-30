# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt: on

"""Fast, quick-suite tests for annual.py paths the slow integration test monopolises.

Nearly everything here is stub-driven in the style of test_annual_run: the PredBat instance,
tariff, weather and the heavy module helpers are stand-ins, which pins the per-day injection,
scenario orchestration, billing and car-planning guards that otherwise only a full annual
integration run reaches. The exception is _test_unpaid_export(), which plans two sampled days
on a real headless PredBat, as only the real engine shows what a day is billed.
"""

import contextlib
import tempfile
from datetime import date, datetime, timezone
from types import SimpleNamespace

import annual
from annual import DAY_MINUTES, PLAN_MINUTES, START_SOC_KWH
from annual_load import SyntheticLoadProfile
from tests.test_annual_integration import StubWeather, make_config


@contextlib.contextmanager
def _patch(module_attributes):
    """Swap annual module attributes for stubs, restoring every original afterwards."""
    originals = {name: getattr(annual, name) for name in module_attributes}
    try:
        for name, replacement in module_attributes.items():
            setattr(annual, name, replacement)
        yield
    finally:
        for name, original in originals.items():
            setattr(annual, name, original)


class _RecordingPredbat:
    """A PredBat stand-in recording the calls build_step_data and _billed_result make."""

    def __init__(self):
        """Initialise the recorded calls and the attributes the functions read."""
        self.step_calls = []
        self.load_minutes = {0: 1.0}
        self.minutes_now = 0
        self.load_forecast = {0: 1.0}
        self.soc_max = 10.0
        self.combine_charge_slots = False
        self.charge_limit_best = []
        self.charge_window_best = []
        self.export_window_best = []
        self.export_limits_best = []

    def step_data_history(self, *args, **kwargs):
        """Record the call and return a distinct step array per call position."""
        self.step_calls.append((args, kwargs))
        return {0: 1.0, 5: 2.0}


class _StubTariff:
    """A tariff returning fixed import/export rate series."""

    def __init__(self, import_rate=10.0, export_rate=5.0):
        """Remember the flat rates to hand back."""
        self.import_rate = import_rate
        self.export_rate = export_rate

    def rates_for(self, midnight_utc, minutes):
        """Return flat rate series of the requested length."""
        return {minute: self.import_rate for minute in range(minutes)}, {minute: self.export_rate for minute in range(minutes)}


def test_annual_quick(my_predbat=None):
    """Run every fast annual.py sub-test and fail the suite if any of them fails."""
    sub_tests = [
        ("build_step_data", _test_build_step_data, "build_step_data forwards load/PV/PV10 calls correctly"),
        ("baseline_charge_window", _test_baseline_charge_window, "_baseline_charge_window guards and rate_scan_window plumbing"),
        ("billed_result", _test_billed_result, "_billed_result bills run_prediction through compute_metric"),
        ("prepare_sample", _test_prepare_sample, "prepare_sample injects per-day state with and without a car"),
        ("plan_smart_car", _test_plan_smart_car, "_plan_smart_car configures the car and warns on a shortfall"),
        ("settle_day", _test_settle_day, "_settle_day repeats a day until it finishes where it started"),
        ("unpaid_export", _test_unpaid_export, "a real sampled day with unpaid export is never billed below zero"),
        ("run_scenarios", _test_run_scenarios, "_run_scenarios runs all four scenarios, car leg and baseline tariff swap"),
    ]

    failed_tests = []
    passed_count = 0
    for name, test_func, description in sub_tests:
        print("  Running {}: {}...".format(name, description), end=" ")
        try:
            test_func()
            print("PASS")
            passed_count += 1
        except Exception as e:
            import traceback

            print("FAIL: {}".format(e))
            traceback.print_exc()
            failed_tests.append((name, str(e)))

    print("Annual quick tests: {}/{} passed".format(passed_count, len(sub_tests)))
    if failed_tests:
        print("Failed tests:")
        for name, error in failed_tests:
            print("  - {}: {}".format(name, error))
        assert False, "annual_quick: {} tests failed".format(len(failed_tests))


def _test_build_step_data():
    """build_step_data makes one load call and two forward PV calls, in order."""
    predbat = _RecordingPredbat()
    pv_minute = {0: 1.0}
    pv_minute10 = {0: 2.0}

    load_step, pv_step, pv10_step = annual.build_step_data(predbat, pv_minute, pv_minute10)

    assert load_step == {0: 1.0, 5: 2.0} and pv_step == load_step and pv10_step == load_step
    assert len(predbat.step_calls) == 3
    load_args, load_kwargs = predbat.step_calls[0]
    assert load_args[0] is predbat.load_minutes and load_args[1] == 0
    assert load_kwargs["forward"] is False and load_kwargs["type_load"] is True and load_kwargs["load_forecast"] is predbat.load_forecast
    assert predbat.step_calls[1][0][0] is pv_minute and predbat.step_calls[1][1]["forward"] is True and "flip" not in predbat.step_calls[1][1]
    assert predbat.step_calls[2][0][0] is pv_minute10 and predbat.step_calls[2][1]["flip"] is True


def _test_baseline_charge_window():
    """_baseline_charge_window returns [] for flat or missing rates and plumbs the scan otherwise."""
    predbat = _RecordingPredbat()
    predbat.rate_import = {}
    assert annual._baseline_charge_window(predbat) == ([], [])

    predbat.rate_import = {minute: 10.0 for minute in range(DAY_MINUTES)}
    assert annual._baseline_charge_window(predbat) == ([], [])

    seen = {}

    def fake_scan(rate_import, *args, **kwargs):
        """Record the scan call and return two windows, one past the plan horizon."""
        seen["combine"] = predbat.combine_charge_slots
        seen["kwargs"] = kwargs
        return [{"start": 0, "end": 60}, {"start": PLAN_MINUTES + 5, "end": PLAN_MINUTES + 65}], [], []

    predbat.rate_import = {minute: (5.0 if minute < 60 else 20.0) for minute in range(DAY_MINUTES)}
    predbat.rate_scan_window = fake_scan
    windows, limits = annual._baseline_charge_window(predbat)

    assert seen["combine"] is True and seen["kwargs"]["return_raw"] is True
    assert predbat.combine_charge_slots is False  # restored after the scan
    assert windows == [{"start": 0, "end": 60}] and limits == [predbat.soc_max]


def _test_billed_result():
    """_billed_result derives cost from the metric difference and sums the PV step."""
    predbat = _RecordingPredbat()
    predbat.charge_limit_best = []
    predbat.charge_window_best = []
    predbat.export_window_best = []
    predbat.export_limits_best = []
    predbat.soc_kw = 5.0
    predbat.soc_max = 10.0

    def fake_run_prediction(*args, **kwargs):
        """Return a run_prediction tuple with a known final SOC and battery cycle."""
        return (100.0, 3.0, 2.0, 1.0, None, 7.0, None, 4.0, None, 0.5, None)

    def fake_compute_metric(end_record, soc, *args):
        """Return a metric proportional to SOC plus a cost term, so the difference is checkable."""
        return soc * 10.0 + (args[1] if args else 0.0), None

    predbat.run_prediction = fake_run_prediction
    predbat.compute_metric = fake_compute_metric

    result = annual._billed_result(predbat, DAY_MINUTES, {0: 1.0, 5: 2.0, DAY_MINUTES: 99.0})

    # metric_end (7*10 + 100) minus metric_start (5*10) = 120; PV sums only minutes < end_record.
    assert result["cost_p"] == 120.0
    assert result["import_kwh"] == 5.0 and result["export_kwh"] == 1.0
    assert result["pv_generated_kwh"] == 3.0
    assert result["battery_throughput_kwh"] == 4.0
    assert result["battery_cycles"] == round(4.0 / (2 * 10.0), 4)
    assert result["final_soc_kwh"] == 7.0


def _test_settle_day():
    """_settle_day restarts each pass from the last one's finish, and gives up after max_passes."""
    predbat = SimpleNamespace(soc_max=10.0)
    starts = []

    def run_to(finish_for):
        """Return a pass that records its start and finishes where finish_for() says."""

        def run_pass():
            """Record the level this pass started from."""
            starts.append(predbat.soc_kw)
            return {"final_soc_kwh": finish_for(predbat.soc_kw), "cost_p": len(starts)}

        return run_pass

    # Gains 4 kWh a day until it tops out at 6 kWh, and is billed on the pass that starts there
    result = annual._settle_day(predbat, run_to(lambda soc: min(soc + 4.0, 6.0)), 0.0, 10)
    assert starts == [0.0, 4.0, 6.0] and result["cost_p"] == 3

    # Already settled: one pass
    starts.clear()
    annual._settle_day(predbat, run_to(lambda soc: 2.05), 2.0, 10)
    assert starts == [2.0]

    # Never settles: stops at the limit
    starts.clear()
    annual._settle_day(predbat, run_to(lambda soc: 8.0 - soc), 2.0, 4)
    assert starts == [2.0, 6.0, 2.0, 6.0]


def _test_unpaid_export():
    """Run real sampled days with unpaid export: no home can be paid for the charge its battery holds at midnight (#7002)."""
    config = make_config()
    load_source = SyntheticLoadProfile(annual_kwh=config["load"]["annual_kwh"], shape=config["load"]["shape"], year=config["year"])
    day = date(2025, 6, 15)
    midnight = datetime(2025, 6, 15, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as work_dir:
        predbat = annual.create_headless_predbat(work_dir, "Europe/London", lambda message: None)
        # Sunny enough to run the home on solar alone, then too dull to
        for peak_kw, sunny in ((4.0, True), (0.5, False)):
            result = annual.run_day(predbat, config, StubWeather(peak_kw), _StubTariff(import_rate=26.0, export_rate=0.0), load_source, day, midnight)
            for scenario in ("without_predbat", "with_predbat"):
                cost, import_kwh = result[scenario]["cost_p"], result[scenario]["import_kwh"]
                # With nothing paid for export, the bill is the import, give or take the charge a settled day may still gain
                assert abs(cost - import_kwh * 26.0) <= annual.SETTLE_TOLERANCE * config["battery"]["size_kwh"] * 26.0, "{} at {} kW peak: cost {} for {} kWh imported".format(scenario, peak_kw, cost, import_kwh)
                assert (import_kwh < 0.1) == sunny, "{} at {} kW peak imported {} kWh".format(scenario, peak_kw, import_kwh)


def _test_prepare_sample():
    """prepare_sample resets state, injects the plan window and picks num_cars from car_kwh."""
    calls = {}

    def fake_reset(predbat):
        """Record the reset call."""
        calls["reset"] = predbat

    def fake_build_load_forecast(load_source, day, days):
        """Record the load-forecast build and return a marker series."""
        calls["load_forecast"] = (load_source, day, days)
        return {"marker": True}

    def fake_apply_rates(predbat, rate_import, rate_export):
        """Record the rates installed."""
        calls["rates"] = (rate_import, rate_export)

    def fake_apply_hardware(predbat, battery, solar, export_limit_kw):
        """Record the hardware application."""
        calls["hardware"] = (battery, solar, export_limit_kw)

    stubs = {"reset_sample_state": fake_reset, "build_load_forecast": fake_build_load_forecast, "_apply_rates": fake_apply_rates, "apply_hardware": fake_apply_hardware}
    config = {"battery": {"id": "b"}, "solar": {"id": "s"}, "export_limit_kw": 3.0}
    midnight = datetime(2026, 6, 15, tzinfo=timezone.utc)
    load_source = object()

    with _patch(stubs):
        predbat = SimpleNamespace(args={})
        annual.prepare_sample(predbat, config, None, _StubTariff(), load_source, date(2026, 6, 15), midnight, 0.0)
        assert predbat.num_cars == 0
        assert predbat.args["threads"] == 0
        assert predbat.now_utc is midnight and predbat.midnight_utc is midnight and predbat.minutes_now == 0
        assert predbat.forecast_plan_hours == 48 and predbat.forecast_minutes == PLAN_MINUTES and predbat.forecast_days == 2
        assert predbat.end_record == PLAN_MINUTES
        assert predbat.load_minutes == {} and predbat.load_minutes_age == 0
        assert predbat.load_forecast == {"marker": True} and predbat.soc_kw == START_SOC_KWH
        assert calls["load_forecast"] == (load_source, date(2026, 6, 15), 2)
        assert calls["hardware"] == (config["battery"], config["solar"], 3.0)
        assert calls["rates"][0][0] == 10.0 and calls["rates"][1][0] == 5.0

        predbat_car = SimpleNamespace(args={})
        annual.prepare_sample(predbat_car, config, None, _StubTariff(), load_source, date(2026, 6, 15), midnight, 12.0)
        assert predbat_car.num_cars == 1


def _test_plan_smart_car():
    """_plan_smart_car sets the car defaults, returns the slots and warns when short."""
    logs = []

    def fake_plan_car_charging(*args):
        """Return a plan short of the requested energy."""
        return [{"kwh": 4.0}]

    predbat = SimpleNamespace(plan_car_charging=fake_plan_car_charging, low_rates={}, log=logs.append)
    slots = annual._plan_smart_car(predbat, date(2026, 6, 15), 10.0)

    assert slots == [{"kwh": 4.0}]
    assert predbat.car_charging_now == [False] and predbat.car_charging_plan_max_price == [0]
    assert len(logs) == 1 and "only fitted 4.00 of 10.00" in logs[0]

    predbat_full = SimpleNamespace(plan_car_charging=lambda *args: [{"kwh": 10.0}], low_rates={}, log=logs.append)
    assert annual._plan_smart_car(predbat_full, date(2026, 6, 15), 10.0) == [{"kwh": 10.0}]
    assert len(logs) == 1  # no warning when the plan fits the car


def _test_run_scenarios():
    """_run_scenarios drives all four scenarios, the car leg and the baseline tariff swap."""
    prepared = []
    billed = []
    planned = []
    captured = []
    hardware_calls = []
    prediction_calls = []

    class FakePrediction:
        """Stand-in for annual.Prediction recording its construction arguments."""

        def __init__(self, predbat, *args, **kwargs):
            """Record the construction."""
            prediction_calls.append((args, kwargs))

    def fake_prepare(predbat, config, weather, tariff, load_source, day, midnight_utc, car_kwh):
        """Inject a rate series and load forecast the scenarios can read."""
        prepared.append(car_kwh)
        predbat.rate_import = {minute: 10.0 for minute in range(PLAN_MINUTES)}
        predbat.load_forecast = {minute: 0.5 for minute in range(PLAN_MINUTES)}
        predbat.low_rates = {}

    def fake_build_step_data(predbat, pv_minute, pv_minute10):
        """Return the same marker step array for every PV series."""
        return {0: 1.0}, {0: 1.0}, {0: 1.0}

    def fake_billed(predbat, end_record, pv_step):
        """Record the billed scenario and return a marker result: the timer battery settles at 4 kWh, and Predbat at 6 kWh."""
        billed.append((end_record, getattr(predbat, "soc_kw", None)))
        return {"cost_p": 1.0, "final_soc_kwh": 6.0 if planned else 4.0}

    def fake_calculate_plan(predbat):
        """Return a planner recording whether it could see a previous plan, and leaving one behind as the real one does."""

        def calculate_plan(**kwargs):
            """Record plan_valid, then mark this plan as valid."""
            planned.append(predbat.plan_valid)
            predbat.plan_valid = True

        return calculate_plan

    def fake_capture(predbat, *args):
        """Record the capture and return a marker plan."""
        captured.append(args)
        return {"plan": True}

    def fake_hardware(predbat, battery, solar, export_limit_kw):
        """Record hardware application."""
        hardware_calls.append((battery, solar, export_limit_kw))

    def fake_smart_car(predbat, day, car_kwh):
        """Return one planned car slot."""
        return [{"kwh": car_kwh}]

    class FakeWeather:
        """Weather stand-in returning empty PV series."""

        def pv_minutes(self, kind, midnight_utc, minutes):
            """Return no PV for any kind."""
            return {}

        def pv_minutes_p10(self, midnight_utc, minutes, month):
            """Return no P10 PV."""
            return {}

    stubs = {
        "prepare_sample": fake_prepare,
        "build_step_data": fake_build_step_data,
        "_billed_result": fake_billed,
        "_capture_plan": fake_capture,
        "apply_hardware": fake_hardware,
        "Prediction": FakePrediction,
        "_plan_smart_car": fake_smart_car,
        "build_load_forecast": lambda load_source, day, days: {minute: 0.5 for minute in range(PLAN_MINUTES)},
        "_baseline_charge_window": lambda predbat: ([{"start": 0, "end": 60}], [predbat.soc_max]),
        "_apply_rates": lambda predbat, rate_import, rate_export: None,
    }
    config = {"solar": True, "battery": {"id": "b"}, "export_limit_kw": 3.0}
    midnight = datetime(2026, 6, 15, tzinfo=timezone.utc)
    day = date(2026, 6, 15)

    with _patch(stubs):
        # No car, no baseline tariff, plans requested.
        predbat = SimpleNamespace(rate_import={}, load_forecast={}, soc_max=10.0, plan_valid=True)
        predbat.calculate_plan = fake_calculate_plan(predbat)
        plans = {}
        results = annual._run_scenarios(predbat, config, FakeWeather(), _StubTariff(), None, day, midnight, 0.0, 7.0, plans=plans)
        assert list(results) == ["no_pvbat", "pv_only", "without_predbat", "with_predbat"]
        # The timer battery settles in two passes, then Predbat takes two more from the level it settled at
        assert [soc for _, soc in billed[2:]] == [START_SOC_KWH, 4.0, 4.0, 6.0]
        assert [kwargs["soc_kw"] for _, kwargs in prediction_calls[2:]] == [START_SOC_KWH, 4.0, 4.0, 6.0]
        assert len(billed) == 6 and len(captured) == 4 and len(prediction_calls) == 6
        # Neither pass may see an earlier plan, or calculate_plan() could keep that one instead
        assert planned == [False, False]
        assert predbat.car_charging_slots == [[]] and predbat.num_cars == 0
        assert predbat.pv_forecast_minute90 == predbat.pv_forecast_minute

        # Car leg with a distinct baseline tariff: the tariff swap runs and the car is planned.
        billed.clear()
        planned.clear()
        predbat_car = SimpleNamespace(rate_import={}, load_forecast={}, soc_max=10.0)
        predbat_car.calculate_plan = fake_calculate_plan(predbat_car)
        results = annual._run_scenarios(predbat_car, config, FakeWeather(), _StubTariff(), None, day, midnight, 12.0, 7.0, baseline_tariff=_StubTariff(import_rate=20.0))
        assert prepared[-1] == 12.0
        assert predbat_car.num_cars == 1
        assert predbat_car.car_charging_slots == [[{"kwh": 12.0}]]
        assert predbat_car.car_charging_battery_size == [max(12.0 * 2, 50.0)]
        assert predbat_car.car_charging_from_battery is True
        assert len(billed) == 6
