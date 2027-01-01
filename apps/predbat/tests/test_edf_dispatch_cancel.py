"""Regression tests for EDF dispatch cancellation against the supplied tariff."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import prediction_kernel
from car_cancel import CancelSlot, build_car_cancel_table, step_reverted
from const import PV_SCENARIO_NOMINAL
from prediction import Prediction
from tests.test_car_cancel import HORIZON, LOAD_KW, PEAK, _assert_close, _car, _engine_scenario
from tests.test_kernel_parity import make_step_data
from tests.test_kraken import make_kraken_api
from tests.test_octopus_feed_withdrawn import _dispatch


def run_edf_dispatch_cancel_tests(my_predbat):
    """Verify source matching, merged windows, withdrawal and Python/native signed-rate parity."""
    bat = my_predbat
    kraken = make_kraken_api()
    device = "device-1"
    kraken.intelligent_devices = {device: {}}
    import_entity = kraken.get_entity_name("sensor", "import_rates")
    slot_entity = kraken.dispatch_sensor_id(device)
    with (
        _engine_scenario(bat),
        patch.multiple(bat, components=SimpleNamespace(get_component=lambda name: kraken if name == "kraken" else None)),
        patch.dict(bat.args, {"octopus_intelligent_slot": [slot_entity]}),
    ):
        assert bat.is_native_edf_dispatch_tariff(import_entity)
        assert not bat.is_native_edf_dispatch_tariff("sensor.other_import")
        with patch.dict(bat.args, {"octopus_intelligent_planned_slot": [slot_entity]}):
            assert bat.is_native_edf_dispatch_tariff(import_entity)
        with patch.dict(bat.args, {"octopus_intelligent_slot": [{"invalid": True}]}):
            assert not bat.is_native_edf_dispatch_tariff(import_entity)
        with patch.dict(bat.args, {"octopus_intelligent_slot": ["binary_sensor.some_other_car"]}):
            assert not bat.is_native_edf_dispatch_tariff(import_entity)
        with patch.dict(bat.args, {"octopus_intelligent_planned_slot": ["binary_sensor.some_other_car"]}):
            assert not bat.is_native_edf_dispatch_tariff(import_entity)

    # An extra dispatch overlaps a supplied 00:00–06:00 tariff. Its two extra half hours have
    # different underlying prices, including a negative shoulder above the discount.
    firm_start, firm_end = 1440, 1800
    extra_start = firm_start - 60
    dispatch_price = -5.0
    base = dict.fromkeys(range(36 * 60), PEAK)
    base.update(dict.fromkeys(range(extra_start, extra_start + 30), 23.4))
    base.update(dict.fromkeys(range(extra_start + 30, firm_start), -2.3))
    base.update(dict.fromkeys(range(firm_start, firm_end), dispatch_price))
    with (
        _engine_scenario(bat),
        patch.multiple(
            bat,
            midnight_utc=datetime(2026, 12, 13, tzinfo=timezone.utc),
            edf_dispatch_base_rates=base,
            rate_min_base=dispatch_price,
            rate_import_replicated={},
            octopus_intelligent_consider_full=True,
            dynamic_load_car_effective={},
            octopus_surplus=set(),
            predict_soc={},
        ),
        patch.dict(bat.args, {"octopus_slot_low_rate": True, "octopus_slot_max": 48}),
    ):
        window_end = firm_start + 30
        slots = [_dispatch(bat, extra_start, window_end)]
        with patch.multiple(bat, octopus_slots=[slots]):
            bat.car_charging_slots = [[_car(extra_start, window_end)]]
            bat.octopus_surplus = bat.octopus_surplus_minutes()
            bat.rate_import = bat.rate_add_io_slots(0, base.copy(), slots)
            assert set(bat.io_adjusted) == set(range(extra_start, firm_start))
            assert bat.rate_import[firm_start] == dispatch_price

            _, windows = bat.discard_unused_charge_slots(
                [10.0, 10.0],
                [{"start": extra_start, "end": firm_start, "average": dispatch_price}, {"start": firm_start, "end": firm_end, "average": dispatch_price}],
                reserve=0,
            )
            assert [(w["start"], w["end"]) for w in windows] == [(extra_start, firm_end)]

            model = bat.car_charging_slots
            candidate = [CancelSlot(0, 0, extra_start, window_end, True)]
            table = build_car_cancel_table(bat, model, candidate, threshold=0)
            for minute, price in ((extra_start, 23.4), (firm_start - 5, -2.3)):
                step = (minute - bat.minutes_now) // 5
                assert step_reverted(table, step, 1)
                assert not step_reverted(table, step, 0)
                assert table.revert_rate[step] == price
            assert not step_reverted(table, (firm_start - bat.minutes_now) // 5, 1)

            pv, pv10, load, load10 = make_step_data(bat, pv_kw=0.0, load_kw=LOAD_KW)
            expected = LOAD_KW * sum(base[minute] * 5 / 60 for minute in range(bat.minutes_now, bat.minutes_now + HORIZON, 5))
            for native in (False, True):
                bat.prediction_kernel_enable = native
                pred = Prediction(bat, pv, pv10, load, load10, car_charging_slots=model, car_cancel=table)
                if native and not pred.kernel_handle:
                    print("EDF dispatch cancellation: kernel unavailable, tested Python")
                    continue
                result = pred.run_prediction([], [], [], [], PV_SCENARIO_NOMINAL, HORIZON)
                _assert_close("signed EDF tariff cost", result[0], expected)
                if native:
                    job = prediction_kernel.BatchJob([], [], [], [], PV_SCENARIO_NOMINAL, HORIZON, 5)
                    batch = prediction_kernel.run_prediction_kernel_batch(pred, [job, job], 2)
                    assert batch and len(batch) == 2
                    for entry in batch:
                        _assert_close("signed EDF tariff batch cost", entry[0][0], expected)

            with patch.object(bat, "rate_import_replicated", {extra_start: "manual"}):
                overridden = build_car_cancel_table(bat, model, candidate, threshold=0)
                assert not step_reverted(overridden, (extra_start - bat.minutes_now) // 5, 1)

            # A car that has reached its target no longer needs the later dispatch. The live
            # overlay leaves both shoulder prices and the firm tariff alone.
            bat.car_charging_slots = [[_car(extra_start - 30, extra_start)]]
            bat.octopus_surplus = bat.octopus_surplus_minutes()
            assert firm_start - 5 in bat.octopus_surplus
            bat.io_adjusted = {}
            assert bat.rate_add_io_slots(0, base.copy(), slots) == base
            assert not bat.io_adjusted
        assert bat.rate_add_io_slots(0, base.copy(), []) == base
    check_edf_edges(bat)
    print("EDF dispatch cancellation and firm tariff checks passed")
    return False


def check_edf_edges(bat):
    """Exercise tariff capture through the Kraken sensor path and the plan's real cancellation gates."""
    from zoneinfo import ZoneInfo

    from tests.test_car_cancel import _set_switch

    kraken = make_kraken_api()
    kraken.intelligent_devices = {"ev": {}, "ev2": {}}
    sensors = [kraken.get_entity_name("binary_sensor", "intelligent_dispatch_" + name) for name in kraken.intelligent_devices]
    entity = kraken.get_entity_name("sensor", "import_rates")
    args = {"metric_octopus_import": entity, "octopus_intelligent_slot": sensors, "octopus_slot_low_rate": True, "octopus_slot_max": 48, "intelligent_dispatch_billing": "auto"}
    with (
        _engine_scenario(bat, num_cars=2, billing="auto"),
        patch.multiple(
            bat,
            create=True,
            args={**bat.args, **args},
            components=SimpleNamespace(get_component=lambda name: kraken if name == "kraken" else None),
            midnight_utc=datetime(2026, 12, 13, tzinfo=timezone.utc),
            edf_dispatch_base_rates=None,
            rate_min_base=-5.0,
            rate_import_replicated={},
            dynamic_load_car_effective={},
            octopus_surplus=set(),
            octopus_slots=[[], []],
            load_scaling_dynamic={},
            load_scaling_free=1.0,
            load_scaling_saving=1.0,
            plan_valid=True,
            plan_replace_forced=False,
            charge_window_best=[{"start": 1410, "end": 1800}],
            charge_limit_best=[8],
            io_dispatch_minutes_prev=None,
        ),
    ):
        bat.forecast_minutes = 2880
        tariff = dict.fromkeys(range(2880), PEAK)
        tariff.update({1380: 0.0, 1385: -1.0, 1390: -5.0, 1395: -6.0, 1410: 22.3, 1440: -5.0})
        with patch.object(bat, "fetch_octopus_rates", return_value=tariff.copy()) as fetch:
            rates = bat.fetch_import_rates()
            fetch.assert_called_once()
        bat.octopus_slots = [[_dispatch(bat, 1320, 1470)], [_dispatch(bat, 1410, 1440)]]
        bat.car_charging_slots = [[_car(1320, 1470)], [_car(1410, 1440)]]
        bat.rate_import = bat.rate_add_io_slots(0, rates, bat.octopus_slots[0])
        assert bat.edf_dispatch_base_rates[1410] == 22.3 and bat.rate_import[1410] == -5
        assert all(m not in bat.io_adjusted and bat.rate_import[m] == tariff[m] for m in (1390, 1395, 1440))

        def table():
            return build_car_cancel_table(bat, bat.car_charging_slots, bat.car_cancel_slots(threshold=0), threshold=0)

        def step(minute):
            return (minute - bat.minutes_now) // 5

        # Free and saving sessions share the protective saving marker set at fetch.
        bat.rate_import.update(dict.fromkeys(range(1320, 1330), 6.66))
        bat.load_free_slot([dict(_dispatch(bat, 1320, 1330), rate=0)], bat.rate_import, rate_replicate=bat.rate_import_replicated)
        bat.load_saving_slot([dict(_dispatch(bat, 1330, 1340), state=False, rate=10)], bat.rate_import, rate_replicate=bat.rate_import_replicated)
        assert bat.rate_import[1320] == 0 and bat.rate_import[1330] == 5
        bat.rate_import_saving_minutes = {m for m, tag in bat.rate_import_replicated.items() if tag == "saving"}
        bat.rate_import_replicated.update({1340: "manual", 1345: "user"})
        overrides = [{"start": "22:30:00", "end": "22:35:00", "rate": 8.0}, {"start": "22:30:00", "end": "22:40:00", "rate_increment": 1.0}]
        bat.rate_import = bat.basic_rates(overrides, "rates_import_override", bat.rate_import, bat.rate_import_replicated)
        bat.apply_edf_dispatch_increments(bat.rate_import, overrides)
        assert bat.rate_import[1350] == bat.edf_dispatch_base_rates[1350] == 9.0
        assert bat.rate_import[1355] == -4 and table().revert_rate[step(1355)] == PEAK + 1
        with patch.object(bat, "edf_dispatch_base_rates", {1360: float("nan"), 1365: float("inf"), 1370: "bad", 1375: True}):
            missing = table()
            assert all(not step_reverted(missing, step(m), 3) for m in (1355, 1360, 1365, 1370, 1375))
        for low_power in (False, True):
            bat.set_charge_low_power = low_power
            both = table()
            assert all(not step_reverted(both, step(m), 3) for m in (1320, 1330, 1340, 1345, 1350, 1390, 1395, 1440))
            for minute in (1380, 1385, 1410):
                assert step_reverted(both, step(minute), 3) and both.revert_rate[step(minute)] == tariff[minute]
            assert not any(step_reverted(both, step(1410), mask) for mask in (0, 1, 2))
        with patch.object(bat, "car_charging_guest", {1: True}):
            trusted = table()
            assert step_reverted(trusted, step(1380), 1) and not step_reverted(trusted, step(1410), 1)
        with patch.dict(bat.args, {"intelligent_dispatch_billing": "window"}):
            assert not step_reverted(table(), step(1410), 3)
        _set_switch(bat, False)
        assert table() is None

        # Withdrawal inside the old 23:30 IOG exclusion must invalidate this EDF incumbent.
        assert not bat.io_dispatch_withdrawn_update()
        bat.io_adjusted = {}
        bat.rate_import = tariff.copy()
        assert bat.io_dispatch_withdrawn_update() and bat.plan_replace_forced

        # No forced replacement if another tariff covers the withdrawn minute at the same price.
        bat.plan_replace_forced = False
        bat.io_dispatch_minutes_prev = (bat.midnight_utc, {1410}, {1410: 22.3})
        assert not bat.io_dispatch_withdrawn_update() and not bat.plan_replace_forced

        # Midnight rebasing across both UK clock changes uses elapsed UTC minutes.
        london = ZoneInfo("Europe/London")
        for month, day, elapsed in ((3, 29, 1380), (10, 25, 1500)):
            previous = datetime(2026, month, day, tzinfo=london).astimezone(timezone.utc)
            bat.midnight_utc = datetime(2026, month, day + 1, tzinfo=london).astimezone(timezone.utc)
            bat.plan_replace_forced = False
            bat.io_dispatch_minutes_prev = (previous, {elapsed + 1410}, {elapsed + 1410: -5.0})
            bat.charge_window_best = [{"start": 1410, "end": 1440}]
            assert bat.io_dispatch_withdrawn_update() and bat.plan_replace_forced
