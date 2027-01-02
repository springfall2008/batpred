# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import math
import random
from types import SimpleNamespace

from const import PREDICT_STEP
import prediction as prediction_module
from prediction import Prediction
from tests.test_fleet_power_curves import _inverter
from userinterface import DEBUG_YAML_LOADER
from utils import derive_fleet_power_curves, fleet_charge_opens_in, fleet_charge_windows_ahead, fleet_curves_cached, parse_demand_sequence


def _valid_entries(entries, num_inverters):
    """
    Return a description of what is wrong with parsed demand sequence entries, or None when they are all usable
    """
    seen = set()
    for entry in entries:
        inverter_num = entry["inverter_num"]
        if not isinstance(inverter_num, int) or isinstance(inverter_num, bool) or not 0 <= inverter_num < num_inverters:
            return "inverter {} is not one of the {} inverters".format(inverter_num, num_inverters)
        if inverter_num in seen:
            return "inverter {} is listed twice".format(inverter_num)
        seen.add(inverter_num)
        if not isinstance(entry["sequence"], int) or isinstance(entry["sequence"], bool) or entry["sequence"] < 0:
            return "sequence {} is not a whole number from 0".format(entry["sequence"])
        weight = entry["weight"]
        if not isinstance(weight, float) or not math.isfinite(weight) or weight <= 0:
            return "weight {} is not a positive number".format(weight)
    return None


def test_fleet_config_options(my_predbat):
    """
    Test the apps.yaml fleet settings as Predbat reads them: the option and demand_discharge_sequence missing, partial, complete and
    wrong, so that a mistake in apps.yaml gives a warning and never an exception or a bad plan
    """
    failed = False
    messages = []
    saved = (my_predbat.log, my_predbat.args.get("demand_discharge_sequence", None), my_predbat.args.get("fleet_power_curves_enable", None), my_predbat.args.get("num_inverters", None))
    saved_attributes = (getattr(my_predbat, "fleet_power_curves_enable", False), getattr(my_predbat, "fleet_demand_sequence", []))
    my_predbat.log = lambda text: messages.append(text)

    def configure(sequence="unset", enable="unset", num_inverters=3):
        """Set the apps.yaml values (or remove them) and read them as Predbat does, returning the warnings"""
        for key, value in (("demand_discharge_sequence", sequence), ("fleet_power_curves_enable", enable)):
            if value == "unset":
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        my_predbat.args["num_inverters"] = num_inverters
        del messages[:]
        my_predbat.fleet_sequence_warned = ()  # each case starts as a fresh run, so its warnings are logged
        my_predbat.fetch_fleet_options()
        return [message for message in messages if message.startswith("Warn:")]

    try:
        # Nothing set: the option is off and there is no sequence, with no warning
        warnings = configure()
        if my_predbat.fleet_power_curves_enable or my_predbat.fleet_demand_sequence or warnings:
            print("ERROR: With nothing set the option should be off with no sequence and no warning: {} {} {}".format(my_predbat.fleet_power_curves_enable, my_predbat.fleet_demand_sequence, warnings))
            failed = True

        # The option on and off, and the sequence set with the option off (it is kept, and has no effect until the option is on)
        for enable, expected in ((True, True), (False, False), (None, False), (0, False), (1, True)):
            configure(enable=enable)
            if my_predbat.fleet_power_curves_enable is not expected:
                print("ERROR: fleet_power_curves_enable {!r} should read as {}".format(enable, expected))
                failed = True
        configure(sequence=[{"inverter_num": 0, "sequence": 0}], enable=False)
        if my_predbat.fleet_power_curves_enable or len(my_predbat.fleet_demand_sequence) != 1:
            print("ERROR: A sequence with the option off should be read and left unused")
            failed = True

        # Full, partial and wrong configurations: (sequence, number of inverters, entries kept, warnings)
        full = [{"inverter_num": 2, "sequence": 0, "weight": 100}, {"inverter_num": 0, "sequence": 1, "weight": 75}, {"inverter_num": 1, "sequence": 1, "weight": 25}]
        cases = (
            ("full", full, 3, 3, 0),
            ("partial: one inverter listed", full[:1], 3, 1, 0),
            ("weight left out", [{"inverter_num": 1, "sequence": 0}], 3, 1, 0),
            ("weight as text", [{"inverter_num": 1, "sequence": 0, "weight": "50"}], 3, 1, 0),
            ("inverter that does not exist", [{"inverter_num": 3, "sequence": 0}], 3, 0, 1),
            ("negative inverter", [{"inverter_num": -1, "sequence": 0}], 3, 0, 1),
            ("one inverter listed in a one inverter site", [{"inverter_num": 0, "sequence": 0}], 1, 1, 0),
            ("second inverter listed in a one inverter site", [{"inverter_num": 1, "sequence": 0}], 1, 0, 1),
            ("zero weight", [{"inverter_num": 0, "sequence": 0, "weight": 0}], 3, 0, 1),
            ("negative weight", [{"inverter_num": 0, "sequence": 0, "weight": -5}], 3, 0, 1),
            ("negative sequence", [{"inverter_num": 0, "sequence": -1}], 3, 0, 1),
            ("duplicate inverter", [{"inverter_num": 0, "sequence": 0}, {"inverter_num": 0, "sequence": 1}], 3, 1, 1),
            ("missing sequence", [{"inverter_num": 0}], 3, 0, 1),
            ("missing inverter_num", [{"sequence": 0}], 3, 0, 1),
            ("text instead of a number", [{"inverter_num": "first", "sequence": 0}], 3, 0, 1),
            ("fractional inverter", [{"inverter_num": 1.5, "sequence": 0}], 3, 0, 1),
            ("fractional sequence", [{"inverter_num": 1, "sequence": 0.5}], 3, 0, 1),
            ("boolean inverter", [{"inverter_num": True, "sequence": 0}], 3, 0, 1),
            ("not a number weight", [{"inverter_num": 0, "sequence": 0, "weight": float("nan")}], 3, 0, 1),
            ("infinite weight", [{"inverter_num": 0, "sequence": 0, "weight": float("inf")}], 3, 0, 1),
            ("infinite inverter", [{"inverter_num": float("inf"), "sequence": 0}], 3, 0, 1),
            ("huge sequence", [{"inverter_num": 0, "sequence": 10**30}], 3, 1, 0),
            ("entry is text", ["inverter 0 first"], 3, 0, 1),
            ("entry is a number", [3], 3, 0, 1),
            ("entry is empty", [{}], 3, 0, 1),
            ("entry is None", [None], 3, 0, 1),
            ("sequence is text", "0,1,2", 3, 0, 1),
            ("sequence is a number", 5, 3, 0, 1),
            ("sequence is one dictionary (get_arg makes it a list of one)", {"inverter_num": 0, "sequence": 0}, 3, 1, 0),
            ("empty list", [], 3, 0, 0),
            ("blank in apps.yaml (get_arg makes it a list holding None)", None, 3, 0, 1),
        )
        for name, sequence, num_inverters, kept, warned in cases:
            warnings = configure(sequence=sequence, enable=True, num_inverters=num_inverters)
            problem = _valid_entries(my_predbat.fleet_demand_sequence, num_inverters)
            if problem or len(my_predbat.fleet_demand_sequence) != kept or len(warnings) != warned:
                print("ERROR: {}: expected {} entries kept and {} warnings, got {} and {} ({}) {}".format(name, kept, warned, len(my_predbat.fleet_demand_sequence), len(warnings), problem, warnings))
                failed = True

        # A mistake that stays in apps.yaml is warned about once, not every cycle; a different mistake, or the same one after
        # it was fixed and made again, is warned about again
        bad = [{"inverter_num": 1, "sequence": 0}]
        first = configure(sequence=bad, enable=True, num_inverters=1)
        del messages[:]
        my_predbat.fetch_fleet_options()
        again = [message for message in messages if message.startswith("Warn:")]
        if len(first) != 1 or again:
            print("ERROR: The same warning should be logged once: first {} then {}".format(first, again))
            failed = True
        my_predbat.args["demand_discharge_sequence"] = [{"inverter_num": 0, "sequence": 0}]
        del messages[:]
        my_predbat.fetch_fleet_options()
        my_predbat.args["demand_discharge_sequence"] = bad
        my_predbat.fetch_fleet_options()
        repeat = [message for message in messages if message.startswith("Warn:")]
        if len(repeat) != 1:
            print("ERROR: A warning that was fixed and then came back should be logged again: {}".format(repeat))
            failed = True
    finally:
        my_predbat.log = saved[0]
        for key, value in zip(("demand_discharge_sequence", "fleet_power_curves_enable", "num_inverters"), saved[1:]):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        my_predbat.fleet_power_curves_enable, my_predbat.fleet_demand_sequence = saved_attributes
    return failed


def test_fleet_demand_sequence_random(my_predbat):
    """
    Test parse_demand_sequence with a thousand random lists of random values, including numbers that are not finite, text, booleans and
    None: it must never raise, and what it keeps must be usable by the curve derivation
    """
    failed = False
    rng = random.Random(8300)
    values = [
        0,
        1,
        2,
        3,
        -1,
        -100,
        0.0,
        0.5,
        1.0,
        2.0,
        99.5,
        100,
        10**12,
        10**30,
        -(10**30),
        float("nan"),
        float("inf"),
        float("-inf"),
        1e-300,
        1e300,
        True,
        False,
        None,
        "",
        "0",
        "1",
        " 2 ",
        "1.0",
        "abc",
        "nan",
        "inf",
        [],
        [1],
        {},
        {"a": 1},
        (1,),
        b"1",
        object,
    ]
    for iteration in range(1000):
        entries = []
        for _ in range(rng.randint(0, 6)):
            kind = rng.random()
            if kind < 0.1:
                entries.append(rng.choice(values))
            else:
                entry = {}
                for key in ("inverter_num", "sequence", "weight"):
                    if rng.random() < 0.85:
                        entry[key] = rng.choice(values)
                entries.append(entry)
        num_inverters = rng.choice([0, 1, 2, 3, 10, -1])
        try:
            kept, warnings = parse_demand_sequence(entries if rng.random() < 0.9 else rng.choice(values), num_inverters)
        except Exception as error:  # pylint: disable=broad-except
            print("ERROR: parse_demand_sequence({!r}, {}) raised {!r}".format(entries, num_inverters, error))
            failed = True
            continue
        problem = _valid_entries(kept, num_inverters)
        if problem:
            print("ERROR: parse_demand_sequence({!r}, {}) kept an unusable entry: {}".format(entries, num_inverters, problem))
            failed = True
            continue
        # What is kept must go through the curve derivation, and the derivation must not need the warnings
        inverters = [_inverter(5.0, 10.0, rate_kw=3.0) for _ in range(max(num_inverters, 0))]
        try:
            derive_fleet_power_curves(inverters, 5.0 * len(inverters), drain=3.0, demand_sequence=kept)
        except Exception as error:  # pylint: disable=broad-except
            print("ERROR: derive_fleet_power_curves failed on kept entries {!r}: {!r}".format(kept, error))
            failed = True
    return failed


def _check_curves(name, charge, discharge):
    """
    Return a description of what is wrong with a pair of derived curves, or None: both give None together, or have only
    whole percent keys from 0 to 100 with finite fractions from 0 to 1
    """
    if charge is None or discharge is None:
        return None if charge is None and discharge is None else "{}: one curve is None".format(name)
    for label, curve in (("charge", charge), ("discharge", discharge)):
        if any(not isinstance(percent, int) or not 0 <= percent <= 100 for percent in curve):
            return "{}: {} curve has a key that is not a percent from 0 to 100: {}".format(name, label, sorted(curve, key=str))
        for percent, fraction in curve.items():
            if not isinstance(fraction, (int, float)) or not math.isfinite(fraction) or not 0.0 <= fraction <= 1.0 + 1e-9:
                return "{}: {} curve at {}% is {!r}".format(name, label, percent, fraction)
    return None


def test_fleet_power_curves_edge(my_predbat):
    """
    Test derive_fleet_power_curves and the window helpers with the awkward fleets: too few inverters, zero or negative rates and
    capacity, SoC outside the battery, huge or negative house drain, no or odd windows and many inverters
    """
    failed = False
    pair = [_inverter(5, 10, rate_kw=3.0), _inverter(5, 10, rate_kw=3.0)]

    # No curves for fewer than two inverters that can be used
    for name, inverters, soc_total in (
        ("no inverters", [], 0),
        ("one inverter", pair[:1], 5),
        ("none usable", [_inverter(5, 10, rate_kw=0.0), _inverter(5, 10, rate_kw=0.0)], 10),
        ("negative rates", [_inverter(5, 10, rate_kw=-3.0), _inverter(5, 10, rate_kw=-3.0)], 10),
        ("negative capacity", [_inverter(5, -10, rate_kw=3.0), _inverter(5, -10, rate_kw=3.0)], 10),
    ):
        charge, discharge = derive_fleet_power_curves(inverters, soc_total)
        if charge is not None or discharge is not None:
            print("ERROR: {} should give no curves, got {} {}".format(name, charge, discharge))
            failed = True

    # Awkward values must not raise and must give curves with whole percent keys and fractions from 0 to 1 (or no curves)
    def fleet_of(*socs, cap=10.0, reserve_percent=4, rate_kw=3.0):
        """Inverters of the same size at the given SoCs"""
        return [_inverter(soc, cap, reserve_percent=reserve_percent, rate_kw=rate_kw) for soc in socs]

    awkward = (
        ("one usable of two (no rate)", [_inverter(5, 10, rate_kw=3.0), _inverter(5, 10, rate_kw=0.0)], 10, {}),
        ("one usable of two (no capacity)", [_inverter(5, 10, rate_kw=3.0), _inverter(0, 0, rate_kw=3.0)], 5, {}),
        ("full fleet", fleet_of(10, 10), 20, {}),
        ("empty fleet", fleet_of(0, 0), 0, {}),
        ("SoC above capacity", fleet_of(15, 15), 30, {}),
        ("negative SoC", fleet_of(-3, -3), -6, {}),
        ("SoC below reserve", fleet_of(0.1, 0.1), 0.2, {}),
        ("reserve above capacity", fleet_of(5, 5, reserve_percent=200), 10, {}),
        ("negative reserve", fleet_of(5, 5, reserve_percent=-50), 10, {}),
        ("total SoC does not match the inverters", fleet_of(5, 5), 100, {}),
        ("total SoC negative", fleet_of(5, 5), -5, {}),
        ("total SoC zero", fleet_of(5, 5), 0, {}),
        ("huge drain", fleet_of(5, 5), 10, {"drain": 1e12}),
        ("negative drain", fleet_of(5, 5), 10, {"drain": -50.0}),
        ("nan drain", fleet_of(5, 5), 10, {"drain": float("nan")}),
        ("zero charge minutes", fleet_of(2, 8), 10, {"charge_minutes": 0}),
        ("negative charge minutes", fleet_of(2, 8), 10, {"charge_minutes": -60}),
        ("huge charge minutes", fleet_of(2, 8), 10, {"charge_minutes": 10**9}),
        ("charge not soon", fleet_of(2, 8), 10, {"charge_soon": False}),
        ("very different sizes", [_inverter(0.5, 1.0, rate_kw=0.5), _inverter(40, 80, rate_kw=30.0)], 40.5, {}),
        ("very tiny rates", fleet_of(5, 5, rate_kw=1e-9), 10, {}),
        ("very large rates", fleet_of(5, 5, rate_kw=1e6), 10, {}),
        ("fifty inverters", fleet_of(*[0.2 * n for n in range(50)]), sum(0.2 * n for n in range(50)), {}),
        ("sequence naming inverters that are not there", fleet_of(5, 5), 10, {"drain": 4.0, "demand_sequence": [{"inverter_num": 7, "sequence": 0, "weight": 100.0}]}),
        ("sequence with all inverters in one group", fleet_of(5, 5), 10, {"drain": 4.0, "demand_sequence": [{"inverter_num": 0, "sequence": 0, "weight": 1.0}, {"inverter_num": 1, "sequence": 0, "weight": 1e-9}]}),
        ("sequence with a gap in the numbering", fleet_of(5, 5), 10, {"drain": 4.0, "demand_sequence": [{"inverter_num": 0, "sequence": 0, "weight": 100.0}, {"inverter_num": 1, "sequence": 9, "weight": 100.0}]}),
    )
    for name, inverters, soc_total, kwargs in awkward:
        try:
            charge, discharge = derive_fleet_power_curves(inverters, soc_total, **kwargs)
        except Exception as error:  # pylint: disable=broad-except
            print("ERROR: {} raised {!r}".format(name, error))
            failed = True
            continue
        problem = _check_curves(name, charge, discharge)
        if problem:
            print("ERROR: {}".format(problem))
            failed = True

    # The inverters passed in are not changed by deriving curves
    inverters = fleet_of(5, 8)
    before = [dict(inverter) for inverter in inverters]
    derive_fleet_power_curves(inverters, 13, drain=6.0, demand_sequence=[{"inverter_num": 0, "sequence": 0, "weight": 100.0}])
    if inverters != before:
        print("ERROR: Deriving the curves changed the inverters it was given")
        failed = True

    # Random fleets: the same checks, and the same answer when asked twice
    rng = random.Random(8301)
    for iteration in range(300):
        count = rng.randint(2, 6)
        inverters = [_inverter(rng.uniform(-1, 14), rng.uniform(0.5, 14), reserve_percent=rng.uniform(0, 30), rate_kw=rng.uniform(0, 8)) for _ in range(count)]
        soc_total = sum(inverter["soc_kw"] for inverter in inverters)
        sequence = [{"inverter_num": n, "sequence": rng.randint(0, 2), "weight": rng.uniform(1, 100)} for n in range(count) if rng.random() < 0.6]
        kwargs = {"drain": rng.choice([0.0, rng.uniform(0, 30)]), "charge_soon": rng.random() < 0.5, "charge_minutes": rng.choice([None, 0, 30, 600]), "demand_sequence": sequence}
        try:
            first = derive_fleet_power_curves(inverters, soc_total, **kwargs)
            second = derive_fleet_power_curves(inverters, soc_total, **kwargs)
        except Exception as error:  # pylint: disable=broad-except
            print("ERROR: random fleet {} {} raised {!r}".format(inverters, kwargs, error))
            failed = True
            continue
        problem = _check_curves("random fleet {}".format(iteration), *first)
        if problem or first != second:
            print("ERROR: random fleet {} {}: {} (repeatable: {})".format(inverters, kwargs, problem, first == second))
            failed = True

    # Window helpers with no windows, empty, reversed and enormous windows (Predbat always gives windows a numeric start and end)
    for windows in (None, [], [{"start": 100, "end": 100}], [{"start": 200, "end": 100}], [{"start": 0, "end": 10**9}]):
        try:
            fleet_charge_windows_ahead(windows, 0)
            fleet_charge_opens_in(windows, 0)
        except Exception as error:  # pylint: disable=broad-except
            print("ERROR: The window helpers raised {!r} for {!r}".format(error, windows))
            failed = True
    if fleet_charge_windows_ahead([{"start": 0, "end": 30}, {"start": 30, "end": 60}], 0) != [(60, 60)] or fleet_charge_windows_ahead([{"start": 0, "end": 30}], 0) or fleet_charge_windows_ahead([{"start": -100, "end": -10}], 0):
        print("ERROR: Windows should merge, and ones under an hour or already over should not count as a stage: {}".format(fleet_charge_windows_ahead([{"start": 0, "end": 30}, {"start": 30, "end": 60}], 0)))
        failed = True
    return failed


def test_fleet_power_curves_options(my_predbat):
    """
    Test the Prediction with the fleet option on and off in the situations that are easy to get wrong: one inverter, no inverters,
    inverters that cannot be used, no windows and a demand sequence that does not fit the fleet. Everything must run and the
    curves must be those of the plain Prediction wherever the option has nothing to change
    """
    failed = False
    step = PREDICT_STEP
    pv_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, step)}
    load_step = {minute: 0.1 for minute in range(0, my_predbat.forecast_minutes, step)}
    rate = 2.6 / 60.0

    def make(socs, caps=None, rates=None):
        """Inverters at the given SoCs, 10 kWh each unless sized"""
        caps = caps or [10.0] * len(socs)
        rates = rates or [rate] * len(socs)
        return [SimpleNamespace(soc_kw=soc, soc_max=cap, reserve=cap * 0.04, battery_rate_max_charge=r, battery_rate_max_discharge=r) for soc, cap, r in zip(socs, caps, rates)]

    names = ("inverters", "soc_kw", "soc_max", "battery_rate_max_charge", "battery_rate_max_discharge", "fleet_power_curves_enable", "fleet_demand_sequence", "charge_window_best", "export_window_best")
    missing = object()
    saved = {name: getattr(my_predbat, name, missing) for name in names}

    def curves(enable, inverters, sequence=(), charge_windows=None, export_windows=None, temperature=10):
        """The (charge, discharge) rate curves of a Prediction built with these settings"""
        if inverters is missing:
            my_predbat.inverters = []
        else:
            my_predbat.inverters = inverters
        my_predbat.soc_kw = sum(i.soc_kw for i in inverters) if inverters is not missing else 5.0
        my_predbat.soc_max = sum(i.soc_max for i in inverters) if inverters not in (missing, []) else 10.0
        my_predbat.battery_rate_max_charge = rate * max(len(inverters), 1) if inverters is not missing else rate
        my_predbat.battery_rate_max_discharge = my_predbat.battery_rate_max_charge
        my_predbat.fleet_power_curves_enable = enable
        my_predbat.fleet_demand_sequence = list(sequence)
        my_predbat.charge_window_best = charge_windows
        my_predbat.export_window_best = export_windows
        prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
        return prediction, prediction.rate_curves(temperature)

    try:
        # One inverter: the option has nothing to derive, so on and off must give the same curves and no fleet curves
        for socs in ([5.0], [0.4], [10.0], [0.0]):
            off, off_curves = curves(False, make(socs))
            on, on_curves = curves(True, make(socs), sequence=[{"inverter_num": 0, "sequence": 0, "weight": 100.0}])
            if off_curves != on_curves or on.fleet_charge_fractions is not None or on.fleet_discharge_fractions is not None:
                print("ERROR: One inverter at {} should give the same curves with the option on and off".format(socs))
                failed = True

        # No inverters, or no inverters attribute at all: the option must not raise and must leave the curves alone
        for label, inverters in (("an empty list", []), ("no inverters attribute", missing)):
            off, off_curves = curves(False, inverters)
            on, on_curves = curves(True, inverters)
            if off_curves != on_curves:
                print("ERROR: {} should give the same curves with the option on and off".format(label))
                failed = True

        # Inverters that cannot be used (no rate, no capacity) are left to the plain curves
        for label, inverters in (("zero rates", make([5.0, 5.0], rates=[0.0, 0.0])), ("zero capacity", make([0.0, 0.0], caps=[0.0, 0.0]))):
            off, off_curves = curves(False, inverters)
            on, on_curves = curves(True, inverters)
            if off_curves != on_curves:
                print("ERROR: Inverters with {} should give the same curves with the option on and off".format(label))
                failed = True

        # One of two inverters that cannot be used: it still gives usable curves, from the one that can
        _, half = curves(True, make([5.0, 5.0], rates=[rate, 0.0]))
        if any(len(curve) < 101 or any(not math.isfinite(value) or value < 0 for value in curve) for curve in half):
            print("ERROR: One unusable inverter should still give usable rate curves")
            failed = True

        # Two uneven inverters: the option changes the curves, and turning it off again brings the plain curves back
        uneven = make([10.0, 0.4])
        _, plain = curves(False, uneven)
        _, derived = curves(True, uneven)
        _, plain_again = curves(False, uneven)
        if derived == plain or plain != plain_again:
            print("ERROR: The option should change the curves of uneven inverters and turning it off should restore them")
            failed = True

        # Windows and sequences that do not fit the fleet: nothing raises and the curves keep their length
        windows_cases = (
            ("no windows", None, None),
            ("empty windows", [], []),
            ("windows in the past", [{"start": -500, "end": -100}], [{"start": -500, "end": -100}]),
            ("windows beyond the forecast", [{"start": 10**6, "end": 10**6 + 60}], [{"start": 10**6, "end": 10**6 + 60}]),
            ("overlapping windows", [{"start": 60, "end": 300}, {"start": 120, "end": 400}], []),
            ("window longer than the forecast", [{"start": 0, "end": my_predbat.forecast_minutes * 3}], []),
        )
        bad_sequences = ([], [{"inverter_num": 5, "sequence": 0, "weight": 100.0}], [{"inverter_num": 0, "sequence": 0, "weight": 100.0}], [{"inverter_num": 0, "sequence": 0, "weight": 0.0}], "x", None)
        for name, charge_windows, export_windows in windows_cases:
            for sequence in bad_sequences:
                try:
                    prediction, result = curves(True, make([8.0, 2.0]), sequence=sequence if isinstance(sequence, list) else [], charge_windows=charge_windows, export_windows=export_windows)
                except Exception as error:  # pylint: disable=broad-except
                    print("ERROR: {} with sequence {!r} raised {!r}".format(name, sequence, error))
                    failed = True
                    continue
                if len(result[0]) != len(curves(False, make([8.0, 2.0]))[1][0]) or len(result[1]) != len(result[0]):
                    print("ERROR: {} with sequence {!r} changed the length of the curves".format(name, sequence))
                    failed = True

        # The soon threshold at its extremes
        saved_intervals = prediction_module.FLEET_CHARGE_SOON_INTERVALS
        try:
            for intervals in (0, 1, 1000, -1):
                prediction_module.FLEET_CHARGE_SOON_INTERVALS = intervals
                try:
                    curves(True, make([8.0, 2.0]), charge_windows=[{"start": my_predbat.minutes_now + 30, "end": my_predbat.minutes_now + 150}])
                except Exception as error:  # pylint: disable=broad-except
                    print("ERROR: A soon threshold of {} intervals raised {!r}".format(intervals, error))
                    failed = True
        finally:
            prediction_module.FLEET_CHARGE_SOON_INTERVALS = saved_intervals
    finally:
        for name, value in saved.items():
            if value is missing:
                if name in vars(my_predbat):
                    delattr(my_predbat, name)
            else:
                setattr(my_predbat, name, value)
    return failed


def test_fleet_planner_on_off(my_predbat):
    """
    Test the whole planner with the fleet option on and off, on the benchmark scenarios: one inverter must give the same plan with the
    option on or off, and uneven fleets must give a valid plan, the same plan when run twice and no plan change with the option off
    """
    # Imported here rather than at module scope: unit_test imports this module, so a top level import would be circular
    from unit_test import create_predbat
    from tests.test_infra import reset_inverter
    from tests.test_random_scenarios import RANDOM_SCENARIOS, RANDOM_TEMPLATE, apply_scenario_to_predbat, load_scenarios

    failed = False
    scenario_predbat = create_predbat()
    reset_inverter(scenario_predbat)
    scenario_predbat.read_debug_yaml(RANDOM_TEMPLATE)
    scenario_predbat.config_root = "./"
    scenario_predbat.save_restore_dir = "./"
    scenario_predbat.load_user_config()
    scenarios = {scenario["id"]: scenario for scenario in load_scenarios(RANDOM_SCENARIOS)}
    sequence = [{"inverter_num": 2, "sequence": 0, "weight": 100.0}, {"inverter_num": 0, "sequence": 1, "weight": 75.0}, {"inverter_num": 1, "sequence": 1, "weight": 25.0}]

    def plan(scenario_id, enable, shares, soc_fractions, demand_sequence=()):
        """Plan a scenario with a fleet that splits the battery by shares at the SoC fractions, returning the plan and whether it is valid"""
        predbat = scenario_predbat
        apply_scenario_to_predbat(predbat, scenarios[scenario_id])
        predbat.args["threads"] = 0
        total, rate = predbat.soc_max, predbat.battery_rate_max_charge
        predbat.inverters = [
            SimpleNamespace(soc_kw=total * share * fraction, soc_max=total * share, reserve=predbat.reserve * share, battery_rate_max_charge=rate * share, battery_rate_max_discharge=rate * share) for share, fraction in zip(shares, soc_fractions)
        ]
        predbat.num_inverters = len(shares)
        predbat.soc_kw = sum(inverter.soc_kw for inverter in predbat.inverters)
        predbat.fleet_power_curves_enable = enable
        predbat.fleet_demand_sequence = list(demand_sequence)
        predbat.plan_valid = False
        predbat.debug_enable = False
        predbat.calculate_plan(recompute=True)
        metric = predbat.run_prediction_metric(predbat.charge_limit_best, predbat.charge_window_best, predbat.export_window_best, predbat.export_limits_best, end_record=predbat.end_record)[0]
        return (round(float(metric), 6), [round(float(limit), 3) for limit in predbat.charge_limit_best], list(predbat.export_limits_best)), predbat.plan_valid

    saved = (scenario_predbat.inverters, scenario_predbat.fleet_power_curves_enable, scenario_predbat.fleet_demand_sequence)
    try:
        for scenario_id in (10, 1):
            # One inverter: identical with the option on or off, whatever the SoC
            for fraction in (0.5, 0.0, 1.0):
                off, off_valid = plan(scenario_id, False, [1.0], [fraction])
                on, on_valid = plan(scenario_id, True, [1.0], [fraction], sequence[:1])
                if off != on or not (off_valid and on_valid):
                    print("ERROR: Scenario {} with one inverter at {:.0%} should plan the same with the option on and off: {} {} valid {} {}".format(scenario_id, fraction, off, on, off_valid, on_valid))
                    failed = True

            # Uneven fleet: valid plans, repeatable, and the option off is the same plan whatever the sequence says
            shares, fractions = [0.4, 0.3, 0.3], [0.95, 0.5, 0.05]
            off, off_valid = plan(scenario_id, False, shares, fractions)
            off_with_sequence, _ = plan(scenario_id, False, shares, fractions, sequence)
            on, on_valid = plan(scenario_id, True, shares, fractions, sequence)
            on_again, _ = plan(scenario_id, True, shares, fractions, sequence)
            if not (off_valid and on_valid):
                print("ERROR: Scenario {} with an uneven fleet should give a valid plan with the option on and off".format(scenario_id))
                failed = True
            if off != off_with_sequence:
                print("ERROR: Scenario {}: a demand sequence should have no effect with the option off".format(scenario_id))
                failed = True
            if on != on_again:
                print("ERROR: Scenario {}: planning twice with the option on should give the same plan".format(scenario_id))
                failed = True

            # A sequence that does not fit the fleet (as parse_demand_sequence leaves it: only usable entries) and a fleet the option cannot use
            for label, shares, fractions in (("a zero share inverter", [0.5, 0.5, 0.0], [0.9, 0.1, 0.5]), ("two inverters at reserve", [0.5, 0.5], [0.0, 0.0]), ("two full inverters", [0.5, 0.5], [1.0, 1.0])):
                result, valid = plan(scenario_id, True, shares, fractions, sequence[:1])
                if not valid or not math.isfinite(result[0]):
                    print("ERROR: Scenario {} with {} should still give a valid plan: {} valid {}".format(scenario_id, label, result, valid))
                    failed = True
    finally:
        scenario_predbat.inverters, scenario_predbat.fleet_power_curves_enable, scenario_predbat.fleet_demand_sequence = saved
    return failed


def test_fleet_debug_dump(my_predbat):
    """
    Test that the debug dump still loads when the fleet option has built curves: the cache of derived curves has tuple keys that
    the replay loader cannot read, so it must be left out of the dump (it is rebuilt by the plan)
    """
    failed = False
    saved = getattr(my_predbat, "fleet_curves_memory", None)
    try:
        my_predbat.fleet_curves_memory = {}
        fleet_curves_cached(my_predbat.fleet_curves_memory, [_inverter(2, 10), _inverter(8, 10)], 10)
        if not my_predbat.fleet_curves_memory:
            print("ERROR: The test needs a cache with a curve in it")
            failed = True
        text = my_predbat.create_debug_yaml(write_file=False)
        loader = DEBUG_YAML_LOADER(text)
        try:
            debug = loader.get_single_data()
        except Exception as error:  # pylint: disable=broad-except
            print("ERROR: A debug dump written with fleet curves built could not be loaded: {!r}".format(error))
            return True
        finally:
            loader.dispose()
        if "fleet_curves_memory" in debug:
            print("ERROR: The debug dump should not carry the cache of fleet curves")
            failed = True
        if "fleet_power_curves_enable" not in debug or "fleet_demand_sequence" not in debug:
            print("ERROR: The debug dump should carry the fleet settings so a replay uses them")
            failed = True
    finally:
        if saved is None:
            if hasattr(my_predbat, "fleet_curves_memory"):
                del my_predbat.fleet_curves_memory
        else:
            my_predbat.fleet_curves_memory = saved
    return failed


def test_fleet_reserve_reachable(my_predbat):
    """
    The fleet's discharge curve must let the battery run down to its reserve, and its charge curve up to full.

    The simulator looks a curve up at the SoC rounded to a whole percent, so an entry sampled exactly at the reserve percent
    (or at 100%) is zero for every SoC within half a percent of it. Stepping a house load off the battery then stopped about 0.15 kWh
    short of the reserve, and a plan that used the battery at 19:30 ended up costing a little more than one that froze it for half an
    hour, so the optimiser chose a freeze charge with the batteries still holding energy (8 Dec 2026, 12.4 + 9.5 + 8.2 kWh fleet)
    """
    failed = False
    fleets = (
        [(12.408, 12.408), (9.523, 9.523), (8.192, 8.192)],
        [(12.408, 6.0), (9.523, 3.0), (8.192, 0.4)],
        [(10.0, 10.0), (10.0, 10.0)],
        [(5.0, 2.0), (13.5, 13.5)],
    )
    for fleet in fleets:
        inverters = [_inverter(soc, cap) for cap, soc in fleet]
        total = sum(cap for cap, _ in fleet)
        reserve_total = total * 0.04
        soc_total = sum(soc for _, soc in fleet)
        charge, discharge = derive_fleet_power_curves(inverters, soc_total)
        rate_total = sum(2.6 for _ in fleet)

        # House load only: step down from where the fleet is for a day and see where it stops, five minutes at a time
        soc = soc_total
        for _ in range(24 * 12):
            percent = min(max(int(round(100.0 * soc / total)), 0), 100)
            power = rate_total * discharge.get(percent, 1.0)
            soc -= min(2.0 * 5 / 60.0, power * 5 / 60.0, max(soc - reserve_total, 0.0))
        if soc - reserve_total > 0.02 and soc_total > reserve_total + 0.02:
            print("ERROR: Fleet {} stopped discharging at {} kWh, {} kWh above its reserve".format(fleet, round(soc, 3), round(soc - reserve_total, 3)))
            failed = True

        # And a charge that starts empty must be able to fill it
        soc = reserve_total
        for _ in range(24 * 12):
            percent = min(max(int(round(100.0 * soc / total)), 0), 100)
            power = rate_total * charge.get(percent, 1.0)
            soc += min(power * 5 / 60.0, total - soc)
        if total - soc > 0.02:
            print("ERROR: Fleet {} stopped charging at {} kWh of {}".format(fleet, round(soc, 3), total))
            failed = True

    return failed
