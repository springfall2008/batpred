# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from types import SimpleNamespace

from const import PREDICT_STEP, PV_SCENARIO_NOMINAL
from prediction import Prediction
from tests.test_infra import reset_inverter, reset_rates
from tests.test_kernel_parity import dual_run, kernel_available, make_step_data, restore_scenario_state, snapshot_scenario_state
from utils import share_by_weight, derive_fleet_power_curves, describe_fleet_fractions, fleet_charge_opens_in, fleet_charge_windows_ahead, fleet_curves_cached, fleet_limited_rate_curve, parse_demand_sequence


def _inverter(soc, cap, reserve_percent=4, rate_kw=2.6):
    """
    Build an inverter dictionary with the fields the curve derivation reads
    """
    return {"soc_kw": soc, "soc_max": cap, "reserve": cap * reserve_percent / 100.0, "battery_rate_max_charge": rate_kw / 60.0, "battery_rate_max_discharge": rate_kw / 60.0}


def check_fleet_cache_taper():
    """
    The curve cache must tell one taper from another by its contents, not its identity: the same dictionary holding a different taper gets its own curves,
    and an equal taper in a new dictionary is a hit
    """
    failed = False
    inverters = [_inverter(9.0, 10.0), _inverter(3.0, 10.0)]
    cache = {}
    taper = {pc: 0.25 for pc in range(101)}
    slow = fleet_curves_cached(cache, inverters, 12.0, charge_minutes=200, battery_charge_curve=taper)
    taper.update({pc: 1.0 for pc in range(101)})
    fast = fleet_curves_cached(cache, inverters, 12.0, charge_minutes=200, battery_charge_curve=taper)
    if slow == fast or len(cache) != 2:
        print("ERROR: A different taper in the same dictionary should get its own curves, got {} entries".format(len(cache)))
        failed = True
    if fleet_curves_cached(cache, inverters, 12.0, charge_minutes=200, battery_charge_curve={pc: 1.0 for pc in range(101)}) is not fast:
        print("ERROR: An equal taper in a new dictionary should be a cache hit")
        failed = True
    return failed


def check_fleet_limited_rate_curve():
    """
    A fleet that can deliver the rated rate must leave a rate curve alone, including a learned grid that sits above the rated rate, and a lower fraction must
    only ever lower an entry (a curve already under the fleet's limit keeps its own taper)
    """
    failed = False
    rated = 1.0
    curve = tuple([1.2 * rated] * 50 + [0.4 * rated] * 51) + (rated, 9.0)
    if fleet_limited_rate_curve(curve, {}) != curve:
        print("ERROR: A fleet that can deliver the full rate should leave a curve above the rated rate unchanged")
        failed = True
    limited = fleet_limited_rate_curve(curve, {10: 0.5, 60: 0.5, 70: 1.0})
    if limited[10] != 0.5 * rated or limited[0] != 1.2 * rated or limited[60] != 0.4 * rated or limited[70] != 0.4 * rated or limited[101:] != curve[101:]:
        print("ERROR: Unexpected limited curve {} {} {} {} {}".format(limited[0], limited[10], limited[60], limited[70], limited[101:]))
        failed = True
    return failed


def test_fleet_power_curves(my_predbat):
    """
    Test the derived multi-inverter power curves: single inverter bypass, depleted inverters dropping out, full inverters
    dropping out, held inverters, the per-battery taper and the sparse output
    """
    failed = check_fleet_limited_rate_curve()
    failed |= check_fleet_cache_taper()

    # One inverter, nothing to derive
    charge, discharge = derive_fleet_power_curves([_inverter(5.0, 10.0)], 5.0)
    if charge is not None or discharge is not None:
        print("ERROR: A single inverter should give no derived curves, got {} {}".format(charge, discharge))
        failed = True

    # Two identical inverters, half full: both deliver until both are at reserve, so the discharge curve is flat above reserve
    inverters = [_inverter(5.0, 10.0), _inverter(5.0, 10.0)]
    charge, discharge = derive_fleet_power_curves(inverters, 10.0)
    if discharge.get(50, 1.0) != 1.0 or discharge.get(10, 1.0) != 1.0:
        print("ERROR: Identical inverters should deliver the full rate above reserve, got {}".format(discharge))
        failed = True
    # Entry 4 stands for 3.5-4.5% and the reserve is 4%, so it is sampled at its top and carries a rate: only SoCs that round below the reserve deliver nothing
    if discharge.get(3, 1.0) != 0.0 or discharge.get(0, 1.0) != 0.0 or discharge.get(4, 1.0) <= 0.0:
        print("ERROR: Nothing should be delivered below reserve, and something just above it, got {}".format(discharge))
        failed = True

    # Different reserves: the inverter with the higher reserve drops out first and the fleet rate halves until the other reaches its own
    inverters = [_inverter(5.0, 10.0, reserve_percent=4), _inverter(5.0, 10.0, reserve_percent=50)]
    charge, discharge = derive_fleet_power_curves(inverters, 10.0)
    if abs(discharge.get(30, 1.0) - 0.5) > 0.01 or discharge.get(60, 1.0) != 1.0 or discharge.get(4, 1.0) != 0.0:
        print("ERROR: The higher reserve should drop out first, got {} at 30, {} at 60 and {} at 4".format(discharge.get(30, 1.0), discharge.get(60, 1.0), discharge.get(4, 1.0)))
        failed = True

    # A discharge goes down from today's state: with one inverter run down, only the other can deliver, where a level fleet at the same total delivers from both
    uneven_today = derive_fleet_power_curves([_inverter(10.0, 10.0), _inverter(2.0, 10.0)], 12.0)
    level_today = derive_fleet_power_curves([_inverter(6.0, 10.0), _inverter(6.0, 10.0)], 12.0)
    if abs(uneven_today[1].get(30, 1.0) - 0.5) > 0.01 or level_today[1].get(30, 1.0) != 1.0:
        print("ERROR: An inverter run down today should limit a discharge to the other's rate, got {} against {} for a level fleet".format(uneven_today[1].get(30, 1.0), level_today[1].get(30, 1.0)))
        failed = True
    if uneven_today[0] == level_today[0]:
        print("ERROR: The charge curve should follow today's state")
        failed = True

    # After a charge the inverters are where it leaves them (#830): an hour gives the run-down inverter 2.6 kWh, still short of the other, and 200 minutes fill both
    uneven = [_inverter(10.0, 10.0), _inverter(2.0, 10.0)]
    hour = derive_fleet_power_curves(uneven, 12.0, charge_minutes=60)[1]
    long = derive_fleet_power_curves(uneven, 12.0, charge_minutes=200)[1]
    if abs(hour.get(30, 1.0) - 0.5) > 0.01 or long.get(30, 1.0) != 1.0:
        print("ERROR: A short charge should leave the imbalance and a long one level the fleet, got {} after an hour and {} after 200 minutes".format(hour.get(30, 1.0), long.get(30, 1.0)))
        failed = True
    # The charge follows the taper: at 25% of the rate the run-down inverter gains a quarter as much and is still short after 200 minutes
    slow = derive_fleet_power_curves(uneven, 12.0, battery_charge_curve={pc: 0.25 for pc in range(101)}, charge_minutes=200)[1]
    if abs(slow.get(30, 1.0) - 0.5) > 0.01:
        print("ERROR: A tapered charge should leave the run-down inverter short, got {}".format(slow.get(30, 1.0)))
        failed = True

    # The charge windows long enough to level the fleet: contiguous slots merge, short and past ones do not count, and the charge adds up
    slots = [{"start": 780 + 30 * n, "end": 810 + 30 * n} for n in range(6)]
    if fleet_charge_windows_ahead(slots, 700) != [(260, 180)] or fleet_charge_windows_ahead(slots, 800) != [(160, 160)]:
        print("ERROR: Contiguous charge slots should merge into one window, got {} and {}".format(fleet_charge_windows_ahead(slots, 700), fleet_charge_windows_ahead(slots, 800)))
        failed = True
    # The same windows in any order give the same stages: a window listed after a later one must not be absorbed into it
    if fleet_charge_windows_ahead([{"start": 700, "end": 800}, {"start": 100, "end": 200}], 0) != [(200, 100), (800, 200)] or fleet_charge_windows_ahead(list(reversed(slots)), 700) != fleet_charge_windows_ahead(slots, 700):
        print("ERROR: Charge windows out of time order should give the same stages, got {} and {}".format(fleet_charge_windows_ahead([{"start": 700, "end": 800}, {"start": 100, "end": 200}], 0), fleet_charge_windows_ahead(list(reversed(slots)), 700)))
        failed = True
    if fleet_charge_windows_ahead(slots, 950) != [] or fleet_charge_windows_ahead([{"start": 780, "end": 810}, {"start": 900, "end": 930}], 700) != [] or fleet_charge_windows_ahead(None, 700) != []:
        print("ERROR: A passed or short window should not count")
        failed = True
    two = [{"start": 240, "end": 420}, {"start": 780, "end": 810}, {"start": 900, "end": 990}]
    if fleet_charge_windows_ahead(two, 200) != [(220, 180), (790, 270)]:
        print("ERROR: Each long window should add its charge to the earlier ones, got {}".format(fleet_charge_windows_ahead(two, 200)))
        failed = True

    # A full inverter stops charging: charge curve halves near the top for a pair where one is already full
    inverters = [_inverter(10.0, 10.0), _inverter(2.0, 10.0)]
    charge, discharge = derive_fleet_power_curves(inverters, 12.0)
    if abs(charge.get(70, 1.0) - 0.5) > 0.01:
        print("ERROR: With one inverter full only half the fleet charge rate should remain, got {}".format(charge.get(70, 1.0)))
        failed = True

    # An inverter held at zero discharge strands its energy: nothing is deliverable once the others reach reserve
    held = _inverter(8.0, 10.0)
    held["battery_rate_max_discharge"] = 0.0
    inverters = [_inverter(8.0, 10.0), held]
    charge, discharge = derive_fleet_power_curves(inverters, 16.0)
    if discharge.get(40, 1.0) != 0.0 or discharge.get(80, 1.0) != 1.0:
        print("ERROR: A held inverter should strand its energy, got {} at 40 and {} at 80".format(discharge.get(40, 1.0), discharge.get(80, 1.0)))
        failed = True

    # The per-battery taper is applied at each inverter's own SoC: charge taper at 100% halves the rate of a full inverter, which is already full so it drops out
    taper = {95: 0.5, 96: 0.5, 97: 0.5, 98: 0.5, 99: 0.5}
    inverters = [_inverter(9.7, 10.0), _inverter(5.0, 10.0)]
    charge, discharge = derive_fleet_power_curves(inverters, 14.7, battery_charge_curve=taper)
    if charge.get(97, 1.0) >= 1.0:
        print("ERROR: The taper should reduce the charge rate while an inverter is in it, got {}".format(charge.get(97, 1.0)))
        failed = True

    # Entries at 1.0 are left out, and an inverter list disagreeing with the aggregate SoC is scaled to it
    inverters = [_inverter(5.0, 10.0), _inverter(5.0, 10.0)]
    charge, discharge = derive_fleet_power_curves(inverters, 10.0)
    if any(abs(v - 1.0) <= 1e-4 for v in charge.values()) or any(abs(v - 1.0) <= 1e-4 for v in discharge.values()):
        print("ERROR: Curves should leave out entries at 1.0")
        failed = True
    uneven = [_inverter(10.0, 10.0), _inverter(2.0, 10.0)]
    base_charge, base_discharge = derive_fleet_power_curves(uneven, 12.0)
    scaled_charge, scaled_discharge = derive_fleet_power_curves(uneven, 6.0)
    if scaled_discharge == base_discharge and scaled_charge == base_charge:
        print("ERROR: A different aggregate SoC should change the derived curves of uneven inverters")
        failed = True

    # No rate, nothing to derive
    dead = [_inverter(5.0, 10.0, rate_kw=0.0), _inverter(5.0, 10.0, rate_kw=0.0)]
    charge, discharge = derive_fleet_power_curves(dead, 10.0)
    if charge is not None or discharge is not None:
        print("ERROR: Inverters with no rate should give no curves")
        failed = True

    return failed


def test_fleet_power_curves_prediction(my_predbat):
    """
    Test the derived fleet curves reach the plan: the Prediction's rate curves are untouched when the option is off or the
    inverters are balanced, and held under what the inverters can deliver when one has run down
    """
    failed = False
    step = PREDICT_STEP
    pv_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, step)}
    load_step = {minute: 0.1 for minute in range(0, my_predbat.forecast_minutes, step)}
    rate = 2.6 / 60.0

    def fleet(socs, reserves=(0.4, 0.4)):
        """Two inverters of 10 kWh at the given SoCs and reserves"""
        return [SimpleNamespace(soc_kw=soc, soc_max=10.0, reserve=reserve, battery_rate_max_charge=rate, battery_rate_max_discharge=rate) for soc, reserve in zip(socs, reserves)]

    saved = (my_predbat.inverters, my_predbat.soc_kw, my_predbat.soc_max, my_predbat.battery_rate_max_charge, my_predbat.battery_rate_max_discharge, getattr(my_predbat, "fleet_power_curves_enable", False))
    my_predbat.soc_max = 20.0
    my_predbat.battery_rate_max_charge = 2 * rate
    my_predbat.battery_rate_max_discharge = 2 * rate

    def curves(enable, socs, reserves=(0.4, 0.4)):
        """The Prediction's (charge, discharge) rate curves for 10 degrees"""
        my_predbat.inverters = fleet(socs, reserves)
        my_predbat.soc_kw = sum(socs)
        my_predbat.fleet_power_curves_enable = enable
        return Prediction(my_predbat, pv_step, pv_step, load_step, load_step).rate_curves(10)

    off_charge, off_discharge = curves(False, [10.0, 0.4])
    balanced_charge, balanced_discharge = curves(True, [5.0, 5.0])
    plain_charge, plain_discharge = curves(False, [5.0, 5.0])
    plain_charge_discharge = (plain_charge, plain_discharge)
    # Only the ends differ for a balanced fleet: nothing can be delivered at reserve or taken at full, where the plain curve still shows the rate
    if balanced_charge[5:100] != plain_charge[5:100] or balanced_discharge[5:100] != plain_discharge[5:100]:
        print("ERROR: Balanced inverters should leave the rate curves unchanged between reserve and full")
        failed = True
    uneven_charge, uneven_discharge = curves(True, [10.0, 0.4])
    reserve_charge, reserve_discharge = curves(True, [5.0, 5.0], reserves=(0.4, 5.0))
    if reserve_discharge[30] > rate * 1.01 or reserve_discharge[30] <= 0:
        print("ERROR: With one inverter at its reserve only one inverter's discharge rate should remain at 30%, got {} against {}".format(reserve_discharge[30], rate))
        failed = True
    if uneven_discharge[10] > rate * 1.01:
        print("ERROR: An inverter that is run down today should limit a discharge to the other's rate, got {} against {}".format(uneven_discharge[10], rate))
        failed = True
    # With four hours of charge ahead the fleet is level by the end of it, so the discharge after it is not limited
    saved_windows = (getattr(my_predbat, "charge_window_best", None), my_predbat.minutes_now)
    my_predbat.charge_window_best = [{"start": my_predbat.minutes_now + 60 + 30 * n, "end": my_predbat.minutes_now + 90 + 30 * n} for n in range(8)]
    my_predbat.inverters = fleet([10.0, 0.4])
    my_predbat.soc_kw = 10.4
    my_predbat.fleet_power_curves_enable = True
    window_prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    if window_prediction.fleet_stage_ends != [300] or window_prediction.fleet_stage(299) != 0 or window_prediction.fleet_stage(300) != 1:
        print("ERROR: The charge window should end 300 minutes ahead, got {}".format(window_prediction.fleet_stage_ends))
        failed = True
    if window_prediction.rate_curves(10, 0)[1][10] > rate * 1.01 or abs(window_prediction.rate_curves(10, 300)[1][10] - plain_discharge[10]) > 1e-9:
        print("ERROR: The discharge should be limited before the charge window and not after it, got {} and {} against {}".format(window_prediction.rate_curves(10, 0)[1][10], window_prediction.rate_curves(10, 300)[1][10], plain_discharge[10]))
        failed = True
    # A simulation of another day or of other hardware asks for no fleet curves, and keeps the aggregate battery whatever today's plan is
    my_predbat.fleet_power_curves_enable = True
    replay = Prediction(my_predbat, pv_step, pv_step, load_step, load_step, fleet_curves=False)
    if replay.fleet_stage_ends or replay.fleet_charge_fractions is not None or replay.fleet_discharge_fractions is not None or replay.rate_curves(10, 300) != plain_charge_discharge:
        print("ERROR: A Prediction built with fleet_curves=False should leave the rate curves alone, got stages {}".format(replay.fleet_stage_ends))
        failed = True
    my_predbat.charge_window_best, my_predbat.minutes_now = saved_windows

    # The house runs the fleet down before an export that is a long way off, in the order of demand_discharge_sequence: here the first inverter first
    saved_drain = (getattr(my_predbat, "export_window_best", None), getattr(my_predbat, "fleet_demand_sequence", []))
    my_predbat.inverters = fleet([8.0, 8.0])
    my_predbat.soc_kw = 16.0
    my_predbat.fleet_power_curves_enable = True
    my_predbat.fleet_demand_sequence = [{"inverter_num": 0, "sequence": 0, "weight": 100.0}, {"inverter_num": 1, "sequence": 1, "weight": 100.0}]
    my_predbat.export_window_best = [{"start": my_predbat.minutes_now + 480, "end": my_predbat.minutes_now + 540}]
    far = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    my_predbat.export_window_best = [{"start": my_predbat.minutes_now + 60, "end": my_predbat.minutes_now + 120}]
    near = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    my_predbat.fleet_demand_sequence = []
    my_predbat.export_window_best = [{"start": my_predbat.minutes_now + 480, "end": my_predbat.minutes_now + 540}]
    unordered = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    # 96 five minute steps of 0.1 kWh with no solar before the export
    if abs(far.fleet_stage_info[0][3] - 9.6) > 1e-6 or near.fleet_stage_info[0][3] != 0.0 or unordered.fleet_stage_info[0][3] != 0.0:
        print("ERROR: The house should drain 9.6 kWh before an export 8 hours off and none before one 1 hour off or with no sequence, got {} {} {}".format(far.fleet_stage_info[0][3], near.fleet_stage_info[0][3], unordered.fleet_stage_info[0][3]))
        failed = True
    if far.rate_curves(10)[1] == near.rate_curves(10)[1] or near.rate_curves(10)[1] != unordered.rate_curves(10)[1]:
        print("ERROR: The drain should change the discharge curve only for the export that is far off with a sequence")
        failed = True
    my_predbat.export_window_best, my_predbat.fleet_demand_sequence = saved_drain
    if uneven_charge[75] > rate * 1.01:
        print("ERROR: With one inverter full only one inverter's charge rate should remain at 75%, got {} against {}".format(uneven_charge[75], rate))
        failed = True
    if off_charge != curves(False, [10.0, 0.4])[0] or off_discharge != curves(False, [10.0, 0.4])[1]:
        print("ERROR: The option off should not change the curves")
        failed = True
    if len(uneven_discharge) != len(plain_discharge) or uneven_discharge[101:] != plain_discharge[101:]:
        print("ERROR: The curve's rated rate and temperature cap entries should be kept")
        failed = True

    my_predbat.inverters, my_predbat.soc_kw, my_predbat.soc_max, my_predbat.battery_rate_max_charge, my_predbat.battery_rate_max_discharge, my_predbat.fleet_power_curves_enable = saved
    return failed


def test_fleet_power_curves_log(my_predbat):
    """
    Test the fleet power curve logging: the plain-language description of the limits, the one-time notice that the option is on,
    the per-plan limits line and the notice when the option is on but cannot be used
    """
    failed = False
    if describe_fleet_fractions({}) != "no limit" or describe_fleet_fractions({50: 1.0}) != "no limit":
        print("ERROR: No limit should be described as 'no limit'")
        failed = True
    described = describe_fleet_fractions({0: 0.0, 1: 0.0, 2: 0.0, 5: 0.317, 6: 0.3171, 20: 0.5})
    if described != "0-2% 0.0, 5-6% 0.32, 20% 0.5":
        print("ERROR: Unexpected description of the limits: {}".format(described))
        failed = True

    messages = []
    saved = (my_predbat.log, getattr(my_predbat, "prediction", None), my_predbat.inverters, getattr(my_predbat, "fleet_power_curves_enable", False), getattr(my_predbat, "fleet_power_curves_logged", False), my_predbat.fleet_power_curves_unused_logged)
    my_predbat.log = lambda text: messages.append(text)
    my_predbat.inverters = [SimpleNamespace(), SimpleNamespace()]

    my_predbat.fleet_power_curves_enable = False
    my_predbat.fleet_power_curves_logged = False
    my_predbat.prediction = SimpleNamespace(fleet_charge_fractions={}, fleet_discharge_fractions={})
    my_predbat.log_fleet_power_curves()
    if messages:
        print("ERROR: Nothing should be logged when the option is off, got {}".format(messages))
        failed = True

    my_predbat.fleet_power_curves_enable = True
    saved_sequence = my_predbat.fleet_demand_sequence
    my_predbat.fleet_demand_sequence = [{"inverter_num": 1, "sequence": 0, "weight": 100.0}]
    discharge = {0: 0.0, 1: 0.0}
    my_predbat.prediction = SimpleNamespace(
        fleet_charge_fractions={},
        fleet_discharge_fractions=discharge,
        fleet_soon_minutes=90,
        fleet_cache_stats=[1, 2],
        fleet_build_seconds=0.0012,
        fleet_stage_info=[(0, 0, True, 0.0, {}, discharge), (120, 120, False, 3.5, {}, {})],
    )
    my_predbat.log_fleet_power_curves()
    my_predbat.log_fleet_power_curves()
    notices = [message for message in messages if "enabled for 2 inverters" in message]
    limits = [message for message in messages if "from now: charging starts from the inverters as they are, house drain 0.0 kWh" in message and "charge limit no limit; discharge limit 0-1% 0.0" in message]
    later = [message for message in messages if "after charge windows ending" in message and "up to 120 minutes of charge" in message and "run down to reserve, house drain 3.5 kWh" in message]
    summary = [message for message in messages if "2 stretches" in message and "within 90 minutes" in message and "inverter 1 sequence 0 weight 100" in message and "2 curves built and 1 reused in 1.2 ms" in message]
    if len(notices) != 1 or len(limits) != 2 or len(later) != 2 or len(summary) != 2:
        print("ERROR: Expected one notice and a summary and a line for each stretch each plan run, got {}".format(messages))
        failed = True
    my_predbat.fleet_demand_sequence = saved_sequence

    del messages[:]
    my_predbat.prediction = SimpleNamespace(fleet_charge_fractions=None, fleet_discharge_fractions=None)
    my_predbat.fleet_power_curves_unused_logged = False
    for _ in range(3):
        my_predbat.log_fleet_power_curves()
    if len(messages) != 1 or "not in use" not in messages[0]:
        print("ERROR: Expected a not in use notice once, not every plan run, got {}".format(messages))
        failed = True

    my_predbat.log, my_predbat.prediction, my_predbat.inverters, my_predbat.fleet_power_curves_enable, my_predbat.fleet_power_curves_logged, my_predbat.fleet_power_curves_unused_logged = saved
    return failed


def test_fleet_demand_sequence(my_predbat):
    """
    Test the demand_discharge_sequence setting and the curves that use it: the validation of the setting, the order the house runs the fleet down
    in, the charge curve for a window that is a long way off, the time to the next window and the cache of derived curves
    """
    failed = False

    entries, warnings = parse_demand_sequence([{"inverter_num": 2, "sequence": 0}, {"inverter_num": 0, "sequence": 1, "weight": 75}], 3)
    if entries != [{"inverter_num": 2, "sequence": 0, "weight": 100.0}, {"inverter_num": 0, "sequence": 1, "weight": 75.0}] or warnings:
        print("ERROR: A valid demand sequence should be kept with a default weight of 100: {} {}".format(entries, warnings))
        failed = True
    entries, warnings = parse_demand_sequence([{"inverter_num": 0, "sequence": 0}, {"inverter_num": 5, "sequence": 0}, {"inverter_num": 1, "sequence": -1}, {"inverter_num": 2, "sequence": 1, "weight": 0}, {"inverter_num": 0, "sequence": 2}, "x"], 3)
    if entries != [{"inverter_num": 0, "sequence": 0, "weight": 100.0}] or len(warnings) != 5:
        print("ERROR: Invalid demand sequence entries should be skipped with a warning each: {} {}".format(entries, warnings))
        failed = True
    if parse_demand_sequence(None, 3) != ([], []) or parse_demand_sequence([], 3) != ([], []) or len(parse_demand_sequence("x", 3)[1]) != 1:
        print("ERROR: An empty demand sequence is not an error and one that is not a list is")
        failed = True

    # Three inverters at 8 kWh, the third supplying the house first and then the first two at 3:1
    inverters = [_inverter(8, 10, rate_kw=3.0), _inverter(8, 10, rate_kw=3.0), _inverter(8, 10, rate_kw=3.0)]
    sequence = [{"inverter_num": 2, "sequence": 0, "weight": 100}, {"inverter_num": 0, "sequence": 1, "weight": 75}, {"inverter_num": 1, "sequence": 1, "weight": 25}]
    for drain, expected in ((0.0, "0-3% 0.0"), (6.0, "0-3% 0.0, 4-43% 0.67"), (10.0, "0-3% 0.0, 4-7% 0.33, 8-46% 0.67")):
        _, discharge = derive_fleet_power_curves(inverters, 24, drain=drain, demand_sequence=sequence)
        if describe_fleet_fractions(discharge) != expected:
            print("ERROR: Draining {} kWh in sequence should give {} but got {}".format(drain, expected, describe_fleet_fractions(discharge)))
            failed = True
    # Inverter 1 is not listed: it is drained last, once the listed inverters are at reserve. Inverter 2 gives 7.6 kWh and inverter 0 the next 7.6,
    # so draining 16 kWh leaves inverter 1 supplying the other 0.8 kWh and holding 7.2 kWh, which is only one inverter's rate between 5% and 26%
    partial = [{"inverter_num": 2, "sequence": 0, "weight": 100}, {"inverter_num": 0, "sequence": 1, "weight": 75}]
    _, discharge = derive_fleet_power_curves(inverters, 24, drain=16.0, demand_sequence=partial)
    if describe_fleet_fractions(discharge) != "0-3% 0.0, 4-26% 0.33":
        print("ERROR: An inverter missing from the sequence should be drained last, got {}".format(describe_fleet_fractions(discharge)))
        failed = True
    # Draining more than the listed inverters hold takes the rest from the unlisted one, as listing it would
    _, listed_last = derive_fleet_power_curves(inverters, 24, drain=20.0, demand_sequence=sequence)
    _, unlisted_last = derive_fleet_power_curves(inverters, 24, drain=20.0, demand_sequence=partial)
    if describe_fleet_fractions(listed_last) != describe_fleet_fractions(unlisted_last):
        print("ERROR: Draining past the listed inverters should end as if the unlisted one were listed: {} against {}".format(describe_fleet_fractions(unlisted_last), describe_fleet_fractions(listed_last)))
        failed = True
    # Inverters at the same level share the drain by weight, and one that reaches reserve passes what it could not give to the other: draining 5 kWh
    # from 2 kWh and 8 kWh inverters at 50:50 gives 1.6 kWh from the first (to its 0.4 kWh reserve) and 3.4 kWh from the second, as draining them in turn does
    small = [_inverter(2, 10, rate_kw=3.0), _inverter(8, 10, rate_kw=3.0)]
    _, shared = derive_fleet_power_curves(small, 10, drain=5.0, demand_sequence=[{"inverter_num": 0, "sequence": 0, "weight": 50}, {"inverter_num": 1, "sequence": 0, "weight": 50}])
    _, in_turn = derive_fleet_power_curves(small, 10, drain=5.0, demand_sequence=[{"inverter_num": 0, "sequence": 0, "weight": 100}, {"inverter_num": 1, "sequence": 1, "weight": 100}])
    if describe_fleet_fractions(shared) != describe_fleet_fractions(in_turn):
        print("ERROR: A share the first inverter could not give should pass to the second, got {} against {} in turn".format(describe_fleet_fractions(shared), describe_fleet_fractions(in_turn)))
        failed = True
    moves = share_by_weight(3.0, [0.6, 3.6], [50.0, 50.0])
    if [round(move, 6) for move in moves] != [0.6, 2.4] or [round(move, 6) for move in share_by_weight(1.0, [0.6, 3.6], [50.0, 50.0])] != [0.5, 0.5] or share_by_weight(5.0, [0.6, 0.0], [50.0, 50.0]) != [0.6, 0.0]:
        print("ERROR: The drain should be shared by weight, passing on what an inverter cannot give and stopping when there is no room")
        failed = True
    _, without = derive_fleet_power_curves(inverters, 24, drain=6.0)
    _, none_listed = derive_fleet_power_curves(inverters, 24, drain=6.0, demand_sequence=[])
    if without != none_listed or describe_fleet_fractions(without) != "0-3% 0.0":
        print("ERROR: Without a demand sequence the fleet should be left where it is: {}".format(describe_fleet_fractions(without)))
        failed = True

    # A charge window a long way off starts from a fleet that has run down; one that is open or close starts from the state now
    inverters = [_inverter(5, 10, rate_kw=3.0), _inverter(5, 10, rate_kw=3.0), _inverter(8, 10, rate_kw=3.0)]
    for args, expected in (({}, "81-100% 0.67"), ({"charge_soon": False}, "no limit"), ({"charge_minutes": 120}, "no limit")):
        charge, _ = derive_fleet_power_curves(inverters, 18, **args)
        if describe_fleet_fractions(charge) != expected:
            print("ERROR: Charge curve for {} should be {} but got {}".format(args, expected, describe_fleet_fractions(charge)))
            failed = True

    windows = [{"start": 600, "end": 700}, {"start": 300, "end": 400}]
    if fleet_charge_opens_in(windows, 200) != 100 or fleet_charge_opens_in(windows, 350) != 0 or fleet_charge_opens_in(windows, 710) is not None or fleet_charge_opens_in(None, 0) is not None:
        print("ERROR: Unexpected time to the next window: {} {} {}".format(fleet_charge_opens_in(windows, 200), fleet_charge_opens_in(windows, 350), fleet_charge_opens_in(windows, 710)))
        failed = True

    cache = {}
    first = fleet_curves_cached(cache, inverters, 18, charge_soon=False)
    if fleet_curves_cached(cache, inverters, 18, charge_soon=False) is not first or len(cache) != 1:
        print("ERROR: The same inputs should give the cached curves")
        failed = True
    if fleet_curves_cached(cache, inverters, 18, charge_soon=True) is first or len(cache) != 2:
        print("ERROR: Different inputs should not share cached curves")
        failed = True
    inverters[0]["soc_kw"] = 6
    if fleet_curves_cached(cache, inverters, 18, charge_soon=False) is first:
        print("ERROR: A change in an inverter's SoC should not give cached curves")
        failed = True
    # The cache starts again once it is large, so that it cannot grow without limit as the SoC changes
    big_cache = {}
    for total in range(300):
        fleet_curves_cached(big_cache, inverters, total, charge_soon=False)
    if not 0 < len(big_cache) <= 257:
        print("ERROR: The cache of curves should be emptied once it holds more than 256, it holds {}".format(len(big_cache)))
        failed = True
    if first != derive_fleet_power_curves(inverters[:0] + [_inverter(5, 10, rate_kw=3.0), _inverter(5, 10, rate_kw=3.0), _inverter(8, 10, rate_kw=3.0)], 18, charge_soon=False):
        print("ERROR: Cached curves should be those that derive_fleet_power_curves gives")
        failed = True

    # The hits and builds are counted for the log
    stats = [0, 0]
    counted = {}
    fleet_curves_cached(counted, inverters, 18, stats=stats, charge_soon=False)
    fleet_curves_cached(counted, inverters, 18, stats=stats, charge_soon=False)
    fleet_curves_cached(counted, inverters, 18, stats=stats, charge_soon=True)
    if stats != [1, 2]:
        print("ERROR: Expected 1 reused and 2 built curves, got {}".format(stats))
        failed = True
    return failed


def test_fleet_static_cache(my_predbat):
    """
    A kernel context's shared static cache must not be used when the fleet's discharge curves depend on the load: with a demand sequence set the house drain
    before a far-off export comes from the load forecast, so marginal cost cells that differ in load would otherwise reuse the first cell's curves
    """
    available, required_failure = kernel_available()
    if not available:
        return required_failure
    state = snapshot_scenario_state(my_predbat)
    saved = (my_predbat.inverters, getattr(my_predbat, "fleet_power_curves_enable", False), getattr(my_predbat, "fleet_demand_sequence", []), my_predbat.prediction_kernel_enable)
    saved_windows = (getattr(my_predbat, "charge_window_best", None), getattr(my_predbat, "export_window_best", None))
    failed = required_failure
    try:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        rate = 2.6 / 60.0
        my_predbat.soc_max = 20.0
        my_predbat.soc_kw = 10.4
        my_predbat.inverters = [
            SimpleNamespace(soc_kw=10.0, soc_max=10.0, reserve=0.4, battery_rate_max_charge=rate, battery_rate_max_discharge=rate),
            SimpleNamespace(soc_kw=0.4, soc_max=10.0, reserve=0.4, battery_rate_max_charge=rate, battery_rate_max_discharge=rate),
        ]
        now = my_predbat.minutes_now
        my_predbat.charge_window_best = [{"start": now + 60, "end": now + 300, "average": 10.0}]
        my_predbat.export_window_best = [{"start": now + 600, "end": now + 720, "average": 20.0}]
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=0.0, load_kw=0.3)
        my_predbat.fleet_power_curves_enable = True
        my_predbat.prediction_kernel_enable = True
        for sequence, expect_shared in (([{"inverter_num": 1, "sequence": 0, "weight": 100.0}, {"inverter_num": 0, "sequence": 1, "weight": 100.0}], False), ([], True)):
            my_predbat.fleet_demand_sequence = sequence
            shared = {}
            Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step, kernel_static_cache=shared)
            if bool(shared) != expect_shared:
                print("ERROR: With demand sequence {} the static cache should {}be used, got {}".format(sequence, "" if expect_shared else "not ", "used" if shared else "unused"))
                failed = True
    finally:
        restore_scenario_state(my_predbat, state)
        my_predbat.charge_window_best, my_predbat.export_window_best = saved_windows
        my_predbat.inverters, my_predbat.fleet_power_curves_enable, my_predbat.fleet_demand_sequence, my_predbat.prediction_kernel_enable = saved
    return failed


def test_fleet_power_curves_kernel(my_predbat):
    """
    Test a whole prediction run with the option on: the staged curves change the result (the inverter that is full cannot take a charge and the one that is run down
    cannot supply an export alone), and the Python engine and the C++ kernel agree on it
    """
    available, required_failure = kernel_available()
    state = snapshot_scenario_state(my_predbat)
    saved = (my_predbat.inverters, getattr(my_predbat, "fleet_power_curves_enable", False), getattr(my_predbat, "fleet_demand_sequence", []), my_predbat.prediction_kernel_enable)
    limit_names = ("inverter_limit", "export_limit", "battery_rate_max_charge_dc", "charge_rate_now", "discharge_rate_now", "soc_max", "soc_kw", "reserve", "battery_rate_max_charge", "battery_rate_max_discharge", "battery_rate_max_export")
    saved_windows = (getattr(my_predbat, "charge_window_best", None), getattr(my_predbat, "export_window_best", None))
    saved_limits = {name: getattr(my_predbat, name) for name in limit_names if hasattr(my_predbat, name)}
    failed = required_failure
    try:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.io_confirmed_credit = {}
        rate = 2.6 / 60.0
        my_predbat.soc_max = 20.0
        my_predbat.soc_kw = 10.4
        my_predbat.reserve = 0.8
        my_predbat.battery_rate_max_charge = 2 * rate
        my_predbat.battery_rate_max_discharge = 2 * rate
        my_predbat.battery_rate_max_export = 2 * rate
        for name in ("inverter_limit", "export_limit", "battery_rate_max_charge_dc", "charge_rate_now", "discharge_rate_now"):
            setattr(my_predbat, name, 2 * rate)
        my_predbat.inverters = [
            SimpleNamespace(soc_kw=10.0, soc_max=10.0, reserve=0.4, battery_rate_max_charge=rate, battery_rate_max_discharge=rate),
            SimpleNamespace(soc_kw=0.4, soc_max=10.0, reserve=0.4, battery_rate_max_charge=rate, battery_rate_max_discharge=rate),
        ]
        my_predbat.fleet_demand_sequence = [{"inverter_num": 1, "sequence": 0, "weight": 100.0}, {"inverter_num": 0, "sequence": 1, "weight": 100.0}]
        now = my_predbat.minutes_now
        # A long charge window in which only the inverter that is run down can take the charge, so the fleet is level for the export after it
        charge_window = [{"start": now + 60, "end": now + 300, "average": 10.0}]
        export_window = [{"start": now + 330, "end": now + 450, "average": 20.0}]
        my_predbat.charge_window_best = [dict(window) for window in charge_window]
        my_predbat.export_window_best = [dict(window) for window in export_window]
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=0.0, load_kw=0.3)
        end_record = my_predbat.forecast_minutes

        results = {}
        for enable in (False, True):
            my_predbat.fleet_power_curves_enable = enable
            my_predbat.prediction_kernel_enable = False
            prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
            results[enable] = prediction.run_prediction([100.0], [dict(window) for window in charge_window], [dict(window) for window in export_window], [0.0], PV_SCENARIO_NOMINAL, end_record, save=None, cache=False, export_floor=False)
        if results[False][:10] == results[True][:10]:
            print("ERROR: The fleet curves should change a prediction with an inverter run down and a charge window then an export, got {}".format(results[True][:10]))
            failed = True

        if available:
            my_predbat.fleet_power_curves_enable = True
            failed |= dual_run("fleet_curves_staged", my_predbat, pv_step, pv10_step, load_step, load10_step, [100.0], [dict(window) for window in charge_window], [dict(window) for window in export_window], [0.0], PV_SCENARIO_NOMINAL, end_record)
            my_predbat.fleet_power_curves_enable = True
            failed |= dual_run("fleet_curves_staged_pv10", my_predbat, pv_step, pv10_step, load_step, load10_step, [100.0], [dict(window) for window in charge_window], [dict(window) for window in export_window], [0.0], 1, end_record)
    finally:
        restore_scenario_state(my_predbat, state)
        my_predbat.charge_window_best, my_predbat.export_window_best = saved_windows
        for name, value in saved_limits.items():
            setattr(my_predbat, name, value)
        my_predbat.inverters, my_predbat.fleet_power_curves_enable, my_predbat.fleet_demand_sequence, my_predbat.prediction_kernel_enable = saved
    return failed
