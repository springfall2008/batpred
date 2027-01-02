# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import copy
from datetime import timedelta

from tests.test_infra import reset_inverter
from const import EXPORT_LIMIT_DEFAULT_W, EXPORT_MODE_TARGET, EXPORT_MODE_FREEZE, EXPORT_LIMIT_IDLE, MINUTE_WATT
from utils import pack_export_limit
from utils import calc_percent_limit
from utils import dp3
from utils import services_send_power
from control_monitor import ControlMonitor, MODE_CHARGING, MODE_EXPORTING, GRACE_S


class ActiveTestInverter:
    def __init__(self, id, soc_kw, soc_max, now_utc):
        self.soc_target = -1
        # Read every minute, as Inverter leaves it for any type without a reading_interval_minutes_arg
        self.inv_reading_interval_s = None
        self.id = id
        self.isCharging = False
        self.isExporting = False
        self.pause_charge = False
        self.pause_discharge = False
        self.idle_charge_start = -1
        self.idle_charge_end = -1
        self.idle_discharge_start = -1
        self.idle_discharge_end = -1
        self.force_export = False
        self.discharge_start_time_minutes = -1
        self.discharge_end_time_minutes = -1
        self.immediate_charge_soc_target = -1
        self.immediate_discharge_soc_target = -1
        self.immediate_charge_soc_freeze = False
        self.immediate_discharge_soc_freeze = False
        self.immediate_charge_power = None
        self.immediate_discharge_power = None
        self.charge_start_time_minutes = -1
        self.charge_end_time_minutes = -1
        self.charge_rate = 1000
        self.discharge_rate = 1000
        self.charge_time_enable = False
        self.in_calibration = False
        self.inv_charge_discharge_with_rate = False
        self.inv_can_span_midnight = True
        self.inv_has_target_soc = True
        self.inv_has_charge_enable_time = True
        self.inv_has_timed_pause = True
        self.current_hold_cycle_calls = []
        self.current_holds_released_directions = []
        self.battery_target_calls = []
        self.ems_discharge_slot_resets = 0
        self.inv_reserve_above_soc_charges_from_grid = False
        self.inv_reserve_full_only_above_80 = False
        self.inv_reserve_via_discharge_rate = False
        self.reserve_hold_active = False
        self.inv_hold_in_charge_window = False
        self.inv_hold_blocks_solar = False
        self.charge_window_hold_active = False
        self.inv_explicit_inverter_mode = False
        self.explicit_mode = None
        self.inv_has_discharge_enable_time = True
        self.inv_has_ge_eco_toggle = False
        self.inv_has_ge_inverter_mode = False
        self.soc_kw = soc_kw
        self.soc_max = soc_max
        self.soc_percent = calc_percent_limit(soc_kw, soc_max)
        self.battery_rate_max_charge = 1 / 60.0
        self.battery_rate_max_charge_dc = 1 / 60.0
        self.battery_rate_max_discharge = 1 / 60.0
        self.battery_rate_max_export = 1 / 60.0
        self.reserve_max = 100.0
        self.now_utc = now_utc
        self.midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.count_register_writes = 0
        self.charge_window = []
        self.charge_limits = []
        self.export_window = []
        self.export_limits = []
        self.inv_support_discharge_freeze = True
        self.inv_support_charge_freeze = True
        self.inv_support_feedin_first = False
        self.inv_battery_export_permitted = True
        self.inv_min_export_minutes = 5
        self.inv_reserve_full_only_above_80 = False
        self.inv_has_reserve_soc = True
        self.current_charge_limit = 0
        self.charge_rate_now = 1000
        self.discharge_rate_now = 1000
        self.charge_rate_is_zero = False
        self.discharge_rate_is_zero = False
        self.balance_ceiling_charge = None
        self.balance_ceiling_discharge = None
        self.battery_rate_min = 0
        self.inverter_limit = 1000
        self.export_limit = 1000
        self.pv_power = 0
        self.load_power = 0
        self.battery_power = 0
        self.grid_power = 0
        self.reserve_percent = 0
        self.reserve = 0
        self.reserve_last = -1
        self.reserve_current = 0
        self.reserve_percent = 0
        self.reserve_percent_current = 0
        self.battery_temperature = 20
        # What adjust_discharge_rate() / adjust_force_export() report, so a test can make a write fail
        self.discharge_rate_write_ok = True
        self.force_export_result = None

    def find_battery_size(self):
        return self.soc_max * 0.90

    def refresh_config(self, quiet=False):
        """
        No-op stand-in for Inverter.refresh_config().

        The real one re-reads runtime config on each cycle now that the Inverter objects persist;
        this double carries no config, so there is nothing to re-read.
        """
        pass

    def update_status(self, minutes_now, quiet=False):
        pass

    def find_rate_grid_samples(self, discharge=False, days=None):
        """No rate grid history (the grids gather evidence every cycle, auto mode or not)."""
        return None

    def get_current_charge_rate(self):
        return self.charge_rate

    def disable_charge_window(self):
        self.charge_time_enable = False

    def adjust_charge_window(self, charge_start_time, charge_end_time, minutes_now):
        self.charge_start_time_minutes = (charge_start_time - self.midnight_utc).total_seconds() / 60
        self.charge_end_time_minutes = (charge_end_time - self.midnight_utc).total_seconds() / 60
        self.charge_time_enable = True
        # print("Charge start_time {} charge_end_time {}".format(self.charge_start_time_minutes, self.charge_end_time_minutes))

    def adjust_charge_immediate(self, target_soc, freeze=False):
        self.immediate_charge_soc_target = target_soc
        self.immediate_charge_soc_freeze = freeze
        # The {power} the real service call would carry: the rate stored when it is made (#5252)
        if target_soc > 0:
            self.immediate_charge_power = self.charge_rate

    def adjust_export_immediate(self, target_soc, freeze=False):
        self.immediate_discharge_soc_target = target_soc
        self.immediate_discharge_soc_freeze = freeze
        if target_soc < 100:
            self.immediate_discharge_power = self.discharge_rate

    def adjust_force_export(self, force_export, new_start_time=None, new_end_time=None, discharge_rate_limit=None):
        self.force_export = force_export
        if new_start_time is not None:
            delta = new_start_time - self.midnight_utc
            self.discharge_start_time_minutes = delta.total_seconds() / 60
        if new_end_time is not None:
            delta = new_end_time - self.midnight_utc
            self.discharge_end_time_minutes = delta.total_seconds() / 60
        # print("Force export {} start_time {} end_time {}".format(self.force_export, self.discharge_start_time_minutes, self.discharge_end_time_minutes))
        return self.force_export_result

    def adjust_idle_time(self, charge_start=None, charge_end=None, discharge_start=None, discharge_end=None):
        self.idle_charge_start = charge_start
        self.idle_charge_end = charge_end
        self.idle_discharge_start = discharge_start
        self.idle_discharge_end = discharge_end

    def ems_discharge_slot_reset(self):
        """Count the calls, so a test can see when execute_plan() asks for the EMS discharge slot to be put back."""
        self.ems_discharge_slot_resets += 1

    def adjust_inverter_mode(self, force_export, changed_start_end=False):
        self.force_export = force_export
        self.changed_start_end = changed_start_end

    def set_explicit_mode(self, mode):
        """Mirror Inverter.set_explicit_mode(): keep the mode, for a type that is told it."""
        if self.inv_explicit_inverter_mode:
            self.explicit_mode = mode

    def adjust_reserve(self, reserve):
        self.reserve_last = reserve
        self.reserve_current = max(reserve, self.reserve)
        self.reserve_percent_current = calc_percent_limit(self.reserve_current, self.soc_max)

    def adjust_pause_mode(self, pause_charge=False, pause_discharge=False):
        self.pause_charge = pause_charge
        self.pause_discharge = pause_discharge

    def adjust_battery_target(self, soc, isCharging=False, isExporting=False, isFreezeCharge=False):
        self.soc_target = soc
        self.isFreezeCharge = isFreezeCharge
        # Every write this cycle, so a test can see the freeze flag even when a later write resets the target
        self.battery_target_calls.append((soc, isFreezeCharge))
        self.current_charge_limit = soc
        self.isCharging = isCharging
        self.isExporting = isExporting

    def start_current_hold_cycle(self):
        """Mirror Inverter.start_current_hold_cycle(); recorded so tests can check execute_plan() brackets every cycle."""
        self.current_hold_cycle_calls.append("start")

    def end_current_hold_cycle(self, rate_pass_writes=(), read_only=False):
        """Mirror Inverter.end_current_hold_cycle(); recorded likewise, with what execute_plan() told it."""
        self.current_hold_cycle_calls.append("end")
        self.current_hold_cycle_end_args = (set(rate_pass_writes), read_only)

    def release_current_holds(self, directions=("charge", "discharge")):
        """Mirror Inverter.release_current_holds(), called by the reset and calibration paths."""
        self.current_hold_cycle_calls.append("release")
        self.current_holds_released_directions.extend(directions)

    def adjust_charge_rate(self, charge_rate, notify=True):
        self.charge_rate = charge_rate
        self.charge_rate_now = charge_rate
        # Mirrors the real signature so tests can assert that balancing writes stay silent
        self.charge_rate_notify = notify

    def limit_export_rate(self, watts):
        """Use a one-watt minimum for the test inverter."""
        return watts

    def adjust_discharge_rate(self, discharge_rate, notify=True, strict_limit=False):
        self.discharge_rate = discharge_rate
        self.discharge_rate_now = discharge_rate
        self.discharge_rate_notify = notify
        self.discharge_rate_strict = strict_limit
        return self.discharge_rate_write_ok


# Expected rates must be worked out the way execute.py writes them: apply_inverter_rates() truncates with int(), floating point
# included, so 5200 * 0.7 / 2 (1819.9999999999998) is written as 1819, not 1820. Expect the truncated value, or choose inputs that
# give exact values such as a power fraction of 0.5.
def run_execute_test(
    my_predbat,
    name,
    charge_window_best=None,
    charge_limit_best=None,
    export_window_best=None,
    export_limits_best=None,
    car_slot=None,
    car_charging_now=False,
    car_cancelled_for_export=None,
    soc_kw=0,
    soc_max=10,
    soc_max_array=None,
    car_charging_from_battery=False,
    car_energy_reported_load=True,
    read_only=False,
    set_read_only_axle=False,
    set_soc_enable=True,
    set_charge_window=False,
    set_export_window=False,
    set_charge_low_power=False,
    set_export_low_power=False,
    charge_low_power_margin=10,
    assert_charge_time_enable=False,
    assert_charge_time_enable_array=None,
    assert_force_export=False,
    assert_pause_charge=False,
    assert_pause_charge_array=None,
    assert_pause_discharge=False,
    assert_pause_discharge_array=None,
    assert_status="Demand",
    assert_status_extra=None,
    assert_charge_start_time_minutes=-1,
    assert_charge_end_time_minutes=-1,
    assert_charge_start_time_minutes_array=None,
    assert_charge_end_time_minutes_array=None,
    assert_discharge_start_time_minutes=-1,
    assert_discharge_end_time_minutes=-1,
    inverter_charge_time_minutes_start=-1,
    inverter_charge_time_minutes_end=-1,
    assert_charge_rate=None,
    assert_discharge_rate=None,
    assert_charge_rate_array=None,
    assert_discharge_rate_array=None,
    assert_reserve=0,
    assert_soc_target=100,
    assert_soc_target_array=None,
    assert_immediate_charge_soc_target_array=None,
    assert_immediate_discharge_soc_target_array=None,
    assert_is_charging=None,
    in_calibration=False,
    in_calibration_array=None,
    set_discharge_during_charge=True,
    assert_immediate_soc_target=None,
    assert_immediate_soc_target_array=None,
    set_reserve_enable=True,
    has_timed_pause=True,
    has_timed_pause_array=None,
    reserve_above_soc_charges_from_grid=False,
    reserve_full_only_above_80=False,
    reserve_via_discharge_rate=False,
    hold_in_charge_window=False,
    has_target_soc=True,
    has_charge_enable_time=True,
    has_ge_eco_toggle=False,
    inverter_hybrid=False,
    battery_max_rate=1000,
    battery_max_export_rate=None,
    battery_max_rate_array=None,
    battery_max_export_rate_array=None,
    minutes_now=12 * 60,
    update_plan=False,
    reserve=1,
    soc_kw_array=None,
    reserve_max=100,
    reserve_max_array=None,
    assert_reserve_array=None,
    car_soc=0,
    battery_temperature=20,
    assert_immediate_charge_soc_freeze_array=None,
    pv_forecast=0.0,
    set_charge_freeze_only=False,
    inverter_discharge_time_minutes_start=None,
    inverter_discharge_time_minutes_end=None,
    assert_battery_target_freeze=None,
):
    if assert_immediate_charge_soc_freeze_array is None:
        assert_immediate_charge_soc_freeze_array = []
    if car_slot is None:
        car_slot = []
    if export_limits_best is None:
        export_limits_best = []
    if export_window_best is None:
        export_window_best = []
    if charge_limit_best is None:
        charge_limit_best = []
    if charge_window_best is None:
        charge_window_best = []
    print("> Run scenario {}".format(name))
    my_predbat.log("> Run scenario {}".format(name))
    failed = False
    my_predbat.set_read_only = read_only
    my_predbat.set_read_only_axle = set_read_only_axle
    my_predbat.car_charging_slots = [car_slot]
    my_predbat.car_charging_now = [car_charging_now]
    my_predbat.car_cancelled_for_export = car_cancelled_for_export or {}
    my_predbat.num_cars = 1
    my_predbat.inverter_hybrid = inverter_hybrid
    my_predbat.set_charge_low_power = set_charge_low_power
    my_predbat.set_export_low_power = set_export_low_power
    my_predbat.charge_low_power_margin = charge_low_power_margin
    my_predbat.minutes_now = minutes_now
    my_predbat.battery_temperature_charge_curve = {20: 1.0, 10: 0.5, 9: 0.5, 8: 0.5, 7: 0.5, 6: 0.3, 5: 0.3, 4: 0.3, 3: 0.262, 2: 0.1, 1: 0.1, 0: 0}
    # Flat PV forecast of pv_forecast kW, reset every scenario so a solar run does not leak into the next one
    my_predbat.pv_forecast_minute = {minute: pv_forecast / 60.0 for minute in range(minutes_now, minutes_now + my_predbat.forecast_minutes)}

    charge_window_best = charge_window_best.copy()
    charge_limit_best = charge_limit_best.copy()
    export_window_best = export_window_best.copy()
    export_limits_best = export_limits_best.copy()

    if assert_immediate_soc_target is None:
        assert_immediate_soc_target = assert_soc_target
    if assert_charge_rate is None:
        assert_charge_rate = battery_max_rate
    if assert_discharge_rate is None:
        assert_discharge_rate = battery_max_rate
    if battery_max_export_rate is None:
        battery_max_export_rate = battery_max_rate
    # Mirror the scalar fallback for the arrays: a per-inverter rate ceiling with no explicit
    # export array means the export ceiling follows it, exactly as battery_max_export_rate
    # follows battery_max_rate above.
    if battery_max_export_rate_array is None and battery_max_rate_array is not None:
        battery_max_export_rate_array = list(battery_max_rate_array)

    total_inverters = len(my_predbat.inverters)
    # Fleet totals are summed from the per-inverter values rather than assumed uniform, so a
    # heterogeneous fleet still satisfies the Predbat-level sanity checks below.
    if battery_max_rate_array:
        fleet_rate_w = sum(battery_max_rate_array)
    else:
        fleet_rate_w = battery_max_rate * total_inverters
    if battery_max_export_rate_array:
        fleet_export_w = sum(battery_max_export_rate_array)
    else:
        fleet_export_w = battery_max_export_rate * total_inverters
    my_predbat.battery_rate_max_charge = fleet_rate_w / 1000.0 / 60.0
    my_predbat.battery_rate_max_charge_dc = fleet_rate_w / 1000.0 / 60.0
    my_predbat.battery_rate_max_discharge = fleet_rate_w / 1000.0 / 60.0
    my_predbat.battery_rate_max_export = fleet_export_w / 1000.0 / 60.0
    my_predbat.set_reserve_enable = set_reserve_enable
    for inverter in my_predbat.inverters:
        inverter.charge_start_time_minutes = inverter_charge_time_minutes_start
        inverter.charge_end_time_minutes = inverter_charge_time_minutes_end
        if inverter_discharge_time_minutes_start is not None:
            inverter.discharge_start_time_minutes = inverter_discharge_time_minutes_start
        if inverter_discharge_time_minutes_end is not None:
            inverter.discharge_end_time_minutes = inverter_discharge_time_minutes_end
        # Reset the immediate-control sentinels so a scenario that doesn't call
        # adjust_charge_immediate()/adjust_export_immediate() this cycle reads as "untouched" (-1)
        # rather than inheriting whatever the previous scenario in this run happened to leave behind.
        inverter.immediate_charge_soc_target = -1
        inverter.immediate_discharge_soc_target = -1
        inverter.immediate_charge_power = None
        inverter.immediate_discharge_power = None
        if soc_kw_array:
            inverter.soc_kw = soc_kw_array[inverter.id]
        else:
            inverter.soc_kw = soc_kw / total_inverters
        inverter.soc_max = soc_max_array[inverter.id] if soc_max_array else soc_max / total_inverters
        inverter.soc_percent = calc_percent_limit(inverter.soc_kw, inverter.soc_max)
        inverter.in_calibration = in_calibration_array[inverter.id] if in_calibration_array else in_calibration
        inv_rate_w = battery_max_rate_array[inverter.id] if battery_max_rate_array else battery_max_rate
        inv_export_w = battery_max_export_rate_array[inverter.id] if battery_max_export_rate_array else battery_max_export_rate
        inverter.battery_rate_max_charge = inv_rate_w / 1000.0 / 60.0
        inverter.battery_rate_max_charge_dc = inv_rate_w / 1000.0 / 60.0
        inverter.battery_rate_max_discharge = inv_rate_w / 1000.0 / 60.0
        inverter.battery_rate_max_export = inv_export_w / 1000.0 / 60.0
        inverter.inv_has_timed_pause = has_timed_pause_array[inverter.id] if has_timed_pause_array else has_timed_pause
        inverter.inv_reserve_above_soc_charges_from_grid = reserve_above_soc_charges_from_grid
        inverter.inv_reserve_full_only_above_80 = reserve_full_only_above_80
        inverter.inv_reserve_via_discharge_rate = reserve_via_discharge_rate
        inverter.inv_hold_in_charge_window = hold_in_charge_window
        inverter.inv_has_target_soc = has_target_soc
        inverter.inv_has_charge_enable_time = has_charge_enable_time
        inverter.inv_has_ge_eco_toggle = has_ge_eco_toggle
        reserve_kwh = reserve / total_inverters
        reserve_percent = calc_percent_limit(reserve_kwh, inverter.soc_max)
        inverter.reserve_percent = reserve_percent
        inverter.reserve_current = reserve_percent
        inverter.reserve_percent_current = reserve_percent
        inverter.reserve = reserve_kwh
        inverter.reserve_max = reserve_max_array[inverter.id] if reserve_max_array else reserve_max
        inverter.battery_temperature = battery_temperature

    # fetch_inverter_data() only ever narrows the freeze capability flags (it sets them False for an
    # inverter that doesn't support freeze, and never widens them back), matching production where
    # fetch_config_options() re-derives them from raw config every cycle before fetch_inverter_data()
    # runs. This helper calls fetch_inverter_data() directly and is reused across many scenarios in
    # one process, so re-derive them here too - otherwise a narrowing from an earlier scenario (e.g.
    # one using an inverter with no freeze support) leaks forward into every later scenario, making
    # results depend on test ordering.
    my_predbat.set_charge_freeze = my_predbat.get_arg("set_charge_freeze")
    my_predbat.set_export_freeze = my_predbat.get_arg("set_export_freeze")
    my_predbat.set_export_freeze_only = my_predbat.get_arg("set_export_freeze_only")
    my_predbat.set_charge_freeze_only = set_charge_freeze_only

    my_predbat.fetch_inverter_data()

    if my_predbat.soc_kw != soc_kw:
        print("ERROR: Predbat level SOC should be {} got {}".format(soc_kw, my_predbat.soc_kw))
        failed = True
    if my_predbat.soc_percent != calc_percent_limit(my_predbat.soc_kw, my_predbat.soc_max):
        print("ERROR: Predbat level SOC percent should be {} got {}".format(calc_percent_limit(my_predbat.soc_kw, my_predbat.soc_max), my_predbat.soc_percent))
        failed = True
    if my_predbat.soc_max != soc_max:
        print("ERROR: Predbat level SOC max should be {} got {}".format(soc_max, my_predbat.soc_max))
        failed = True

    my_predbat.charge_window_best = charge_window_best
    my_predbat.charge_limit_best = charge_limit_best
    my_predbat.export_window_best = export_window_best
    my_predbat.export_limits_best = export_limits_best
    my_predbat.set_charge_window = set_charge_window
    my_predbat.set_export_window = set_export_window
    my_predbat.set_soc_enable = set_soc_enable
    my_predbat.set_reserve_enable = set_reserve_enable
    my_predbat.set_reserve_hold = True
    my_predbat.set_export_freeze = True
    my_predbat.set_discharge_during_charge = set_discharge_during_charge
    my_predbat.car_charging_from_battery = car_charging_from_battery
    my_predbat.car_energy_reported_load = car_energy_reported_load
    my_predbat.car_charging_soc[0] = car_soc

    # Shift on plan?
    if update_plan:
        my_predbat.plan_last_updated = my_predbat.now_utc
        my_predbat.args["threads"] = 0
        my_predbat.calculate_plan(recompute=False)

    for inverter in my_predbat.inverters:
        inverter.current_hold_cycle_calls = []
        inverter.battery_target_calls = []
        inverter.ems_discharge_slot_resets = 0
    status, status_extra = my_predbat.execute_plan()

    if assert_status_extra is not None and assert_status_extra != status_extra:
        print("ERROR: status_extra should be {!r} got {!r}".format(assert_status_extra, status_extra))
        failed = True

    for inverter in my_predbat.inverters:
        if assert_status != status:
            print("ERROR: Inverter {} status should be {} got {}".format(inverter.id, assert_status, status))
            failed = True
        # Every cycle brackets its 0 A current holds once, whatever path it takes, releasing unrenewed holds before the rates are applied (#5972)
        hold_calls = [call for call in inverter.current_hold_cycle_calls if call != "release"]
        if hold_calls != ["start", "end"]:
            print("ERROR: Inverter {} current hold cycle should be start then end once per execute_plan, got {}".format(inverter.id, inverter.current_hold_cycle_calls))
            failed = True
        # The end of the cycle is told which directions the rate pass writes, and that read-only writes nothing (#5972)
        if hold_calls == ["start", "end"]:
            rate_pass_writes, read_only = inverter.current_hold_cycle_end_args
            calibrating_fleet = any(inv.in_calibration for inv in my_predbat.inverters)
            if read_only != my_predbat.set_read_only:
                print("ERROR: Inverter {} end_current_hold_cycle read_only should be {} got {}".format(inverter.id, my_predbat.set_read_only, read_only))
                failed = True
            if my_predbat.set_read_only or calibrating_fleet:
                expect_writes = set()
            elif my_predbat.set_charge_window or my_predbat.set_export_window:
                expect_writes = {"charge", "discharge"}
            else:
                # Monitor / SoC-only: only the rates something claimed are written
                entry = my_predbat.inverter_rate_intent.get(inverter.id, {})
                expect_writes = {direction for direction in ("charge", "discharge") if entry.get(direction + "_rate", None) is not None}
            if rate_pass_writes != expect_writes:
                print("ERROR: Inverter {} end_current_hold_cycle rate_pass_writes should be {} got {}".format(inverter.id, expect_writes, rate_pass_writes))
                failed = True
        # An EMS's discharge slot is put back every cycle Predbat controls the windows, and never when read only,
        # calibrating or only monitoring
        in_control = not my_predbat.set_read_only and not any(inv.in_calibration for inv in my_predbat.inverters) and (my_predbat.set_charge_window or my_predbat.set_export_window)
        if inverter.ems_discharge_slot_resets != (1 if in_control else 0):
            print("ERROR: Inverter {} EMS discharge slot resets should be {} got {}".format(inverter.id, 1 if in_control else 0, inverter.ems_discharge_slot_resets))
            failed = True
        # Calibration runs at full rate, so it releases every inverter's holds before writing (#5972)
        calibrating_now = any(inv.in_calibration for inv in my_predbat.inverters) and not my_predbat.set_read_only
        calls = inverter.current_hold_cycle_calls
        if calibrating_now and not (all(call in calls for call in ("start", "release", "end")) and calls.index("start") < calls.index("release") < calls.index("end")):
            print("ERROR: Inverter {} calibration should release current holds within the cycle, got {}".format(inverter.id, inverter.current_hold_cycle_calls))
            failed = True
        inv_assert_charge_time_enable = assert_charge_time_enable_array[inverter.id] if assert_charge_time_enable_array else assert_charge_time_enable
        if inv_assert_charge_time_enable != inverter.charge_time_enable:
            print("ERROR: Inverter {} Charge time enable should be {} got {}".format(inverter.id, inv_assert_charge_time_enable, inverter.charge_time_enable))
            failed = True
        if assert_force_export != inverter.force_export:
            print("ERROR: Inverter {} Force discharge should be {} got {}".format(inverter.id, assert_force_export, inverter.force_export))
            failed = True
        inv_assert_pause_charge = assert_pause_charge_array[inverter.id] if assert_pause_charge_array else assert_pause_charge
        if inv_assert_pause_charge != inverter.pause_charge:
            print("ERROR: Inverter {} Pause charge should be {} got {}".format(inverter.id, inv_assert_pause_charge, inverter.pause_charge))
            failed = True
        inv_assert_pause_discharge = assert_pause_discharge_array[inverter.id] if assert_pause_discharge_array else assert_pause_discharge
        if inv_assert_pause_discharge != inverter.pause_discharge:
            print("ERROR: Inverter {} Pause discharge should be {} got {}".format(inverter.id, inv_assert_pause_discharge, inverter.pause_discharge))
            failed = True
        if assert_charge_start_time_minutes_array:
            if assert_charge_start_time_minutes_array[inverter.id] != inverter.charge_start_time_minutes:
                print("ERROR: Inverter {} Charge start time should be {} got {}".format(inverter.id, assert_charge_start_time_minutes_array[inverter.id], inverter.charge_start_time_minutes))
                failed = True
        elif inv_assert_charge_time_enable and assert_charge_start_time_minutes != inverter.charge_start_time_minutes:
            print("ERROR: Inverter {} Charge start time should be {} got {}".format(inverter.id, assert_charge_start_time_minutes, inverter.charge_start_time_minutes))
            failed = True
        if assert_charge_end_time_minutes_array:
            if assert_charge_end_time_minutes_array[inverter.id] != inverter.charge_end_time_minutes:
                print("ERROR: Inverter {} Charge end time should be {} got {}".format(inverter.id, assert_charge_end_time_minutes_array[inverter.id], inverter.charge_end_time_minutes))
                failed = True
        elif inv_assert_charge_time_enable and assert_charge_end_time_minutes != inverter.charge_end_time_minutes:
            print("ERROR: Inverter {} Charge end time should be {} got {}".format(inverter.id, assert_charge_end_time_minutes, inverter.charge_end_time_minutes))
            failed = True
        if assert_force_export and assert_discharge_start_time_minutes != inverter.discharge_start_time_minutes:
            print("ERROR: Inverter {} Discharge start time should be {} got {}".format(inverter.id, assert_discharge_start_time_minutes, inverter.discharge_start_time_minutes))
            failed = True
        if assert_force_export and assert_discharge_end_time_minutes != inverter.discharge_end_time_minutes:
            print("ERROR: Inverter {} Discharge end time should be {} got {}".format(inverter.id, assert_discharge_end_time_minutes, inverter.discharge_end_time_minutes))
            failed = True
        expect_charge_rate = assert_charge_rate_array[inverter.id] if assert_charge_rate_array else assert_charge_rate
        expect_discharge_rate = assert_discharge_rate_array[inverter.id] if assert_discharge_rate_array else assert_discharge_rate
        if expect_charge_rate != inverter.charge_rate:
            print("ERROR: Inverter {} Charge rate should be {} got {}".format(inverter.id, expect_charge_rate, inverter.charge_rate))
            failed = True
        if expect_discharge_rate != inverter.discharge_rate:
            print("ERROR: Inverter {} Discharge rate should be {} got {}".format(inverter.id, expect_discharge_rate, inverter.discharge_rate))
            failed = True
        inv_assert_reserve = assert_reserve_array[inverter.id] if assert_reserve_array else assert_reserve
        if inv_assert_reserve != inverter.reserve_last:
            print("ERROR: Inverter {} Reserve should be {} got {}".format(inverter.id, inv_assert_reserve, inverter.reserve_last))
            failed = True
        if assert_soc_target_array:
            assert_soc_target = assert_soc_target_array[inverter.id]
        if assert_soc_target != inverter.soc_target:
            print("ERROR: Inverter {} SOC target should be {} got {}".format(inverter.id, assert_soc_target, inverter.soc_target))
            failed = True
        # A freeze charge must reach adjust_battery_target() flagged as one: at a SoC reading 100% a current-controlled
        # inverter (Solis GS) otherwise takes it for a 100% charge target and releases its 0 A hold (#6501)
        if assert_battery_target_freeze is not None:
            freeze_flags = [freeze for _, freeze in inverter.battery_target_calls]
            if not freeze_flags or any(freeze != assert_battery_target_freeze for freeze in freeze_flags):
                print("ERROR: Inverter {} adjust_battery_target isFreezeCharge should be {} on every write got {}".format(inverter.id, assert_battery_target_freeze, inverter.battery_target_calls))
                failed = True

        if assert_immediate_soc_target_array:
            assert_immediate_soc_target = assert_immediate_soc_target_array[inverter.id]

        if assert_immediate_charge_soc_target_array:
            assert_soc_target_force = assert_immediate_charge_soc_target_array[inverter.id]
        else:
            charging_immediate_statuses = ["Charging", "Charging, Hold for car", "Hold charging", "Freeze charging", "Hold charging, Hold for iBoost", "Hold charging, Hold for car", "Freeze charging, Hold for iBoost", "Hold for car", "Hold for iBoost"]
            exporting_statuses = ["Exporting", "Freeze exporting"]
            status_base = assert_status.split(" [")[0]
            if assert_status in charging_immediate_statuses:
                assert_soc_target_force = assert_immediate_soc_target
            elif any(s in status_base for s in exporting_statuses):
                # Untouched (-1), not the charge-stop's target: while exporting the charge-off block
                # is skipped, since adjust_export_immediate() already stopped charging as part of
                # starting the export (GH#4165, GH#4641).
                assert_soc_target_force = -1
            else:
                assert_soc_target_force = 0
            if not set_charge_window:
                assert_soc_target_force = -1
        if inverter.immediate_charge_soc_target != assert_soc_target_force:
            print("ERROR: Inverter {} Immediate charge SOC target should be {} got {}".format(inverter.id, assert_soc_target_force, inverter.immediate_charge_soc_target))
            failed = True
        if assert_immediate_charge_soc_freeze_array:
            if inverter.immediate_charge_soc_freeze != assert_immediate_charge_soc_freeze_array[inverter.id]:
                print("ERROR: Inverter {} Immediate charge SOC freeze should be {} got {}".format(inverter.id, assert_immediate_charge_soc_freeze_array[inverter.id], inverter.immediate_charge_soc_freeze))
                failed = True
        elif assert_status in ["Freeze charging"] and inverter.immediate_charge_soc_freeze is not True:
            print("ERROR: Inverter {} Immediate charge SOC freeze should be True got {}".format(inverter.id, inverter.immediate_charge_soc_freeze))
            failed = True
        if assert_immediate_discharge_soc_target_array:
            assert_soc_target_force_dis = assert_immediate_discharge_soc_target_array[inverter.id]
        else:
            assert_soc_target_force_dis = assert_immediate_soc_target if assert_status in ["Exporting", "Freeze exporting"] else 100
            if not set_export_window:
                assert_soc_target_force_dis = -1
        if inverter.immediate_discharge_soc_target != assert_soc_target_force_dis:
            print("ERROR: Inverter {} Immediate export SOC target should be {} got {}".format(inverter.id, assert_soc_target_force_dis, inverter.immediate_discharge_soc_target))
            failed = True
        if assert_status in ["Freeze exporting"] and inverter.immediate_discharge_soc_freeze is not True:
            print("ERROR: Inverter {} Immediate export SOC freeze should be True got {}".format(inverter.id, inverter.immediate_discharge_soc_freeze))
            failed = True
        # A service-driven inverter is sent {power} in the same cycle the rate is planned, so it must be
        # the rate this cycle writes - not the previous cycle's (#5252). Without a {power} service the
        # immediate calls stay in the loop, ahead of the rate writes, as they always were
        send_charge_power = services_send_power(my_predbat.args, "charge")
        send_discharge_power = services_send_power(my_predbat.args, "discharge")
        if send_charge_power and inverter.immediate_charge_power is not None and inverter.immediate_charge_power != inverter.charge_rate:
            print("ERROR: Inverter {} charge service power {} should match this cycle's charge rate {}".format(inverter.id, inverter.immediate_charge_power, inverter.charge_rate))
            failed = True
        if send_discharge_power and inverter.immediate_discharge_power is not None and inverter.immediate_discharge_power != inverter.discharge_rate:
            print("ERROR: Inverter {} export service power {} should match this cycle's discharge rate {}".format(inverter.id, inverter.immediate_discharge_power, inverter.discharge_rate))
            failed = True

    # Validate isCharging binary sensor state: must be True for any charging status (Freeze charging, Hold charging, Charging variants)
    charging_statuses = ["Charging", "Freeze charging", "Hold charging"]
    expected_is_charging = assert_is_charging if assert_is_charging is not None else any(s in assert_status for s in charging_statuses)
    if my_predbat.isCharging != expected_is_charging:
        print("ERROR: isCharging should be {} for status '{}' got {}".format(expected_is_charging, assert_status, my_predbat.isCharging))
        failed = True

    # Validate isExporting binary sensor state: must be True for any exporting status (Exporting, Freeze exporting variants)
    # Use only the base status (before any " [...]" suffix) to avoid "Freeze exporting" matching "Demand [Freeze exporting]"
    exporting_statuses = ["Exporting", "Freeze exporting"]
    status_base = assert_status.split(" [")[0]
    expected_is_exporting = any(s in status_base for s in exporting_statuses)
    if my_predbat.isExporting != expected_is_exporting:
        print("ERROR: isExporting should be {} for status '{}' got {}".format(expected_is_exporting, assert_status, my_predbat.isExporting))
        failed = True

    # Validate the export_status attribute published alongside it: active export (stored capacity being sold)
    # and freeze export (solar surplus only) are otherwise indistinguishable to the UI (#5125).
    # Spelt out as literals rather than imported from const: these strings are published on an HA entity,
    # so a user automation reading them breaks if they are renamed, constant or not.
    expected_export_status = "none"
    if expected_is_exporting:
        expected_export_status = "freeze" if "Freeze exporting" in status_base else "target"
    published_export_status = my_predbat.dashboard_values.get("binary_sensor." + my_predbat.prefix + "_exporting", {}).get("attributes", {}).get("export_status")
    if published_export_status != expected_export_status:
        print("ERROR: export_status should be {} for status '{}' got {}".format(expected_export_status, assert_status, published_export_status))
        failed = True

    my_predbat.minutes_now = 12 * 60
    return failed


def _run_fetch_inverter_data_pv_test(my_predbat, pv_sensors, pv_power=0):
    """
    Helper: configure one inverter with inverter_pv_power W of PV, set pv_sensors as the pv_power
    config list, optionally place extra_sensor_value under 'sensor.extra_pv', call
    fetch_inverter_data, and return the resulting my_predbat.pv_power.
    Restores the original config_index["pv_power"]["value"] on exit.
    """
    inverter = ActiveTestInverter(0, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)
    inverter.pv_power = pv_power
    my_predbat.inverters = [inverter]
    my_predbat.args["num_inverters"] = 1
    my_predbat.args["pv_power"] = pv_sensors
    # Set pv_power via config_index so get_ha_config returns it (args is bypassed for known config items)

    my_predbat.fetch_inverter_data()
    result = my_predbat.pv_power

    return result


def test_fetch_inverter_data_extra_pv_sensors(my_predbat):
    """
    Test that fetch_inverter_data adds extra pv_power sensors beyond num_inverters to the total.
    This is the Fox thirdPartyGen case: one battery inverter whose pv_power list has an extra
    sensor (meterpower2) pointing to the AC-coupled Solis inverter measured via CT2.
    """
    print("  - test_fetch_inverter_data_extra_pv_sensors")

    result = _run_fetch_inverter_data_pv_test(my_predbat, pv_sensors=[994.0, 500.0], pv_power=994.0)
    if result != 1494:
        print("ERROR: pv_power should be 1494 (500 inverter + 994 extra CT2), got {}".format(result))
        return True
    return False


def test_fetch_inverter_data_extra_pv_sensors_invalid_value(my_predbat):
    """
    Test that fetch_inverter_data handles a non-numeric extra PV sensor value gracefully,
    leaving pv_power unchanged from the inverter total.
    """
    print("  - test_fetch_inverter_data_extra_pv_sensors_invalid_value")

    result = _run_fetch_inverter_data_pv_test(
        my_predbat,
        pv_sensors=["500", "undefined"],
        pv_power=500,
    )
    if result != 500:
        print("ERROR: pv_power should be 500 (invalid extra sensor skipped), got {}".format(result))
        return True
    return False


def test_fetch_inverter_data_no_extra_pv_when_sensors_match_inverters(my_predbat):
    """
    Test that fetch_inverter_data does not process extra PV sensors when len(pv_power) == num_inverters.
    The extra-sensor loop must only fire when the list is longer than the inverter count.
    """
    print("  - test_fetch_inverter_data_no_extra_pv_when_sensors_match_inverters")

    result = _run_fetch_inverter_data_pv_test(
        my_predbat,
        pv_sensors=["500"],
        pv_power=500,
    )
    if result != 500:
        print("ERROR: pv_power should be 500 (sensor count matches inverter count, no extra lookup), got {}".format(result))
        return True
    return False


def test_export_target_soc_percent(my_predbat):
    """
    The export target must carry the reserve floor when Predbat owns no reserve register

    A planned export limit of 0 means "empty it as far as you are allowed". Handing that raw to an
    inverter whose service maps it onto a device reserve tells it to drain the battery flat, which is
    what a Powerwall driven by service hooks actually did.
    """
    print("  - test_export_target_soc_percent")
    failed = False
    saved = (my_predbat.export_limits_best, my_predbat.set_reserve_enable, my_predbat.reserve, my_predbat.best_soc_min, my_predbat.soc_max)

    my_predbat.soc_max = 10.0
    my_predbat.reserve = 1.0  # 10%
    my_predbat.best_soc_min = 0.0

    cases = [
        # (export limit, reserve control, expected target)
        (0, False, 10),  # the reported bug: 0 would drain the battery flat
        (5, False, 10),  # below the reserve, still raised
        (20, False, 20),  # above the reserve, left alone
        (0, True, 0),  # Predbat owns the reserve, so the target is not its job
        (20, True, 20),
        # The same as tuples: export_target_soc_percent must read the target field, not int() the
        # instruction, which raised a TypeError once a limit was a tuple rather than a bare number.
        (pack_export_limit(EXPORT_MODE_TARGET, 0), False, 10),
        (pack_export_limit(EXPORT_MODE_TARGET, 20), True, 20),
        # A freeze carries no target - `export_target_of(...) or 0` falls back to 0, which the
        # reserve floor then raises when Predbat owns no register
        (pack_export_limit(EXPORT_MODE_FREEZE), False, 10),
    ]
    for limit, reserve_enable, expect in cases:
        my_predbat.export_limits_best = [limit]
        my_predbat.set_reserve_enable = reserve_enable
        got = my_predbat.export_target_soc_percent()
        if got != expect:
            print("ERROR: export target for limit {} with set_reserve_enable={} should be {} got {}".format(limit, reserve_enable, expect, got))
            failed = True

    # best_soc_min above the reserve wins, matching how discharge_soc resolves the floor
    my_predbat.best_soc_min = 3.0  # 30%
    my_predbat.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 0)]
    my_predbat.set_reserve_enable = False
    if my_predbat.export_target_soc_percent() != 30:
        print("ERROR: export target should follow best_soc_min of 30%, got {}".format(my_predbat.export_target_soc_percent()))
        failed = True

    my_predbat.export_limits_best, my_predbat.set_reserve_enable, my_predbat.reserve, my_predbat.best_soc_min, my_predbat.soc_max = saved
    return failed


def test_quick_poll_rebalance_guards(my_predbat):
    """
    The inverter poll is the second caller of the single write path, so it must never invent a
    rate the executor did not ask for.

    Three guards: it does nothing before execute_plan has ever run, nothing when balancing is
    disabled, and it works on a COPY of the stored intent so successive polls cannot compound
    their own skew on top of each other.
    """
    failed = False
    saved = save_balance_state(my_predbat)
    saved_read_only = my_predbat.set_read_only
    try:
        # No intent yet - a poll that beats the first plan run must write nothing
        my_predbat.inverter_rate_intent = {}
        my_predbat.balance_inverters_enable = True
        my_predbat.set_read_only = False
        my_predbat.rebalance_inverter_rates()

        # Balancing disabled - the poll must leave the intent alone
        my_predbat.inverter_rate_intent = {0: {"charge_rate": 1234, "discharge_rate": None, "pause_charge": False, "pause_discharge": False, "owner": "charge"}}
        my_predbat.balance_inverters_enable = False
        my_predbat.rebalance_inverter_rates()
        if my_predbat.inverter_rate_intent[0]["charge_rate"] != 1234:
            print("ERROR: a poll with balancing disabled modified the stored intent")
            failed = True

        # Enabled, and forced into a state where balancing genuinely acts: inverter 0 well below
        # inverter 1 while both discharge hard. Balance must set discharge_rate 0 on inverter 0 in
        # its working copy, and the STORED intent must still come back untouched - otherwise
        # successive polls would compound their own skew on top of each other.
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_discharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_crosscharge = False
        my_predbat.balance_inverters_threshold_discharge = 5
        my_predbat.balance_inverters_threshold_charge = 5
        saved_readings = [(inverter.soc_percent, inverter.battery_power, inverter.discharge_rate_now, inverter.reserve_current, inverter.battery_rate_max_discharge) for inverter in my_predbat.inverters]
        try:
            for inverter in my_predbat.inverters:
                inverter.soc_percent = 20 if inverter.id == 0 else 80
                inverter.battery_power = 1000
                inverter.discharge_rate_now = 2600 / MINUTE_WATT
                # Pin the ceiling too. The capacity guard reasons about the rates that will be
                # applied, which for an unclaimed intent is the maximum - so leaving this to
                # whatever the previous scenario happened to set makes the fixture order-dependent.
                inverter.battery_rate_max_discharge = 2600 / MINUTE_WATT
                inverter.reserve_current = 4
            my_predbat.inverter_rate_intent = {inverter.id: {"charge_rate": None, "discharge_rate": None, "pause_charge": False, "pause_discharge": False, "owner": "demand"} for inverter in my_predbat.inverters}

            # Prove balancing really does act on these readings, or the copy assertion below is vacuous
            probe = {inverter_id: dict(value) for inverter_id, value in my_predbat.inverter_rate_intent.items()}
            my_predbat.balance_inverter_rates(probe)
            if probe[0]["discharge_rate"] != 0:
                print("ERROR: the rebalance fixture does not actually trigger balancing, so the copy test proves nothing")
                failed = True

            my_predbat.rebalance_inverter_rates()
            for inverter_id, value in my_predbat.inverter_rate_intent.items():
                if value["discharge_rate"] is not None:
                    print("ERROR: the poll mutated the stored intent for inverter {} - successive polls would compound".format(inverter_id))
                    failed = True
        finally:
            for inverter, (soc, power, rate, reserve, max_discharge) in zip(my_predbat.inverters, saved_readings):
                inverter.soc_percent = soc
                inverter.battery_power = power
                inverter.discharge_rate_now = rate
                inverter.reserve_current = reserve
                inverter.battery_rate_max_discharge = max_discharge
    finally:
        # Every balance switch and threshold this test assigns has to go back, not just the three
        # it used to restore - the whole registry entry shares one PredBat, so anything left
        # behind turns later scenarios order-dependent (GH#5079).
        restore_balance_state(my_predbat, saved)
        my_predbat.set_read_only = saved_read_only
    return failed


def balance_fixture(my_predbat, name):
    """
    Establish a valid two-inverter demand plan state for the balancing tests to build on.

    Returns:
    - bool: True if the setup scenario itself failed
    """
    return run_execute_test(
        my_predbat,
        name,
        soc_kw=7.35,
        soc_kw_array=[4.75, 2.6],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_rate_array=[2600, 2600],
        assert_discharge_rate_array=[2600, 2600],
    )


def save_balance_state(my_predbat):
    """
    Capture everything the balancing tests mutate.

    The suite shares one PredBat, so anything forced here has to be put back or it leaks into
    later tests as an ordering-dependent failure (GH#5079).

    Returns:
    - dict: the saved state, for restore_balance_state()
    """
    return {
        "readings": [(inverter.battery_power, inverter.grid_power, inverter.soc_percent) for inverter in my_predbat.inverters],
        "enable": my_predbat.balance_inverters_enable,
        "charge": my_predbat.balance_inverters_charge,
        "discharge": my_predbat.balance_inverters_discharge,
        "crosscharge": my_predbat.balance_inverters_crosscharge,
        "threshold_charge": my_predbat.balance_inverters_threshold_charge,
        "threshold_discharge": my_predbat.balance_inverters_threshold_discharge,
        "intent": my_predbat.inverter_rate_intent,
    }


def restore_balance_state(my_predbat, saved):
    """
    Put back everything save_balance_state() captured.
    """
    my_predbat.balance_inverters_enable = saved["enable"]
    my_predbat.balance_inverters_charge = saved["charge"]
    my_predbat.balance_inverters_discharge = saved["discharge"]
    my_predbat.balance_inverters_crosscharge = saved["crosscharge"]
    my_predbat.balance_inverters_threshold_charge = saved["threshold_charge"]
    my_predbat.balance_inverters_threshold_discharge = saved["threshold_discharge"]
    my_predbat.inverter_rate_intent = saved["intent"]
    for inverter, (power, grid, soc) in zip(my_predbat.inverters, saved["readings"]):
        inverter.battery_power = power
        inverter.grid_power = grid
        inverter.soc_percent = soc


def force_fleet(my_predbat, powers, grid=0.0, socs=None):
    """
    Force each inverter's measured battery power, the fleet's grid power, and optionally each
    inverter's SoC percentage so a test can create a deliberate imbalance.

    Grid follows Predbat's convention: positive exporting, negative importing. It is put on
    inverter 0 only, since balance_inverters sums it across the fleet.
    """
    for inverter in my_predbat.inverters:
        inverter.battery_power = powers[inverter.id]
        inverter.grid_power = grid if inverter.id == 0 else 0.0
        if socs:
            inverter.soc_percent = socs[inverter.id]


def clean_intent(my_predbat):
    """
    An executor baseline where no branch has claimed any rate.

    Returns:
    - dict: inverter id -> rate intent
    """
    return {inverter.id: {"charge_rate": None, "discharge_rate": None, "pause_charge": False, "pause_discharge": False, "owner": "demand"} for inverter in my_predbat.inverters}


def test_crosscharge_is_prevented_through_execute_plan(my_predbat):
    """
    Cross-charge prevention is the behaviour this feature exists for, so it gets its own test
    rather than riding along as a precondition inside a test about something else.

    Inverter 1 charges while inverter 0 discharges and the fleet imports - no PV surplus behind
    it, so that charge is coming off the grid or out of the other battery.
    """
    failed = balance_fixture(my_predbat, "crosscharge_execute_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False
        force_fleet(my_predbat, {0: 2000.0, 1: -500.0}, grid=0.0)
        my_predbat.execute_plan()

        if my_predbat.inverters[1].charge_rate != 0:
            print("ERROR: the cross-charging inverter was not held, got charge rate {}".format(my_predbat.inverters[1].charge_rate))
            failed = True
        if my_predbat.inverters[0].discharge_rate != 2600:
            print("ERROR: the discharging inverter must be left carrying the house, got discharge rate {}".format(my_predbat.inverters[0].discharge_rate))
            failed = True
        if my_predbat.inverters[0].charge_rate != 2600:
            print("ERROR: the innocent inverter's charge rate must be untouched, got {}".format(my_predbat.inverters[0].charge_rate))
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_crosscharge_is_prevented_through_the_inverter_poll(my_predbat):
    """
    The 60s inverter poll is the path that actually does the correcting between plan runs, so it
    has to be shown reaching the hardware - not just execute_plan.
    """
    failed = balance_fixture(my_predbat, "crosscharge_poll_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False
        force_fleet(my_predbat, {0: 2000.0, 1: -500.0}, grid=0.0)
        my_predbat.inverter_rate_intent = clean_intent(my_predbat)
        my_predbat.rebalance_inverter_rates()

        if my_predbat.inverters[1].charge_rate != 0:
            print("ERROR: the poll did not hold the cross-charger, got charge rate {}".format(my_predbat.inverters[1].charge_rate))
            failed = True
        if my_predbat.inverter_rate_intent[1]["charge_rate"] is not None:
            print("ERROR: the poll mutated its stored baseline, so successive polls would compound")
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_pv_surplus_holds_the_discharger_not_the_chargers(my_predbat):
    """
    With spare PV the fleet should be soaking it up, so an inverter DISCHARGING into the surplus
    is the anomaly - not the one charging.

    This is also the only test that proves grid_power reaches the balance snapshot. Drop that one
    line from build_inverter_snapshot and spare PV reads as -1000W instead of +4000W, the direction
    flips, and the charging inverter gets held instead.
    """
    failed = balance_fixture(my_predbat, "pv_surplus_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False
        # Exporting 5000W while the batteries net +1000W discharging: spare PV = 5000 - 1000 = 4000W
        force_fleet(my_predbat, {0: -1000.0, 1: 2000.0}, grid=5000.0)
        my_predbat.execute_plan()

        if my_predbat.inverters[0].charge_rate != 2600:
            print("ERROR: the inverter absorbing surplus PV was held, got charge rate {}".format(my_predbat.inverters[0].charge_rate))
            failed = True
        if my_predbat.inverters[1].discharge_rate != 0:
            print("ERROR: the inverter discharging into a PV surplus was not held, got discharge rate {}".format(my_predbat.inverters[1].discharge_rate))
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_executor_rate_survives_a_balance_hold(my_predbat):
    """
    Holding one inverter must not reset another to the register ceiling.

    This is the F5 invariant at execute level: convergence returns to the EXECUTOR's rate, not to
    max. Inverter 0 is given a deliberately reduced rate, inverter 1 is held for working against
    the fleet, and inverter 0's reduced rate has to survive the pass.
    """
    failed = balance_fixture(my_predbat, "executor_rate_survives_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False
        # Fleet net charging, with inverter 1 discharging against it
        force_fleet(my_predbat, {0: -2000.0, 1: 500.0}, grid=-1500.0)
        intent = clean_intent(my_predbat)
        intent[0]["charge_rate"] = 900
        intent[0]["owner"] = "charge"
        my_predbat.inverter_rate_intent = intent
        my_predbat.rebalance_inverter_rates()

        if my_predbat.inverters[1].discharge_rate != 0:
            print("ERROR: the inverter working against the fleet was not held, got discharge rate {}".format(my_predbat.inverters[1].discharge_rate))
            failed = True
        if my_predbat.inverters[0].charge_rate != 900:
            print("ERROR: the executor's reduced charge rate was not preserved, got {} (2600 means it was reset to max)".format(my_predbat.inverters[0].charge_rate))
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_discharge_balancing_through_execute_plan(my_predbat):
    """
    SoC balancing on discharge, on a heterogeneous fleet, through the real execute path.

    Inverter 0 is well behind inverter 1 while both discharge, so it stops discharging and the
    fuller one carries the house until they converge.
    """
    failed = balance_fixture(my_predbat, "discharge_balance_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_discharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_crosscharge = False
        force_fleet(my_predbat, {0: 800.0, 1: 800.0}, grid=-1600.0, socs={0: 20.0, 1: 80.0})
        my_predbat.execute_plan()

        if my_predbat.inverters[0].discharge_rate != 0:
            print("ERROR: the inverter behind on SoC was not held, got discharge rate {}".format(my_predbat.inverters[0].discharge_rate))
            failed = True
        if my_predbat.inverters[1].discharge_rate != 2600:
            print("ERROR: the fuller inverter must be left carrying the house, got discharge rate {}".format(my_predbat.inverters[1].discharge_rate))
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_charge_balancing_through_execute_plan(my_predbat):
    """
    SoC balancing on charge, on a heterogeneous fleet, through the real execute path.

    Until this existed the charge branch had no execute-level coverage at all, and no pure test
    either - the whole branch could be deleted and only one legacy scenario with two identical
    inverters would notice.
    """
    failed = balance_fixture(my_predbat, "charge_balance_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_charge = True
        my_predbat.balance_inverters_discharge = False
        my_predbat.balance_inverters_crosscharge = False
        force_fleet(my_predbat, {0: -800.0, 1: -800.0}, grid=-1600.0, socs={0: 80.0, 1: 20.0})
        my_predbat.execute_plan()

        if my_predbat.inverters[0].charge_rate != 0:
            print("ERROR: the inverter ahead on SoC was not held, got charge rate {}".format(my_predbat.inverters[0].charge_rate))
            failed = True
        if my_predbat.inverters[1].charge_rate != 2600:
            print("ERROR: the inverter behind must be left to catch up, got charge rate {}".format(my_predbat.inverters[1].charge_rate))
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_calibration_discards_intent_collected_so_far(my_predbat):
    """
    When any inverter is calibrating the whole fleet is put to full rates and the loop is skipped.

    Calibration is decided before the plan loop, so no inverter - including one ahead of the
    calibrating inverter - records intent, and nothing re-arms the fleet at its planned rates.
    The stored baseline must be left empty as well: anything kept in it would be re-applied by
    the 60s poll over the calibration-safe full rates for as long as calibration lasts. The
    500W rate set first makes the full-rate write observable.
    """
    failed = balance_fixture(my_predbat, "calibration_setup")
    if failed:
        return failed
    saved_calibration = [inverter.in_calibration for inverter in my_predbat.inverters]
    try:
        # Give inverter 0 a deliberately non-max rate, then make the LATER inverter calibrate
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(500)
        my_predbat.inverters[0].in_calibration = False
        my_predbat.inverters[1].in_calibration = True
        my_predbat.execute_plan()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate != 2600:
                print("ERROR: inverter {} was left at {}W during calibration, the fleet must be at full rate".format(inverter.id, inverter.charge_rate))
                failed = True
        if my_predbat.inverter_rate_intent:
            print("ERROR: intent collected before the calibrating inverter was kept as the poll baseline: {}".format(my_predbat.inverter_rate_intent))
            failed = True
    finally:
        for inverter, calibration in zip(my_predbat.inverters, saved_calibration):
            inverter.in_calibration = calibration
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
            inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
    return failed


def test_read_only_mode_writes_no_rates(my_predbat):
    """
    In read-only mode Predbat must not write a rate at all.

    The read-only branch continues before recording any intent, so the apply pass skips those
    inverters on "id in intent". Drop that guard and every inverter gets written - and because an
    absent intent resolves to max, it writes the maximum rate. Existing read-only scenarios cannot
    see this: they leave the rates at max anyway, so writing max looks identical to not writing.
    A deliberately non-max rate is set first so the two are distinguishable.
    """
    failed = balance_fixture(my_predbat, "read_only_setup")
    if failed:
        return failed
    saved_read_only = my_predbat.set_read_only
    try:
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(500)
            inverter.adjust_discharge_rate(500)
        my_predbat.set_read_only = True
        my_predbat.execute_plan()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate != 500:
                print("ERROR: read-only mode wrote inverter {} charge rate, got {} (2600 means it was reset to max)".format(inverter.id, inverter.charge_rate))
                failed = True
            if inverter.discharge_rate != 500:
                print("ERROR: read-only mode wrote inverter {} discharge rate, got {}".format(inverter.id, inverter.discharge_rate))
                failed = True
    finally:
        my_predbat.set_read_only = saved_read_only
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
            inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
    return failed


def test_balance_holds_do_not_raise_notifications(my_predbat):
    """
    A balancing hold must not notify the user.

    The old timer-based balancer passed notify=False on every rate it wrote, precisely because it
    runs on a minute cadence and would otherwise spam anyone with set_inverter_notify on. Routing
    those writes through the shared apply pass lost that, so a hold and its release each raised a
    notification every time the fleet drifted in and out of balance.

    The executor's own rate changes must still notify - only the balancer's mutations are silent.
    """
    failed = balance_fixture(my_predbat, "balance_notify_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False
        force_fleet(my_predbat, {0: 2000.0, 1: -500.0}, grid=0.0)
        my_predbat.execute_plan()

        if my_predbat.inverters[1].charge_rate != 0:
            print("ERROR: balancing did not hold the cross-charger, so this test proves nothing")
            failed = True
        if my_predbat.inverters[1].charge_rate_notify:
            print("ERROR: the balancing hold on inverter 1 was written with notify on")
            failed = True
        # The executor's own rates are unchanged by balancing here, so they keep notifying
        if not my_predbat.inverters[0].charge_rate_notify:
            print("ERROR: inverter 0 was not touched by balancing and must still notify")
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_poll_clamps_stored_rates_to_refreshed_ceilings(my_predbat):
    """
    The poll's stored intent carries explicit watt targets from the last plan run, but the poll
    has just re-read each inverter's limits. Some configurations source inverter_limit_charge and
    _discharge from live BMS sensors, so a ceiling can drop between plan runs - and the poll would
    then keep re-applying a rate above it, with the balance capacity guard overestimating what the
    fleet can deliver on top.
    """
    failed = balance_fixture(my_predbat, "ceiling_clamp_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    saved_ceilings = [(inverter.battery_rate_max_charge, inverter.battery_rate_max_discharge) for inverter in my_predbat.inverters]
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = False
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False
        force_fleet(my_predbat, {0: 0.0, 1: 0.0}, grid=0.0)
        # The last plan asked for 2400W; the BMS has since dropped the ceiling to 1000W
        my_predbat.inverter_rate_intent = {inverter.id: {"charge_rate": 2400, "discharge_rate": 2400, "pause_charge": False, "pause_discharge": False, "owner": "charge"} for inverter in my_predbat.inverters}
        for inverter in my_predbat.inverters:
            inverter.battery_rate_max_charge = 1000 / MINUTE_WATT
            inverter.battery_rate_max_discharge = 1000 / MINUTE_WATT
        my_predbat.rebalance_inverter_rates()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate > 1000:
                print("ERROR: inverter {} was written {}W of charge above its {}W ceiling".format(inverter.id, inverter.charge_rate, 1000))
                failed = True
            if inverter.discharge_rate > 1000:
                print("ERROR: inverter {} was written {}W of discharge above its {}W ceiling".format(inverter.id, inverter.discharge_rate, 1000))
                failed = True
    finally:
        for inverter, (max_charge, max_discharge) in zip(my_predbat.inverters, saved_ceilings):
            inverter.battery_rate_max_charge = max_charge
            inverter.battery_rate_max_discharge = max_discharge
        restore_balance_state(my_predbat, saved)
    return failed


def test_monitor_mode_writes_no_rates(my_predbat):
    """
    Monitor and Control-SoC-only modes must not touch the rate registers.

    Both leave set_charge_window and set_export_window false, and Monitor is documented as not
    controlling charging or discharging. The reset flags this refactor replaced started FALSE in
    that case, so no rate call was made at all. Resolving an unclaimed intent to the inverter
    maximum and writing it unconditionally would have Predbat setting full rates in the one mode
    where it is meant to be watching.
    """
    failed = balance_fixture(my_predbat, "monitor_mode_setup")
    if failed:
        return failed
    saved_charge_window = my_predbat.set_charge_window
    saved_export_window = my_predbat.set_export_window
    try:
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(500)
            inverter.adjust_discharge_rate(500)
        my_predbat.set_charge_window = False
        my_predbat.set_export_window = False
        my_predbat.execute_plan()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate != 500:
                print("ERROR: monitor mode wrote inverter {} charge rate, got {} (2600 means it was reset to max)".format(inverter.id, inverter.charge_rate))
                failed = True
            if inverter.discharge_rate != 500:
                print("ERROR: monitor mode wrote inverter {} discharge rate, got {}".format(inverter.id, inverter.discharge_rate))
                failed = True
    finally:
        my_predbat.set_charge_window = saved_charge_window
        my_predbat.set_export_window = saved_export_window
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
            inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
    return failed


def test_poll_does_not_apply_stale_intent_during_calibration(my_predbat):
    """
    A poll landing just after an inverter starts calibrating still holds the previous plan's
    intent, because execute_plan has not run since to clear it.

    balance_inverters() returns untouched when it sees calibration, but the poll would apply that
    stale intent anyway - writing planned rates over the full-rate calibration settings every 60s
    until the next plan run. The calibrating inverter's own firmware is driving it at that point.
    """
    failed = balance_fixture(my_predbat, "poll_calibration_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    saved_calibration = [inverter.in_calibration for inverter in my_predbat.inverters]
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
        # The previous plan wanted 900W; an inverter has since entered calibration
        my_predbat.inverter_rate_intent = {inverter.id: {"charge_rate": 900, "discharge_rate": None, "pause_charge": False, "pause_discharge": False, "owner": "charge", "reset_rates": True} for inverter in my_predbat.inverters}
        my_predbat.inverters[1].in_calibration = True
        my_predbat.rebalance_inverter_rates()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate == 900:
                print("ERROR: the poll applied the previous plan's {}W to inverter {} during calibration".format(inverter.charge_rate, inverter.id))
                failed = True
        if my_predbat.inverter_rate_intent:
            print("ERROR: stale intent was kept during calibration, so the next poll would apply it again")
            failed = True
    finally:
        for inverter, calibration in zip(my_predbat.inverters, saved_calibration):
            inverter.in_calibration = calibration
        restore_balance_state(my_predbat, saved)
    return failed


def test_a_claimed_rate_is_written_even_when_rates_are_not_reset(my_predbat):
    """
    Both halves of the write rule, in one scenario.

    set_freeze_export_during_demand is not gated on the charge/export windows, so it can claim a
    rate while reset_rates is false. The original wrote that claim regardless of the reset flags,
    and so must this: a rate something claimed is always written, while a rate nobody claimed is
    left alone when the executor is not driving the windows.
    """
    failed = balance_fixture(my_predbat, "claimed_rate_setup")
    if failed:
        return failed
    saved_charge_window = my_predbat.set_charge_window
    saved_export_window = my_predbat.set_export_window
    saved_freeze_demand = my_predbat.set_freeze_export_during_demand
    try:
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(500)
            inverter.adjust_discharge_rate(500)
            inverter.inv_charge_discharge_with_rate = False
            inverter.inv_has_timed_pause = False
        my_predbat.set_charge_window = False
        my_predbat.set_export_window = False
        my_predbat.set_freeze_export_during_demand = True
        my_predbat.execute_plan()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate != 0:
                print("ERROR: inverter {} claimed charge rate 0 was not written, got {}".format(inverter.id, inverter.charge_rate))
                failed = True
            if inverter.discharge_rate != 500:
                print("ERROR: inverter {} discharge was unclaimed and must be left alone, got {}".format(inverter.id, inverter.discharge_rate))
                failed = True
    finally:
        my_predbat.set_charge_window = saved_charge_window
        my_predbat.set_export_window = saved_export_window
        my_predbat.set_freeze_export_during_demand = saved_freeze_demand
        for inverter in my_predbat.inverters:
            inverter.inv_has_timed_pause = True
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
            inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
    return failed


def test_control_soc_only_sets_targets_without_writing_rates(my_predbat):
    """
    Control SoC only is the other mode where both windows are off, and it differs from Monitor in
    that set_soc_enable stays true: it still sets the battery target, it just never touches the
    rate registers. Monitor leaves both off.
    """
    failed = balance_fixture(my_predbat, "control_soc_only_setup")
    if failed:
        return failed
    saved_charge_window = my_predbat.set_charge_window
    saved_export_window = my_predbat.set_export_window
    saved_soc_enable = my_predbat.set_soc_enable
    try:
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(500)
            inverter.adjust_discharge_rate(500)
            inverter.soc_target = -1
        my_predbat.set_charge_window = False
        my_predbat.set_export_window = False
        my_predbat.set_soc_enable = True
        my_predbat.execute_plan()

        for inverter in my_predbat.inverters:
            if inverter.charge_rate != 500 or inverter.discharge_rate != 500:
                print("ERROR: Control SoC only wrote rates on inverter {}: charge {} discharge {}".format(inverter.id, inverter.charge_rate, inverter.discharge_rate))
                failed = True
            if inverter.soc_target == -1:
                print("ERROR: Control SoC only must still set the battery target on inverter {}".format(inverter.id))
                failed = True
    finally:
        my_predbat.set_charge_window = saved_charge_window
        my_predbat.set_export_window = saved_export_window
        my_predbat.set_soc_enable = saved_soc_enable
        for inverter in my_predbat.inverters:
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
            inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
    return failed


def test_balance_release_is_also_silent(my_predbat):
    """
    Both edges of a balancing override must be silent, not just the one that applies it.

    On release the fresh intent matches the executor baseline again - None == None - so comparing
    the two says "nothing changed" and the write that takes the rate back off zero notifies. The
    old balancer passed notify=False on its restore loop as well as on the hold.
    """
    failed = balance_fixture(my_predbat, "balance_release_setup")
    if failed:
        return failed
    saved = save_balance_state(my_predbat)
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        my_predbat.balance_inverters_charge = False
        my_predbat.balance_inverters_discharge = False

        # Cycle one: cross-charging, so inverter 1 is held
        force_fleet(my_predbat, {0: 2000.0, 1: -500.0}, grid=0.0)
        my_predbat.execute_plan()
        if my_predbat.inverters[1].charge_rate != 0:
            print("ERROR: the hold was not applied, so the release cannot be tested")
            failed = True

        # Cycle two: the fleet turns to soaking up PV surplus, so the latched cross-charge hold ends
        # (it is kept for as long as the fleet still discharges - see test_cross_charge_hold_is_latched)
        force_fleet(my_predbat, {0: -1000.0, 1: 0.0}, grid=1500.0)
        my_predbat.execute_plan()
        if my_predbat.inverters[1].charge_rate == 0:
            print("ERROR: the hold was not released, so the release cannot be tested")
            failed = True
        if my_predbat.inverters[1].charge_rate_notify:
            print("ERROR: releasing the balancing hold on inverter 1 notified the user")
            failed = True
    finally:
        restore_balance_state(my_predbat, saved)
    return failed


def test_stored_intent_is_the_executor_baseline(my_predbat):
    """
    The baseline the inverter poll re-applies must be the EXECUTOR's intent, not the balanced one.

    execute_plan mutates intent in place when it balances, so storing it afterwards saves the
    holds too. The poll then re-applies those holds every cycle, and once the fleet comes back
    into balance the balancer returns without touching them - so a temporary hold sticks until the
    next full plan run, up to five minutes later. That is the F5 failure this design is supposed
    to make unrepresentable, reintroduced through the back door.
    """
    failed = run_execute_test(
        my_predbat,
        "baseline_setup",
        soc_kw=7.35,
        soc_kw_array=[4.75, 2.6],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_rate_array=[2600, 2600],
        assert_discharge_rate_array=[2600, 2600],
    )
    if failed:
        return failed

    saved = [(inverter.battery_power, inverter.grid_power, inverter.soc_percent) for inverter in my_predbat.inverters]
    saved_enable = my_predbat.balance_inverters_enable
    saved_cross = my_predbat.balance_inverters_crosscharge
    try:
        my_predbat.balance_inverters_enable = True
        my_predbat.balance_inverters_crosscharge = True
        # Inverter 1 charging while the fleet is net discharging, with no PV surplus behind it
        for inverter in my_predbat.inverters:
            inverter.grid_power = 0
            inverter.battery_power = 2000 if inverter.id == 0 else -500
        my_predbat.execute_plan()

        if my_predbat.inverters[1].charge_rate != 0:
            print("ERROR: balancing did not hold the cross-charger, so this test proves nothing (got {})".format(my_predbat.inverters[1].charge_rate))
            failed = True
        if my_predbat.inverter_rate_intent.get(1, {}).get("charge_rate") is not None:
            print("ERROR: the stored baseline contains the balance hold - the poll would re-apply it until the next plan run")
            failed = True
    finally:
        my_predbat.balance_inverters_enable = saved_enable
        my_predbat.balance_inverters_crosscharge = saved_cross
        for inverter, (power, grid, soc) in zip(my_predbat.inverters, saved):
            inverter.battery_power = power
            inverter.grid_power = grid
            inverter.soc_percent = soc
    return failed


def control_monitor_charging_scenario(my_predbat, name):
    """
    Put the two-inverter test fleet into Charging through the real execute path.

    Same arguments as the charge_iboost_no_hold_text scenario, which is known to resolve to Charging
    on this fleet. soc_kw defaults to 0, so both inverters are below target.
    """
    return run_execute_test(
        my_predbat,
        name,
        charge_window_best=[{"start": 12 * 60, "end": 13 * 60, "average": 1}],
        charge_limit_best=[10, 10],
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=13 * 60,
    )


def align_entry_to_slot(monitor):
    """
    Re-anchor every expectation's entry time to its slot start and return inverter 0's.

    execute_plan() enters the slot at the wall clock, but the fixture's plan clock is pinned to noon
    today, so on a run after the slot's end every reading would fall past slot_end and be ignored.
    Entering at the slot start keeps the readings the test feeds inside the slot whatever the time.
    """
    for track in monitor.tracking.values():
        track["entered_at"] = track["slot_start"]
    return monitor.tracking[0]["entered_at"]


def test_control_monitor_slow_reading_grace(my_predbat):
    """
    An inverter read only every 15 minutes (GE Cloud with ge_cloud_status_poll_minutes: 15, #6471) gets grace until a
    reading taken after the command: the readings from before it, which still show the old mode, are not judged as a
    failure. At GE Cloud's 5-minute default the usual GRACE_S already covers a poll, and is kept.
    """
    saved_monitor = my_predbat.control_monitor
    saved_power = [inverter.battery_power for inverter in my_predbat.inverters]
    saved_interval = [inverter.inv_reading_interval_s for inverter in my_predbat.inverters]
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    try:
        for inverter in my_predbat.inverters:
            inverter.inv_reading_interval_s = 15 * 60
        if control_monitor_charging_scenario(my_predbat, "control_monitor_slow_reading"):
            return True
        monitor = my_predbat.control_monitor
        for inverter in my_predbat.inverters:
            grace = monitor.tracking[inverter.id]["grace_s"]
            if grace != 15 * 60 + 60:
                print("ERROR: inverter {} grace {} expected {}".format(inverter.id, grace, 15 * 60 + 60))
                failed = True
        entered = align_entry_to_slot(monitor)
        for inverter in my_predbat.inverters:
            inverter.battery_power = 0
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120, GRACE_S + 180):
            my_predbat.observe_control_failures(now=entered + offset)
        if monitor.total != 0:
            print("ERROR: readings older than the 15-minute poll were judged, total {}".format(monitor.total))
            failed = True

        # The 5-minute default: the usual grace, not a minute more
        my_predbat.control_monitor = ControlMonitor()
        for inverter, power in zip(my_predbat.inverters, saved_power):
            inverter.inv_reading_interval_s = 5 * 60
            inverter.battery_power = power
        if control_monitor_charging_scenario(my_predbat, "control_monitor_slow_reading_default"):
            return True
        for inverter in my_predbat.inverters:
            grace = my_predbat.control_monitor.tracking[inverter.id]["grace_s"]
            if grace != GRACE_S:
                print("ERROR: inverter {} at a 5-minute poll grace {} expected {}".format(inverter.id, grace, GRACE_S))
                failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        for inverter, power, interval in zip(my_predbat.inverters, saved_power, saved_interval):
            inverter.battery_power = power
            inverter.inv_reading_interval_s = interval
    return failed


def test_control_monitor_charging_counts_once(my_predbat):
    """
    Charging with no battery power: each inverter fails once, with one Warn: line each, and a later
    reading in the same slot neither warns nor counts again.
    """
    saved_monitor = my_predbat.control_monitor
    saved_log = my_predbat.log
    saved_power = [inverter.battery_power for inverter in my_predbat.inverters]
    my_predbat.control_monitor = ControlMonitor()
    lines = []
    failed = False
    try:
        if control_monitor_charging_scenario(my_predbat, "control_monitor_charging"):
            return True
        monitor = my_predbat.control_monitor
        for inverter in my_predbat.inverters:
            track = monitor.tracking.get(inverter.id)
            if track is None or track["mode"] != MODE_CHARGING:
                print("ERROR: inverter {} has no Charging expectation: {}".format(inverter.id, track))
                failed = True
            if inverter.requested_charge_w != 1000:
                print("ERROR: inverter {} requested_charge_w {} expected 1000".format(inverter.id, inverter.requested_charge_w))
                failed = True
        if failed:
            return failed
        entered = align_entry_to_slot(monitor)
        for inverter in my_predbat.inverters:
            inverter.battery_power = 0
        my_predbat.log = lambda message, *args, **kwargs: lines.append(message)
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120, GRACE_S + 180):
            my_predbat.observe_control_failures(now=entered + offset)
        warns = [line for line in lines if line.startswith("Warn: Control failure")]
        if len(warns) != 2 or monitor.total != 2:
            print("ERROR: expected one warning and one count per inverter, got {} warnings, total {}".format(len(warns), monitor.total))
            failed = True
    finally:
        my_predbat.log = saved_log
        my_predbat.control_monitor = saved_monitor
        for inverter, power in zip(my_predbat.inverters, saved_power):
            inverter.battery_power = power
    return failed


def control_monitor_exporting_scenario(my_predbat, name):
    """
    Put the two-inverter test fleet into Exporting through the real execute path.

    execute_plan keeps an already-started discharge start; the preceding scenario leaves -1, so the
    fleet is first returned to the "no discharge window set" state a fresh inverter starts in. Undo
    with undo_control_monitor_exporting() using the state this returns.

    Returns:
    - (bool, list): whether the scenario's own assertions failed, and the saved discharge windows
    """
    saved = [(inverter.discharge_start_time_minutes, inverter.discharge_end_time_minutes) for inverter in my_predbat.inverters]
    for inverter in my_predbat.inverters:
        inverter.discharge_start_time_minutes = my_predbat.forecast_minutes
    failed = run_execute_test(
        my_predbat,
        name,
        export_window_best=[{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}],
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 0)],
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )
    return failed, saved


def undo_control_monitor_exporting(my_predbat, saved):
    """Turn force-export back off and restore the discharge windows control_monitor_exporting_scenario() saved."""
    for inverter in my_predbat.inverters:
        inverter.adjust_force_export(False)
    for inverter, (start, end) in zip(my_predbat.inverters, saved):
        inverter.discharge_start_time_minutes = start
        inverter.discharge_end_time_minutes = end


def test_control_monitor_expectation_after_start_service(my_predbat):
    """
    With a {power} start service the immediate calls are queued until after the rates are set
    (#5252); each inverter's Charging expectation is only recorded once its start call has been
    made, so the slot's grace period starts from the command rather than before it.
    """
    saved_monitor = my_predbat.control_monitor
    my_predbat.control_monitor = ControlMonitor()
    events = []
    real_set_expectation = my_predbat.control_monitor.set_expectation

    def record_set_expectation(inverter_id, *args, **kwargs):
        """Note the expectation, then record it as normal."""
        events.append(("expectation", inverter_id))
        return real_set_expectation(inverter_id, *args, **kwargs)

    def wrap_charge_immediate(inverter):
        """Note this inverter's charge start call, then make it as normal."""
        real_call = inverter.adjust_charge_immediate

        def record_charge_immediate(target_soc, freeze=False):
            """Note the call, then make it."""
            events.append(("charge_immediate", inverter.id))
            return real_call(target_soc, freeze=freeze)

        return record_charge_immediate

    my_predbat.control_monitor.set_expectation = record_set_expectation
    for inverter in my_predbat.inverters:
        inverter.adjust_charge_immediate = wrap_charge_immediate(inverter)
    failed = False
    try:
        if control_monitor_charging_scenario(my_predbat, "control_monitor_after_start_service"):
            return True
        for inverter in my_predbat.inverters:
            call = ("charge_immediate", inverter.id)
            expectation = ("expectation", inverter.id)
            if call not in events or expectation not in events or events.index(call) > events.index(expectation):
                print("ERROR: inverter {} expectation recorded before its start call: {}".format(inverter.id, events))
                failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        for inverter in my_predbat.inverters:
            # Drop the instance wrapper so the class method is used again
            del inverter.adjust_charge_immediate
    return failed


def test_control_monitor_exporting_expectation(my_predbat):
    """Exporting sets an Exporting expectation, with the discharge rate written recorded on the inverter."""
    saved_monitor = my_predbat.control_monitor
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    saved = []
    try:
        failed, saved = control_monitor_exporting_scenario(my_predbat, "control_monitor_exporting")
        if failed:
            return failed
        for inverter in my_predbat.inverters:
            track = my_predbat.control_monitor.tracking.get(inverter.id)
            if track is None or track["mode"] != MODE_EXPORTING:
                print("ERROR: inverter {} has no Exporting expectation: {}".format(inverter.id, track))
                failed = True
            if inverter.requested_discharge_w != 1000:
                print("ERROR: inverter {} requested_discharge_w {} expected 1000".format(inverter.id, inverter.requested_discharge_w))
                failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        undo_control_monitor_exporting(my_predbat, saved)
    return failed


def test_control_monitor_export_target_respects_inverter_reserve(my_predbat):
    """
    Each inverter's export cut-off is at least its own reserve.

    adjust_reserve() clamps the hardware reserve to each inverter's own minimum, so on a fleet whose
    reserves are 20% and 4% the first battery rightly stops at 20% while the fleet target is lower.
    Judging it against the fleet target would report that correct stop as a control failure.
    """
    saved_monitor = my_predbat.control_monitor
    saved_reserves = [inverter.reserve_percent for inverter in my_predbat.inverters]
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    saved = []
    try:
        failed, saved = control_monitor_exporting_scenario(my_predbat, "control_monitor_exporting_mixed_reserve")
        if failed:
            return failed
        # run_execute_test() gives every inverter the same reserve, so set the mixed reserves on the
        # fleet it left behind and run the same plan again
        my_predbat.inverters[0].reserve_percent = 20.0
        my_predbat.inverters[1].reserve_percent = 4.0
        my_predbat.execute_plan()
        tracking = my_predbat.control_monitor.tracking
        if tracking[0]["target_percent"] != 20.0:
            print("ERROR: inverter 0 export target {} should be its own 20% reserve".format(tracking[0]["target_percent"]))
            failed = True
        if not tracking[1]["target_percent"] < 20.0:
            print("ERROR: inverter 1 export target {} should stay at the fleet target, below 20%".format(tracking[1]["target_percent"]))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        undo_control_monitor_exporting(my_predbat, saved)
        for inverter, reserve in zip(my_predbat.inverters, saved_reserves):
            inverter.reserve_percent = reserve
    return failed


def test_control_monitor_slot_stops_at_freeze_window(my_predbat):
    """
    Charging -> Freeze charging -> Charging back to back.

    The inverter's schedule still combines the three windows, but the monitored Charging slot ends
    where the freeze window starts. Otherwise the first Charging event spans the later Charging run,
    which re-attaches to it, and a genuine failure there is never counted.
    """
    saved_monitor = my_predbat.control_monitor
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    start = 12 * 60
    try:
        windows = [{"start": start + 30 * n, "end": start + 30 * (n + 1), "average": 1} for n in range(3)]
        if run_execute_test(
            my_predbat,
            "control_monitor_charge_freeze_charge",
            charge_window_best=windows,
            charge_limit_best=[10, 1, 10],
            assert_charge_time_enable=True,
            set_charge_window=True,
            set_export_window=True,
            assert_status="Charging",
            assert_charge_start_time_minutes=-1,
            assert_charge_end_time_minutes=start + 90,
        ):
            return True
        expected_end = (my_predbat.midnight_utc + timedelta(minutes=start + 30)).timestamp()
        for inverter in my_predbat.inverters:
            track = my_predbat.control_monitor.tracking.get(inverter.id)
            if track is None or track["mode"] != MODE_CHARGING or track["slot_end"] != expected_end:
                print("ERROR: inverter {} Charging slot should end at the freeze window, got {}".format(inverter.id, track))
                failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
    return failed


def test_control_monitor_calibration_seen_on_quick_poll(my_predbat):
    """
    Calibration that starts between plan runs is seen by the 60s poll.

    The quick poll skips refresh_config(), where battery_calibration is read, so the cached
    in_calibration is still False when calibration begins mid-slot. The monitor must read the live
    sensor and stop judging, rather than count the firmware's own charge/discharge as a failure.
    """
    saved_monitor = my_predbat.control_monitor
    had_arg = "battery_calibration" in my_predbat.args
    saved_arg = my_predbat.args.get("battery_calibration")
    entity = "sensor.test_control_monitor_battery_calibration"
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    try:
        if control_monitor_charging_scenario(my_predbat, "control_monitor_calibration_quick_poll"):
            return True
        if not my_predbat.control_monitor.tracking or any(inverter.in_calibration for inverter in my_predbat.inverters):
            print("ERROR: setup - expected Charging expectations and no cached calibration")
            return True
        my_predbat.args["battery_calibration"] = entity
        my_predbat.ha_interface.dummy_items[entity] = "on"
        my_predbat.fetch_inverter_data(quick=True)
        if my_predbat.control_monitor.tracking:
            print("ERROR: the quick poll judged through a calibration it could see on the sensor: {}".format(my_predbat.control_monitor.tracking))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        my_predbat.ha_interface.dummy_items.pop(entity, None)
        if had_arg:
            my_predbat.args["battery_calibration"] = saved_arg
        else:
            my_predbat.args.pop("battery_calibration", None)
    return failed


def test_control_monitor_read_only_records_nothing(my_predbat):
    """A read-only plan run clears every expectation, so nothing can be counted."""
    saved_monitor = my_predbat.control_monitor
    saved_read_only = my_predbat.set_read_only
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    try:
        my_predbat.control_monitor.set_expectation(0, MODE_CHARGING, 0, 3600, 80.0, 0)
        failed = run_execute_test(
            my_predbat,
            "control_monitor_read_only",
            charge_window_best=[{"start": 12 * 60, "end": 13 * 60, "average": 1}],
            charge_limit_best=[10, 10],
            set_charge_window=True,
            set_export_window=True,
            read_only=True,
            assert_status="Read-Only",
            reserve=0,
            assert_immediate_charge_soc_target_array=[-1, -1],
            assert_immediate_discharge_soc_target_array=[-1, -1],
        )
        if my_predbat.control_monitor.tracking:
            print("ERROR: read-only plan run left expectations {}".format(my_predbat.control_monitor.tracking))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        my_predbat.set_read_only = saved_read_only
    return failed


def test_control_monitor_read_only_between_plan_runs(my_predbat):
    """Read-only switched on after the plan ran: the next poll clears the expectations and counts nothing."""
    saved_monitor = my_predbat.control_monitor
    saved_read_only = my_predbat.set_read_only
    saved_power = [inverter.battery_power for inverter in my_predbat.inverters]
    my_predbat.control_monitor = ControlMonitor()
    failed = False
    try:
        if control_monitor_charging_scenario(my_predbat, "control_monitor_read_only_poll"):
            return True
        monitor = my_predbat.control_monitor
        entered = align_entry_to_slot(monitor)
        for inverter in my_predbat.inverters:
            inverter.battery_power = 0
        my_predbat.set_read_only = True
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120):
            my_predbat.observe_control_failures(now=entered + offset)
        if monitor.total != 0 or monitor.tracking:
            print("ERROR: counted in read-only mode: total {} tracking {}".format(monitor.total, monitor.tracking))
            failed = True
    finally:
        my_predbat.set_read_only = saved_read_only
        my_predbat.control_monitor = saved_monitor
        for inverter, power in zip(my_predbat.inverters, saved_power):
            inverter.battery_power = power
    return failed


def test_control_monitor_calibration_records_nothing(my_predbat):
    """Calibration on any inverter clears every expectation."""
    failed = balance_fixture(my_predbat, "control_monitor_calibration_setup")
    if failed:
        return failed
    saved_monitor = my_predbat.control_monitor
    saved_calibration = [inverter.in_calibration for inverter in my_predbat.inverters]
    my_predbat.control_monitor = ControlMonitor()
    try:
        my_predbat.control_monitor.set_expectation(0, MODE_CHARGING, 0, 3600, 80.0, 0)
        my_predbat.inverters[1].in_calibration = True
        my_predbat.execute_plan()
        if my_predbat.control_monitor.tracking:
            print("ERROR: calibration left expectations {}".format(my_predbat.control_monitor.tracking))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        for inverter, calibration in zip(my_predbat.inverters, saved_calibration):
            inverter.in_calibration = calibration
            inverter.adjust_charge_rate(inverter.battery_rate_max_charge * MINUTE_WATT)
            inverter.adjust_discharge_rate(inverter.battery_rate_max_discharge * MINUTE_WATT)
    return failed


def test_control_monitor_uses_written_rate(my_predbat):
    """
    The rate judged is the one apply_inverter_rates actually wrote: a balancer hold at 0W is not
    judged, an unclaimed rate resolves to max when rates are reset, and to None when they are not.
    """
    failed = False
    inverter = my_predbat.inverters[0]
    try:
        my_predbat.apply_inverter_rates(inverter, {"charge_rate": 0, "discharge_rate": None, "reset_rates": True})
        if inverter.requested_charge_w != 0 or inverter.requested_discharge_w != int(inverter.battery_rate_max_discharge * MINUTE_WATT):
            print("ERROR: written rates not recorded: charge {} discharge {}".format(inverter.requested_charge_w, inverter.requested_discharge_w))
            failed = True
        monitor = ControlMonitor()
        monitor.set_expectation(0, MODE_CHARGING, 0, 3600, 80.0, 0)
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120):
            monitor.observe(0, 0, 10.0, inverter.requested_charge_w, inverter.requested_discharge_w, offset)
        if monitor.total != 0:
            print("ERROR: a balancer hold at 0W was judged as a failure")
            failed = True
        my_predbat.apply_inverter_rates(inverter, {"charge_rate": None, "discharge_rate": None, "reset_rates": False})
        if inverter.requested_charge_w is not None or inverter.requested_discharge_w is not None:
            print("ERROR: an unwritten rate should record None, got {} / {}".format(inverter.requested_charge_w, inverter.requested_discharge_w))
            failed = True
    finally:
        my_predbat.apply_inverter_rates(inverter, {"charge_rate": None, "discharge_rate": None, "reset_rates": True})
    return failed


EXPECTED_RATE_SETTINGS = (
    "battery_charge_power_curve",
    "battery_discharge_power_curve",
    "battery_temperature_charge_curve",
    "battery_temperature_discharge_curve",
    "inverter_hybrid",
    "soc_max",
    "battery_rate_max_charge",
    "battery_rate_max_discharge",
    "battery_charge_rate_grid",
    "battery_discharge_rate_grid",
)


def expected_rate_inverter(my_predbat, soc_kw=5.0, soc_max=10.0):
    """A standalone 1kW inverter, written 1000W each way, for the control-monitor observation tests."""
    inverter = ActiveTestInverter(0, soc_kw, soc_max, my_predbat.now_utc)
    inverter.requested_charge_w = 1000
    inverter.requested_discharge_w = 1000
    return inverter


def test_expected_battery_rates(my_predbat):
    """
    The rate the monitor judges against is what the battery can deliver: the written rate capped
    by the charge/discharge curve and temperature, and for discharge by the AC and export headroom
    left after PV. A rate that was never written stays None.
    """
    failed = False
    saved = {name: getattr(my_predbat, name) for name in EXPECTED_RATE_SETTINGS}

    def check(name, inverter, expect):
        """Compare expected_battery_rates() for inverter against expect, reporting a mismatch."""
        got = my_predbat.expected_battery_rates(inverter)
        if got != expect:
            print("ERROR: expected_battery_rates {}: got {} expected {}".format(name, got, expect))
            return True
        return False

    def check_fraction(name, inverter, expect):
        """Compare charge_taper_fraction() for inverter against expect (to 6 places), reporting a mismatch."""
        got = my_predbat.charge_taper_fraction(inverter)
        if (got is None) != (expect is None) or (got is not None and abs(got - expect) > 1e-6):
            print("ERROR: charge_taper_fraction {}: got {} expected {}".format(name, got, expect))
            return True
        return False

    try:
        my_predbat.battery_charge_power_curve = {}
        my_predbat.battery_discharge_power_curve = {}
        my_predbat.battery_temperature_charge_curve = {}
        my_predbat.battery_temperature_discharge_curve = {}
        my_predbat.inverter_hybrid = True
        # The rate grids are built for the fleet: here one battery the size of the test inverter
        my_predbat.soc_max = 10.0
        my_predbat.battery_rate_max_charge = 1000 / MINUTE_WATT
        my_predbat.battery_rate_max_discharge = 1000 / MINUTE_WATT
        my_predbat.apply_rate_grids()

        failed |= check("no limits", expected_rate_inverter(my_predbat), (1000, 1000))

        inverter = expected_rate_inverter(my_predbat)
        inverter.requested_charge_w = None
        inverter.requested_discharge_w = None
        failed |= check("unwritten rates", inverter, (None, None))

        # Taper near full: the curve allows 40% of max at this SoC
        my_predbat.battery_charge_power_curve = {percent: 0.4 for percent in range(101)}
        my_predbat.battery_discharge_power_curve = {percent: 0.5 for percent in range(101)}
        my_predbat.apply_rate_grids()
        failed |= check("charge/discharge curve", expected_rate_inverter(my_predbat, soc_kw=9.5), (400, 500))
        # A curve that only falls off near full: charge_taper_fraction() is its value at this SoC over its peak
        my_predbat.battery_charge_power_curve = {percent: (1.0 if percent < 90 else 0.4) for percent in range(101)}
        my_predbat.apply_rate_grids()
        inverter = expected_rate_inverter(my_predbat, soc_kw=9.5)
        failed |= check("SoC taper", inverter, (400, 500))
        failed |= check_fraction("SoC taper", inverter, 0.4)
        # The fraction is the curve's, whatever was written: 300W written (under the curve's 400W) gives the same
        inverter.requested_charge_w = 300
        failed |= check("SoC taper, low written rate", inverter, (300, 500))
        failed |= check_fraction("SoC taper, low written rate", inverter, 0.4)
        failed |= check_fraction("below the taper", expected_rate_inverter(my_predbat, soc_kw=5.0), 1.0)
        inverter.requested_charge_w = None
        failed |= check_fraction("unwritten rate", inverter, None)
        my_predbat.battery_charge_power_curve = {}
        my_predbat.battery_discharge_power_curve = {}
        my_predbat.apply_rate_grids()

        # Cold battery: 0C allows 0.05C on a 10kWh battery = 500W charge, 0.03C = 300W discharge
        my_predbat.battery_temperature_charge_curve = {0: 0.05}
        my_predbat.battery_temperature_discharge_curve = {0: 0.03}
        my_predbat.apply_rate_grids()
        inverter = expected_rate_inverter(my_predbat)
        inverter.battery_temperature = 0
        failed |= check("temperature cap", inverter, (500, 300))
        # A cold battery's cap applies at every SoC, so it does not count as a taper
        failed |= check_fraction("temperature cap", inverter, 1.0)
        my_predbat.battery_temperature_charge_curve = {}
        my_predbat.battery_temperature_discharge_curve = {}

        my_predbat.apply_rate_grids()

        # Hybrid with 3kW of PV on a 3.6kW AC limit: only 600W of AC headroom left for the battery
        inverter = expected_rate_inverter(my_predbat)
        inverter.inverter_limit = 3600 / MINUTE_WATT
        inverter.pv_power = 3000
        failed |= check("AC headroom", inverter, (1000, 600))

        # PV beyond the AC limit leaves no headroom at all
        inverter.pv_power = 5000
        failed |= check("no AC headroom", inverter, (1000, 0))

        # Not hybrid: the AC limit does not cap the battery, the export limit still does - 2kW export
        # plus 500W of load less 1.8kW of PV leaves 700W
        my_predbat.inverter_hybrid = False
        inverter = expected_rate_inverter(my_predbat)
        inverter.inverter_limit = 1000 / MINUTE_WATT
        inverter.export_limit = 2000 / MINUTE_WATT
        inverter.load_power = 500
        inverter.pv_power = 1800
        failed |= check("export headroom, not hybrid", inverter, (1000, 700))

        # A limit of 0 is a zero-export site, as the plan reads it: only the 500W of load less the
        # 1.8kW of PV would be left, so none
        inverter.export_limit = 0
        failed |= check("zero export limit", inverter, (1000, 0))

        # Zero export with 800W of load and 300W of PV: the battery can cover the other 500W
        inverter.load_power = 800
        inverter.pv_power = 300
        failed |= check("zero export limit, load to cover", inverter, (1000, 500))

        # An unset limit is the 99999W default: no cap from it
        inverter.export_limit = EXPORT_LIMIT_DEFAULT_W / MINUTE_WATT
        failed |= check("export limit unset", inverter, (1000, 1000))
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    return failed


def test_control_monitor_tapered_charge_not_failing(my_predbat):
    """
    A battery near full charging at its tapered rate is not a failure: 150W against 1000W written
    would be, but the curve only allows 400W here and 150W is well within that.
    """
    saved_monitor = my_predbat.control_monitor
    saved_inverters = my_predbat.inverters
    saved = {name: getattr(my_predbat, name) for name in EXPECTED_RATE_SETTINGS}
    failed = False

    def run_slot():
        """Charge one inverter at 150W for a slot past grace, returning the count the monitor reached."""
        inverter = expected_rate_inverter(my_predbat, soc_kw=9.5)
        inverter.battery_power = -150
        my_predbat.inverters = [inverter]
        my_predbat.control_monitor = ControlMonitor()
        my_predbat.control_monitor.set_expectation(0, MODE_CHARGING, 0, 10**10, 100.0, 0)
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120, GRACE_S + 180):
            my_predbat.observe_control_failures(now=offset)
        return my_predbat.control_monitor.total

    try:
        my_predbat.soc_max = 10.0
        my_predbat.battery_rate_max_charge = 1000 / MINUTE_WATT
        my_predbat.battery_rate_max_discharge = 1000 / MINUTE_WATT
        my_predbat.battery_charge_power_curve = {}
        my_predbat.apply_rate_grids()
        if run_slot() != 1:
            print("ERROR: setup - 150W against a flat-curve 1000W should fail, so this test proves nothing")
            failed = True
        my_predbat.battery_charge_power_curve = {percent: 0.4 for percent in range(101)}
        my_predbat.apply_rate_grids()
        total = run_slot()
        if total != 0:
            print("ERROR: charging at the tapered rate was judged a failure, total {}".format(total))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        my_predbat.inverters = saved_inverters
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    return failed


def test_control_monitor_deep_taper_judges_stall_only(my_predbat):
    """
    #6817: where the curve's fall-off near full cuts the 1000W written to 300W, the battery's BMS
    sets the rate, so 70W (under 25% of the curve's 300W) is not a failure - only a stalled battery
    (20W) is. A milder cut to 800W is still judged at 25%, so 150W fails there, and so does 70W
    on a cold battery capped to 300W at every SoC: that cap is the temperature, not the taper. With
    only 500W written (under the curve's 1000W peak, as an inverter or fuse limit would leave it) the
    300W taper is still the taper, so 70W still passes there.
    """
    saved_monitor = my_predbat.control_monitor
    saved_inverters = my_predbat.inverters
    saved = {name: getattr(my_predbat, name) for name in EXPECTED_RATE_SETTINGS}
    failed = False

    def run_slot(power, soc_kw=9.5, temperature=20, written_w=1000):
        """Charge one inverter (near full by default) at power W for a slot past grace, returning the count the monitor reached."""
        inverter = expected_rate_inverter(my_predbat, soc_kw=soc_kw)
        inverter.requested_charge_w = written_w
        inverter.battery_power = power
        inverter.battery_temperature = temperature
        my_predbat.inverters = [inverter]
        my_predbat.control_monitor = ControlMonitor()
        my_predbat.control_monitor.set_expectation(0, MODE_CHARGING, 0, 10**10, 100.0, 0)
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120, GRACE_S + 180):
            my_predbat.observe_control_failures(now=offset)
        return my_predbat.control_monitor.total

    try:
        my_predbat.soc_max = 10.0
        my_predbat.battery_rate_max_charge = 1000 / MINUTE_WATT
        my_predbat.battery_rate_max_discharge = 1000 / MINUTE_WATT
        my_predbat.battery_temperature_charge_curve = {}
        my_predbat.battery_charge_power_curve = {percent: (1.0 if percent < 90 else 0.3) for percent in range(101)}
        my_predbat.apply_rate_grids()
        for power, expect, what in ((-70, 0, "charging at 70W in the taper"), (-20, 1, "stalled at 20W in the taper")):
            total = run_slot(power)
            if total != expect:
                print("ERROR: {} counted {} failures, expected {}".format(what, total, expect))
                failed = True
        # 500W written, under the curve's peak: the taper test must not compare against the written rate
        total = run_slot(-70, written_w=500)
        if total != 0:
            print("ERROR: charging at 70W in the taper with 500W written counted {} failures, expected 0".format(total))
            failed = True
        my_predbat.battery_charge_power_curve = {percent: (1.0 if percent < 90 else 0.8) for percent in range(101)}
        my_predbat.apply_rate_grids()
        total = run_slot(-150)
        if total != 1:
            print("ERROR: 150W against a mild 800W cap counted {} failures, expected 1".format(total))
            failed = True
        # Cold: 0C allows 0.03C on a 10kWh battery = 300W at every SoC, so half-full is not in the taper
        my_predbat.battery_charge_power_curve = {}
        my_predbat.battery_temperature_charge_curve = {0: 0.03}
        my_predbat.apply_rate_grids()
        total = run_slot(-70, soc_kw=5.0, temperature=0)
        if total != 1:
            print("ERROR: 70W against a cold battery's 300W cap at half full counted {} failures, expected 1".format(total))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        my_predbat.inverters = saved_inverters
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    return failed


def test_control_monitor_invalid_battery_power_not_judged(my_predbat):
    """An unreadable battery_power (read as 0W) is not judged at all, so it can never fail a slot."""
    saved_monitor = my_predbat.control_monitor
    saved_inverters = my_predbat.inverters
    failed = False
    try:
        inverter = expected_rate_inverter(my_predbat)
        inverter.battery_power = 0
        inverter.battery_power_valid = False
        my_predbat.inverters = [inverter]
        monitor = ControlMonitor()
        my_predbat.control_monitor = monitor
        monitor.set_expectation(0, MODE_CHARGING, 0, 10**10, 100.0, 0)
        for offset in (GRACE_S, GRACE_S + 60, GRACE_S + 120, GRACE_S + 180):
            my_predbat.observe_control_failures(now=offset)
        if monitor.total != 0 or monitor.tracking[0]["last_observed_at"] is not None:
            print("ERROR: an invalid battery_power reading was judged: total {} tracking {}".format(monitor.total, monitor.tracking[0]))
            failed = True
        inverter.battery_power_valid = True
        for offset in (GRACE_S + 240, GRACE_S + 300, GRACE_S + 360):
            my_predbat.observe_control_failures(now=offset)
        if monitor.total != 1:
            print("ERROR: a valid 0W reading should be judged once readable again, total {}".format(monitor.total))
            failed = True
    finally:
        my_predbat.control_monitor = saved_monitor
        my_predbat.inverters = saved_inverters
    return failed


def test_inverter_reads_battery_export_permitted(my_predbat):
    """
    refresh_config() bars battery export only on an explicit off/false from battery_export_permitted (GH#5710).

    A missing or unavailable entity must leave export planning as it was, so a Powerwall whose sensor has not
    been published yet - or any inverter that does not set the arg - keeps planning exports.
    """
    print("  - test_inverter_reads_battery_export_permitted")
    from inverter import Inverter

    failed = False
    entity = "binary_sensor.predbat_test_battery_export_permitted"
    saved_type = my_predbat.args.get("inverter_type")
    had_arg = "battery_export_permitted" in my_predbat.args
    saved_arg = my_predbat.args.get("battery_export_permitted")
    saved_state = my_predbat.ha_interface.dummy_items.get(entity)
    try:
        my_predbat.args["inverter_type"] = "GE"
        my_predbat.args.pop("battery_export_permitted", None)
        inverter = Inverter(my_predbat, 0, quiet=True)
        if not inverter.inv_battery_export_permitted:
            print("ERROR: battery export should be permitted when battery_export_permitted is not configured")
            failed = True

        my_predbat.args["battery_export_permitted"] = [entity]
        for state, expected in (("off", False), ("on", True), ("unavailable", True), (None, True)):
            my_predbat.ha_interface.dummy_items[entity] = state
            inverter.refresh_config(quiet=True)
            if inverter.inv_battery_export_permitted != expected:
                print("ERROR: battery_export_permitted entity state {} should give {}, got {}".format(state, expected, inverter.inv_battery_export_permitted))
                failed = True
    finally:
        if saved_type is None:
            my_predbat.args.pop("inverter_type", None)
        else:
            my_predbat.args["inverter_type"] = saved_type
        if had_arg:
            my_predbat.args["battery_export_permitted"] = saved_arg
        else:
            my_predbat.args.pop("battery_export_permitted", None)
        if saved_state is None:
            my_predbat.ha_interface.dummy_items.pop(entity, None)
        else:
            my_predbat.ha_interface.dummy_items[entity] = saved_state
    return failed


def test_fetch_inverter_data_battery_export_not_permitted(my_predbat):
    """
    An inverter that may not export battery energy turns off export window planning for the fleet (GH#5710).

    Only calculate_best_export goes: set_export_window must stay on, or an export window already on the
    inverter would never be switched off. Any change in the answer invalidates the plan, since a reused or
    restored plan may still hold export windows. A permitted inverter is the control and leaves all of it alone.
    """
    print("  - test_fetch_inverter_data_battery_export_not_permitted")
    failed = False
    saved = (my_predbat.inverters, my_predbat.args.get("num_inverters"), my_predbat.calculate_best_export, my_predbat.set_export_window, my_predbat.plan_valid, my_predbat.battery_export_permitted)
    try:
        my_predbat.battery_export_permitted = True
        # (inverter permitted, calculate_best_export after, plan still valid after)
        for permitted, expected, plan_valid in ((True, True, True), (False, False, False), (False, False, True), (True, True, False)):
            inverter = ActiveTestInverter(0, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)
            inverter.inv_battery_export_permitted = permitted
            my_predbat.inverters = [inverter]
            my_predbat.args["num_inverters"] = 1
            my_predbat.calculate_best_export = True
            my_predbat.set_export_window = True
            my_predbat.plan_valid = True
            my_predbat.fetch_inverter_data()
            if my_predbat.calculate_best_export != expected:
                print("ERROR: battery export permitted={} should leave calculate_best_export {}, got {}".format(permitted, expected, my_predbat.calculate_best_export))
                failed = True
            if not my_predbat.set_export_window:
                print("ERROR: battery export permitted={} must leave set_export_window on".format(permitted))
                failed = True
            if my_predbat.plan_valid != plan_valid:
                print("ERROR: battery export permitted={} should leave plan_valid {}, got {}".format(permitted, plan_valid, my_predbat.plan_valid))
                failed = True
    finally:
        my_predbat.inverters, num_inverters, my_predbat.calculate_best_export, my_predbat.set_export_window, my_predbat.plan_valid, my_predbat.battery_export_permitted = saved
        if num_inverters is None:
            my_predbat.args.pop("num_inverters", None)
        else:
            my_predbat.args["num_inverters"] = num_inverters
    return failed


def test_reserve_above_soc_inverter_types():
    """Only the inverter types that charge up to a reserve above their SoC opt in to a hold reserve that never leads the SoC."""
    from config import INVERTER_DEF

    failed = False
    opted_in = sorted(name for name, idef in INVERTER_DEF.items() if idef.get("reserve_above_soc_charges_from_grid", False))
    if opted_in != ["EnphaseCloud", "TESLA"]:
        print("ERROR: reserve_above_soc_charges_from_grid should be set for EnphaseCloud and TESLA only, got {}".format(opted_in))
        failed = True
    return failed


def test_hold_in_charge_window_inverter_types(my_predbat):
    """Only SolisCloud holds in a live charge window, the flag reaches a real Inverter, and a timed pause overrides it (#6333)."""
    from config import INVERTER_DEF
    from inverter import Inverter

    failed = False
    opted_in = sorted(name for name, idef in INVERTER_DEF.items() if idef.get("hold_in_charge_window", False))
    if opted_in != ["SolisCloud"]:
        print("ERROR: hold_in_charge_window should be set for SolisCloud only, got {}".format(opted_in))
        failed = True
    # An Inverter adds dummy entities to args for the settings its type lacks, so all of args is put back
    saved_args = my_predbat.args
    my_predbat.args = copy.deepcopy(saved_args)
    saved_solis = dict(INVERTER_DEF["SolisCloud"])
    my_predbat.args["givtcp_rest"] = None
    try:
        for inverter_type, timed_pause, expected in (("SolisCloud", False, True), ("TESLA", False, False), ("EnphaseCloud", False, False), ("GE", True, False), ("SolisCloud", True, False)):
            if inverter_type == "SolisCloud":
                INVERTER_DEF["SolisCloud"]["has_timed_pause"] = timed_pause
            my_predbat.args["inverter_type"] = [inverter_type]
            inverter = Inverter(my_predbat, 0, quiet=True)
            if inverter.inv_hold_in_charge_window is not expected:
                print("ERROR: {} inverter (timed pause {}) has inv_hold_in_charge_window {}, expected {}".format(inverter_type, timed_pause, inverter.inv_hold_in_charge_window, expected))
                failed = True
    finally:
        INVERTER_DEF["SolisCloud"].clear()
        INVERTER_DEF["SolisCloud"].update(saved_solis)
        my_predbat.args = saved_args
    return failed


def test_explicit_inverter_mode_types(my_predbat):
    """
    Only SolisCloud takes Predbat's own modes: a real Inverter writes them to its select, once per change, and never
    Eco/Timed Export, while any other type ignores them (#6333).
    """
    from config import INVERTER_DEF
    from inverter import Inverter

    failed = False
    opted_in = sorted(name for name, idef in INVERTER_DEF.items() if idef.get("explicit_inverter_mode", False))
    if opted_in != ["SolisCloud"]:
        print("ERROR: explicit_inverter_mode should be set for SolisCloud only, got {}".format(opted_in))
        failed = True

    select = "select.predbat_solis_abc123_inverter_mode"
    dummy_items = my_predbat.ha_interface.dummy_items
    saved_args = my_predbat.args
    saved_items = dict(dummy_items)
    try:
        for inverter_type, takes_modes in (("SolisCloud", True), ("TESLA", False), ("GE", False)):
            my_predbat.args = copy.deepcopy(saved_args)
            my_predbat.args["givtcp_rest"] = None
            my_predbat.args["inverter_type"] = [inverter_type]
            my_predbat.args["inverter_mode"] = [select]
            dummy_items[select] = "Demand"
            inverter = Inverter(my_predbat, 0, quiet=True)
            if takes_modes and my_predbat.args["inverter_mode"][0] != select:
                print("ERROR: {} should keep the select it was bound to, got {}".format(inverter_type, my_predbat.args["inverter_mode"]))
                failed = True

            writes = []

            def record_option(name, entity_id, value):
                """Record the write and show it as the select would."""
                writes.append((name, entity_id, value))
                dummy_items[entity_id] = value
                return True

            inverter.write_and_poll_option = record_option
            for mode in ("Demand", "Hold", "Hold", "Freeze Export", "Exporting", "Charging", "Demand"):
                inverter.set_explicit_mode(mode)
            expected = [("inverter_mode", select, mode) for mode in ("Hold", "Freeze Export", "Exporting", "Charging", "Demand")] if takes_modes else []
            if writes != expected:
                print("ERROR: {} set_explicit_mode should write {}, got {}".format(inverter_type, expected, writes))
                failed = True
            if takes_modes:
                writes.clear()
                inverter.adjust_inverter_mode(True)
                inverter.adjust_inverter_mode(False)
                if writes or dummy_items[select] != "Demand":
                    print("ERROR: {} adjust_inverter_mode should leave the select alone, got {}".format(inverter_type, writes))
                    failed = True

        # With no select bound there is nothing to tell, and it falls back to a dummy sensor rather than failing
        my_predbat.args = copy.deepcopy(saved_args)
        my_predbat.args["givtcp_rest"] = None
        my_predbat.args["inverter_type"] = ["SolisCloud"]
        my_predbat.args.pop("inverter_mode", None)
        Inverter(my_predbat, 0, quiet=True)
        if not str(my_predbat.args["inverter_mode"][0]).startswith("sensor."):
            print("ERROR: SolisCloud with no select bound should use a dummy sensor, got {}".format(my_predbat.args["inverter_mode"]))
            failed = True
    finally:
        my_predbat.args = saved_args
        dummy_items.clear()
        dummy_items.update(saved_items)
    return failed


def test_explicit_mode_when_balancing(my_predbat):
    """Balancing that stops a charge tells an explicit-mode inverter so: a freeze export in Demand, a hold in a charge (#6333)."""
    failed = False
    inverter = ActiveTestInverter(0, 0, 10.0, my_predbat.now_utc)
    inverter.inv_explicit_inverter_mode = True
    for mode, charge_rate, expected in (
        ("Demand", 0, "Freeze Export"),
        ("Charging", 0, "Hold"),
        ("Hold", 0, "Hold"),
        ("Freeze Export", 0, "Freeze Export"),
        ("Exporting", 0, "Exporting"),
        ("Demand", 1000, "Demand"),
        ("Charging", 1000, "Charging"),
    ):
        my_predbat.apply_inverter_rates(inverter, {"charge_rate": charge_rate, "discharge_rate": 1000, "owner": None, "reset_rates": True, "inverter_mode": mode})
        if inverter.explicit_mode != expected:
            print("ERROR: {} balanced to a charge rate of {} should be {}, got {}".format(mode, charge_rate, expected, inverter.explicit_mode))
            failed = True
    return failed


class WriteRecordingInverter(ActiveTestInverter):
    """Test inverter that records, in order, each write that changes its charge window, rates, target, reserve or mode, as the real one sends nothing otherwise."""

    def __init__(self, *args, **kwargs):
        """Start in Demand: no charge window, full rates and nothing recorded."""
        super().__init__(*args, **kwargs)
        self.soc_target = 100
        self.registers = None
        self.writes = []

    def record(self, name, old, new):
        """Record a write of new to name, if it differs from old."""
        if old != new:
            self.writes.append((name, new))

    def window(self):
        """The charge window last written as (start, end) minutes, or None when it is off."""
        return (self.charge_start_time_minutes, self.charge_end_time_minutes) if self.charge_time_enable else None

    def disable_charge_window(self):
        """Record the window being turned off, then park its times beyond the horizon as the real one does."""
        self.record("window", self.registers, None)
        self.registers = None
        super().disable_charge_window()
        self.charge_start_time_minutes = self.charge_end_time_minutes = 9999

    def adjust_charge_window(self, charge_start_time, charge_end_time, minutes_now):
        """Record the window, then apply it as usual."""
        old = self.registers
        super().adjust_charge_window(charge_start_time, charge_end_time, minutes_now)
        self.record("window", old, self.window())
        self.registers = self.window()

    def adjust_charge_rate(self, charge_rate, notify=True):
        """Record the rate, then apply it as usual."""
        self.record("charge_rate", self.charge_rate, charge_rate)
        super().adjust_charge_rate(charge_rate, notify=notify)

    def adjust_discharge_rate(self, discharge_rate, notify=True, strict_limit=False):
        """Record the rate, then apply it as usual."""
        self.record("discharge_rate", self.discharge_rate, discharge_rate)
        return super().adjust_discharge_rate(discharge_rate, notify=notify, strict_limit=strict_limit)

    def adjust_battery_target(self, soc, isCharging=False, isExporting=False, isFreezeCharge=False):
        """Record the target, then apply it as usual."""
        self.record("target", self.soc_target, soc)
        super().adjust_battery_target(soc, isCharging=isCharging, isExporting=isExporting, isFreezeCharge=isFreezeCharge)

    def set_explicit_mode(self, mode):
        """Record the mode, then keep it as usual."""
        if self.inv_explicit_inverter_mode:
            self.record("mode", self.explicit_mode, mode)
        super().set_explicit_mode(mode)

    def adjust_reserve(self, reserve):
        """Record the reserve after its clamp to the minimum, then apply it as usual."""
        self.record("reserve", self.reserve_percent_current, max(reserve, self.reserve_percent))
        super().adjust_reserve(reserve)


def test_soliscloud_hold_in_charge_window(my_predbat):
    """
    A SolisCloud inverter holds in a live charge window at a rate of 0, with the reserve left at its minimum (#6333).

    It charges from the grid at full rate with the reserve at or above its SoC, so every hold on the reserve cycled the battery,
    and nothing else stops its discharge outside a slot. It is also told which mode it is in, as a freeze export sets a rate of 0
    too. The flags come from INVERTER_DEF, so this fails if SolisCloud loses its own. The battery is the reporter's 13.104kWh and the minimum reserve 8%.
    """
    from config import INVERTER_DEF

    failed = False
    soc_max = 13.104
    solis = INVERTER_DEF["SolisCloud"]
    noon = 12 * 60
    target = 33 * soc_max / 100.0
    freeze = 1
    demand_state = {"window": None, "charge_rate": 1000, "discharge_rate": 1000, "target": 100, "active": False, "mode": "Demand"}
    # The freezes here are tracked by the control-failure monitor, which must not carry on to the inverters put back afterwards
    saved = {name: getattr(my_predbat, name) for name in ("control_monitor", "inverters", "set_freeze_export_during_demand", "iboost_enable", "iboost_prevent_discharge", "iboost_running_full")}
    saved_num_inverters = my_predbat.args.get("num_inverters")
    my_predbat.control_monitor = ControlMonitor()
    inverter = WriteRecordingInverter(0, 0, soc_max, my_predbat.now_utc)
    inverter.inv_can_span_midnight = solis["can_span_midnight"]
    my_predbat.inverters = [inverter]
    my_predbat.args["num_inverters"] = 1

    def start_from(state):
        """Put the inverter in a state left by an earlier cycle."""
        inverter.registers = state["window"]
        inverter.charge_time_enable = state["window"] is not None
        inverter.charge_start_time_minutes, inverter.charge_end_time_minutes = state["window"] or (9999, 9999)
        inverter.charge_rate = state["charge_rate"]
        inverter.discharge_rate = state["discharge_rate"]
        inverter.soc_target = state["target"]
        inverter.charge_window_hold_active = state["active"]
        inverter.explicit_mode = state["mode"]

    def held(start, end, percent):
        """The state a hold at percent leaves in a window from start to end."""
        return {"window": (start, end), "charge_rate": 0, "discharge_rate": 0, "target": percent, "active": True, "mode": "Hold"}

    def cycle(name, soc_percent, status, expect, writes=None, limit=None, planned=(noon, noon + 60), car=False, now=noon, state=None, flag=solis["hold_in_charge_window"], **kwargs):
        """Run one cycle, from state or carrying on from the last one, checking what it ends on and the writes that took it there."""
        if state is not None:
            start_from(state)
        inverter.inv_explicit_inverter_mode = flag
        inverter.writes = []
        bad = run_execute_test(
            my_predbat,
            "soliscloud_window_hold_" + name,
            charge_window_best=[{"start": planned[0], "end": planned[1], "average": 1}] if limit is not None else [],
            charge_limit_best=[limit] if limit is not None else [],
            car_charging_now=car,
            soc_kw=dp3(soc_percent * soc_max / 100.0),
            soc_max=soc_max,
            minutes_now=now,
            set_charge_window=True,
            set_export_window=True,
            has_timed_pause=solis["has_timed_pause"],
            has_target_soc=solis["has_target_soc"],
            has_charge_enable_time=solis["has_charge_enable_time"],
            hold_in_charge_window=flag,
            inverter_hybrid=True,
            inverter_charge_time_minutes_start=inverter.charge_start_time_minutes,
            inverter_charge_time_minutes_end=inverter.charge_end_time_minutes,
            assert_status=status,
            assert_charge_time_enable=expect["window"] is not None,
            assert_charge_start_time_minutes=(expect["window"] or (None, None))[0],
            assert_charge_end_time_minutes=(expect["window"] or (None, None))[1],
            assert_charge_rate=expect["charge_rate"],
            assert_discharge_rate=expect["discharge_rate"],
            assert_soc_target=expect["target"],
            **dict({"assert_reserve": 0, "assert_immediate_charge_soc_target_array": [expect["target"] if limit is not None and expect["window"] else soc_percent if car or expect["active"] else 0]}, **kwargs),
        )
        if inverter.charge_window_hold_active is not expect["active"]:
            print("ERROR: soliscloud_window_hold_{} charge_window_hold_active should be {}".format(name, expect["active"]))
            bad = True
        if flag and inverter.explicit_mode != expect["mode"]:
            print("ERROR: soliscloud_window_hold_{} mode should be {} got {}".format(name, expect["mode"], inverter.explicit_mode))
            bad = True
        if writes is not None and inverter.writes != writes:
            print("ERROR: soliscloud_window_hold_{} should write {} got {}".format(name, writes, inverter.writes))
            bad = True
        # Whatever else a hold does, the reserve is never touched, and its window only opens once it cannot charge
        names = [write for write, _ in inverter.writes]
        if expect["active"] and "reserve" in names:
            print("ERROR: soliscloud_window_hold_{} should leave the reserve at its minimum, got {}".format(name, inverter.writes))
            bad = True
        return bad

    def entry_writes(start, end, percent):
        """The writes that take the inverter from Demand to a hold, in the order that cannot start a charge."""
        return [("target", percent), ("charge_rate", 0), ("discharge_rate", 0), ("mode", "Hold"), ("window", (start, end))]

    try:
        # Entering each kind of hold from Demand
        hour = (noon, noon + 60)
        for name, soc_percent, limit, car, status, percent in (
            ("at_target", 33, target, False, "Hold charging", 33),
            ("just_above_target", 34, target, False, "Hold charging", 33),
            ("at_target_car", 33, target, True, "Hold charging, Hold for car", 33),
            ("freeze", 75, freeze, False, "Freeze charging", 75),
            # The 24 Nov and 27 Dec captures: a freeze charge with the car charging
            ("freeze_car", 75, freeze, True, "Freeze charging, Hold for car", 75),
            ("car_only", 34, None, True, "Hold for car", 34),
            # Well above the target the plan has the battery cover the house, but not the car
            ("above_target_car", 50, target, True, "Hold charging, Hold for car", 50),
        ):
            failed |= cycle(name, soc_percent, status, held(*hour, percent), entry_writes(*hour, percent), limit=limit, car=car, state=demand_state)
            failed |= cycle(name + "_again", soc_percent, status, held(*hour, percent), [], limit=limit, car=car, now=noon + 5)
        my_predbat.iboost_enable = my_predbat.iboost_prevent_discharge = my_predbat.iboost_running_full = True
        failed |= cycle("iboost_only", 34, "Hold for iBoost", held(*hour, 34), entry_writes(*hour, 34), state=demand_state)
        for name in ("iboost_enable", "iboost_prevent_discharge", "iboost_running_full"):
            setattr(my_predbat, name, saved[name])

        # The window would stop the battery covering the house, so it stays off until the SoC is within 1% of the target...
        failed |= cycle("above_target", 35, "Hold charging", demand_state, [], limit=target, state=demand_state)
        # ... unless the user does not want it to discharge in a charge window
        failed |= cycle("above_target_no_discharge", 35, "Hold charging", held(*hour, 33), entry_writes(*hour, 33), limit=target, state=demand_state, set_discharge_during_charge=False)

        # A dip of 1% below the target stays held. More charges again, as does 1% with no hold to keep
        charging = {"window": hour, "charge_rate": 1000, "discharge_rate": 1000, "target": 33, "active": False, "mode": "Charging"}
        failed |= cycle("dip_kept", 32, "Hold charging", held(*hour, 33), [], limit=target, now=noon + 5, state=held(*hour, 33))
        failed |= cycle("dip_too_far", 31, "Charging", charging, [("charge_rate", 1000), ("discharge_rate", 1000), ("mode", "Charging")], limit=target, now=noon + 10)
        failed |= cycle("dip_without_hold", 32, "Charging", charging, [], limit=target, now=noon + 15)
        failed |= cycle("target_reached", 33, "Hold charging", held(*hour, 33), [("charge_rate", 0), ("discharge_rate", 0), ("mode", "Hold")], limit=target, now=noon + 20)
        # A charge to 100% carries on through 99%, even from a hold, and is held once it is there
        failed |= cycle("full_target", 99, "Charging", dict(charging, target=100), limit=soc_max, now=noon + 25)
        failed |= cycle("full_target_reached", 100, "Hold charging", held(*hour, 100), [("charge_rate", 0), ("discharge_rate", 0), ("mode", "Hold")], limit=soc_max, now=noon + 30)

        # The end of the hold: the window goes off and the rates come back, as in any Demand cycle
        demand_after = dict(demand_state, target=75)
        release = [("window", None), ("charge_rate", 1000), ("discharge_rate", 1000), ("mode", "Demand")]
        failed |= cycle("ended", 75, "Demand", demand_after, release, now=noon + 60, state=held(*hour, 75))

        # A car hold with no charge planned: the window is extended before it runs out, about twice an hour
        failed |= cycle("car_start", 75, "Hold for car", held(noon, noon + 60, 75), car=True, now=noon + 10, state=demand_state)
        failed |= cycle("car_mid", 75, "Hold for car", held(noon, noon + 60, 75), [], car=True, now=noon + 45)
        failed |= cycle("car_extend", 75, "Hold for car", held(noon, noon + 90, 75), [("window", (noon, noon + 90))], car=True, now=noon + 50)
        # The charge window about to start is not written over it, only once the hold is over
        soon = {"limit": soc_max, "planned": (noon + 80, noon + 140)}
        failed |= cycle("car_charge_soon", 75, "Hold for car", held(noon, noon + 90, 75), [], car=True, now=noon + 55, assert_immediate_charge_soc_target_array=[75], **soon)
        armed = {"window": (noon + 80, noon + 140), "charge_rate": 1000, "discharge_rate": 1000, "target": 100, "active": False, "mode": "Demand"}
        failed |= cycle("car_stops_charge_soon", 75, "Demand", armed, now=noon + 60, assert_immediate_charge_soc_target_array=[0], **soon)
        # A hold outlasting the charge window it began in carries on in the same window, extended
        failed |= cycle("outlasts_window", 75, "Freeze charging, Hold for car", held(noon, noon + 90, 75), limit=freeze, car=True, now=noon + 50, state=held(*hour, 75))
        failed |= cycle("outlasted_window", 75, "Hold for car", held(noon, noon + 90, 75), [], car=True, now=noon + 60)
        # ... but a freeze alone ends with its window
        failed |= cycle("freeze_near_end", 75, "Freeze charging", held(*hour, 75), [], limit=freeze, now=noon + 55, state=held(*hour, 75))
        # It stops at a planned export, which needs the same slot, and at midnight, which the inverter cannot span
        export = {"export_window_best": [{"start": noon + 25, "end": noon + 60, "average": 1}], "export_limits_best": [0]}
        failed |= cycle("before_export", 75, "Hold for car", held(noon, noon + 25, 75), car=True, state=demand_state, **export, assert_force_export=True, assert_discharge_start_time_minutes=noon + 25, assert_discharge_end_time_minutes=noon + 60)
        late = 23 * 60
        failed |= cycle("before_midnight", 75, "Hold for car", held(late + 30, late + 59, 75), car=True, now=late + 50, state=demand_state)
        failed |= cycle("after_midnight", 75, "Hold for car", held(0, 60, 75), car=True, now=0, state=held(late + 30, late + 59, 75))

        # A freeze export is told apart from a hold, though both have a charge rate of 0. It comes first when the car is charging
        # too: the solar still exports, and the hold's charge window keeps the battery out of the car
        exporting = {"export_window_best": [{"start": noon, "end": noon + 60, "average": 1}], "assert_immediate_charge_soc_target_array": [-1]}
        freezing = dict(exporting, export_limits_best=[99], assert_immediate_discharge_soc_target_array=[75])
        freeze_export = {"window": None, "charge_rate": 0, "discharge_rate": 1000, "target": 0, "active": False, "mode": "Freeze Export"}
        failed |= cycle("freeze_export", 75, "Freeze exporting", freeze_export, state=demand_state, **freezing)
        failed |= cycle("freeze_export_car", 75, "Freeze exporting, Hold for car", dict(held(*hour, 0), mode="Freeze Export"), [("discharge_rate", 0), ("window", hour)], car=True, now=noon + 5, **freezing)
        failed |= cycle("freeze_export_car_stops", 75, "Freeze exporting", freeze_export, [("window", None), ("discharge_rate", 1000)], now=noon + 10, **freezing)
        # The same goes for a freeze export in Demand
        my_predbat.set_freeze_export_during_demand = True
        failed |= cycle("freeze_demand", 75, "Demand [Freeze exporting]", dict(freeze_export, target=100), state=demand_state)
        failed |= cycle("freeze_demand_car", 75, "Hold for car [Freeze exporting]", dict(held(*hour, 75), mode="Freeze Export"), car=True, now=noon + 5)
        my_predbat.set_freeze_export_during_demand = False
        # A charge window left open when an export starts is closed, whether the export is planned to a target or a freeze
        failed |= cycle("freeze_export_after_hold", 75, "Freeze exporting", freeze_export, state=held(noon - 30, noon + 30, 75), **freezing)
        to_target = dict(exporting, export_limits_best=[0], assert_immediate_discharge_soc_target_array=[0], assert_force_export=True, assert_discharge_start_time_minutes=noon, assert_discharge_end_time_minutes=noon + 60)
        export_state = {"window": None, "charge_rate": 1000, "discharge_rate": 1000, "target": 0, "active": False, "mode": "Exporting"}
        failed |= cycle("export_after_hold", 75, "Exporting", export_state, state=held(noon - 30, noon + 30, 75), **to_target)
        # A forced export is not held for the car
        failed |= cycle("export_car", 75, "Exporting", export_state, car=True, now=noon + 5, **to_target)

        # A settings change during a hold resets the inverter first, which must not close the window or send the full rates
        my_predbat.inverter_needs_reset = True
        failed |= cycle("reset", 75, "Freeze charging, Hold for car", held(*hour, 75), [], limit=freeze, car=True, now=noon + 5, state=held(*hour, 75))
        # ... though one that ends the hold still ends in Demand
        my_predbat.inverter_needs_reset = True
        failed |= cycle("reset_ends_hold", 75, "Demand", demand_after, release, now=noon + 5)
        # A forced reset may be leaving control altogether, so it writes everything
        my_predbat.inverter_needs_reset = True
        my_predbat.inverter_needs_reset_force = "mode"
        failed |= cycle("reset_forced", 75, "Freeze charging", held(*hour, 75), limit=freeze, now=noon + 5, state=held(*hour, 75))
        if [write for write in inverter.writes if write[0] == "window"] != [("window", None), ("window", hour)]:
            print("ERROR: a forced reset should close the window before the hold opens it again, got {}".format(inverter.writes))
            failed = True

        # Any other type still clears the window and holds on the reserve
        off = dict(demand_state, discharge_rate=0)
        failed |= cycle("other_type", 75, "Freeze charging", off, limit=freeze, state=demand_state, flag=False, assert_reserve=76, assert_immediate_charge_soc_target_array=[75])
        failed |= cycle("other_type_car", 75, "Hold for car", off, car=True, state=demand_state, flag=False, assert_reserve=76)
    finally:
        my_predbat.inverter_needs_reset = False
        my_predbat.inverter_needs_reset_force = ""
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        if saved_num_inverters is None:
            my_predbat.args.pop("num_inverters", None)
        else:
            my_predbat.args["num_inverters"] = saved_num_inverters
    return failed


def test_discharge_to_target_inverter_types():
    """
    Pin the inverter types that can discharge to a Hold charging target in demand mode (#5937).

    The branch in execute_plan runs when no pause can hold (no timed pause) and the window cannot act as a floor
    (no target SoC). It is reached by more types than Sigenergy, the one in the issue: the service-driven ones
    (SE, SX4, SF, SFMB, HU, SIG) stop the charge as demand does, FoxESS only when its reserve cannot hold at the
    target (reserve_max below it, or set_reserve_enable off), and GS through mimic_target_soc (test_inverter
    solis_gs_discharge_to_target). HanchuCloud has a target SoC, so it is not here: its component leaves the
    charge slot out itself (#5955, #6127).
    This pins the static flags only; the reserve conditions are runtime.
    A type joining this set changes how its Hold charging behaves, so it has to be added here on purpose.
    """
    from config import INVERTER_DEF

    failed = False
    reached = sorted(name for name, idef in INVERTER_DEF.items() if not idef.get("has_timed_pause", False) and not idef.get("has_target_soc", False))
    expected = ["FoxESS", "GS", "HU", "SE", "SF", "SFMB", "SIG", "SX4"]
    if reached != expected:
        print("ERROR: inverter types that can discharge to a Hold charging target should be {}, got {}".format(expected, reached))
        failed = True
    return failed


def test_reserve_full_only_above_80_inverter_types():
    """Only the Powerwall, whose firmware honours no backup reserve between 80 and 100 (GH#6046), opts in."""
    from config import INVERTER_DEF

    failed = False
    opted_in = sorted(name for name, idef in INVERTER_DEF.items() if idef.get("reserve_full_only_above_80", False))
    if opted_in != ["TESLA"]:
        print("ERROR: reserve_full_only_above_80 should be set for TESLA only, got {}".format(opted_in))
        failed = True
    return failed


def test_reserve_full_only_above_80_reaches_the_inverter(my_predbat):
    """The flag reaches a real Inverter from INVERTER_DEF: execute reads it bare, so a broken refresh_config() wiring
    must fail here rather than silently let a Powerwall car hold feed the car."""
    from inverter import Inverter

    failed = False
    orig_inverter_type = my_predbat.args.get("inverter_type")
    orig_rest = my_predbat.args.get("givtcp_rest")
    my_predbat.args["givtcp_rest"] = None
    try:
        for inverter_type, expected in (("TESLA", True), ("GE", False)):
            my_predbat.args["inverter_type"] = [inverter_type]
            inverter = Inverter(my_predbat, 0, quiet=True)
            if inverter.inv_reserve_full_only_above_80 is not expected:
                print("ERROR: {} inverter has inv_reserve_full_only_above_80 {}, expected {}".format(inverter_type, inverter.inv_reserve_full_only_above_80, expected))
                failed = True
    finally:
        if orig_inverter_type is None:
            my_predbat.args.pop("inverter_type", None)
        else:
            my_predbat.args["inverter_type"] = orig_inverter_type
        my_predbat.args["givtcp_rest"] = orig_rest
    return failed


def test_reserve_via_discharge_rate_inverter_types(my_predbat):
    """Only Sigenergy (SIG) holds its reserve with a zero discharge rate, and the flag reaches a real Inverter from INVERTER_DEF (#5358)."""
    from config import INVERTER_DEF
    from inverter import Inverter

    failed = False
    opted_in = sorted(name for name, idef in INVERTER_DEF.items() if idef.get("reserve_via_discharge_rate", False))
    if opted_in != ["SIG"]:
        print("ERROR: reserve_via_discharge_rate should be set for SIG only, got {}".format(opted_in))
        failed = True

    orig_inverter_type = my_predbat.args.get("inverter_type")
    orig_rest = my_predbat.args.get("givtcp_rest")
    my_predbat.args["givtcp_rest"] = None
    try:
        for inverter_type, expected in (("SIG", True), ("GE", False)):
            my_predbat.args["inverter_type"] = [inverter_type]
            inverter = Inverter(my_predbat, 0, quiet=True)
            if inverter.inv_reserve_via_discharge_rate is not expected:
                print("ERROR: {} inverter has inv_reserve_via_discharge_rate {}, expected {}".format(inverter_type, inverter.inv_reserve_via_discharge_rate, expected))
                failed = True
    finally:
        if orig_inverter_type is None:
            my_predbat.args.pop("inverter_type", None)
        else:
            my_predbat.args["inverter_type"] = orig_inverter_type
        my_predbat.args["givtcp_rest"] = orig_rest
    return failed


def test_reserve_hold_via_discharge_rate(my_predbat):
    """
    An inverter with no reserve register holds the plan's reserve with a zero discharge rate in Demand (#5358).

    Sigenergy has no reserve Predbat can set, so after an export stops at its target the plant's
    self-consumption used to drain the battery from the plan's 4% floor to the device's 0% cut-off.
    The hold starts at the reserve plus RESERVE_HOLD_MARGIN_PERCENT, leaves the charge rate alone so PV
    still charges, and stays out of charging and force exporting.
    """
    failed = False
    saved_inverters = my_predbat.inverters
    saved_num_inverters = my_predbat.args.get("num_inverters")
    my_predbat.inverters = [ActiveTestInverter(0, 0, 10.0, my_predbat.now_utc)]
    my_predbat.args["num_inverters"] = 1
    # Sigenergy: no timed pause, and fetch_inverter_data() forces reserve control off for a type without a reserve
    sig = dict(set_charge_window=True, set_export_window=True, has_timed_pause=False, set_reserve_enable=False, reserve=0.4, assert_reserve=0, assert_immediate_soc_target=0)
    try:
        # In order: the hold carries state from one cycle to the next
        for name, soc_kw, flag, expect_rate in (
            ("reserve_hold_above_margin", 0.6, True, 1000),
            ("reserve_hold_margin", 0.5, True, 0),
            ("reserve_hold_at_reserve", 0.4, True, 0),
            ("reserve_hold_below_reserve", 0.2, True, 0),
            # Held, so it only lets go a further RESERVE_HOLD_HYSTERESIS_PERCENT up
            ("reserve_hold_hysteresis_keeps", 0.6, True, 0),
            ("reserve_hold_hysteresis_releases", 0.7, True, 1000),
            ("reserve_hold_released_above_margin", 0.6, True, 1000),
            ("reserve_hold_not_opted_in", 0.4, False, 1000),
        ):
            failed |= run_execute_test(my_predbat, name, soc_kw=soc_kw, reserve_via_discharge_rate=flag, assert_discharge_rate=expect_rate, **sig)
            if failed:
                return failed

        # A car hold taking the rate over while the reserve hold is on must not lose the hysteresis state
        failed |= run_execute_test(my_predbat, "reserve_hold_holds_again", soc_kw=0.5, reserve_via_discharge_rate=True, assert_discharge_rate=0, **sig)
        failed |= run_execute_test(my_predbat, "reserve_hold_under_car_hold", soc_kw=0.6, car_charging_now=True, reserve_via_discharge_rate=True, assert_status="Hold for car", assert_discharge_rate=0, **dict(sig, assert_immediate_soc_target=6))
        failed |= run_execute_test(my_predbat, "reserve_hold_after_car_hold", soc_kw=0.6, reserve_via_discharge_rate=True, assert_discharge_rate=0, **sig)
        if failed:
            return failed

        # Monitor mode: Predbat is watching, not controlling, so the rate is left as it was - neither held at 0 nor reset to max
        my_predbat.inverters[0].discharge_rate = 500
        failed |= run_execute_test(my_predbat, "reserve_hold_not_in_monitor", soc_kw=0.4, reserve_via_discharge_rate=True, **dict(sig, set_charge_window=False, set_export_window=False, assert_discharge_rate=500))
        if failed:
            return failed

        # Freeze export in Demand already stops charging, so the hold leaves the battery idle at the reserve
        my_predbat.set_freeze_export_during_demand = True
        try:
            failed |= run_execute_test(my_predbat, "reserve_hold_with_freeze_export", soc_kw=0.4, reserve_via_discharge_rate=True, assert_status="Demand [Freeze exporting]", assert_charge_rate=0, assert_discharge_rate=0, **sig)
        finally:
            my_predbat.set_freeze_export_during_demand = False
        if failed:
            return failed

        # Charging at the reserve: the battery is being filled from the grid, so the rate is the charge's to set
        charge_window = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}]
        failed |= run_execute_test(
            my_predbat,
            "reserve_hold_not_while_charging",
            charge_window_best=charge_window,
            charge_limit_best=[10],
            soc_kw=0.4,
            reserve_via_discharge_rate=True,
            assert_status="Charging",
            assert_charge_time_enable=True,
            assert_charge_start_time_minutes=-1,
            assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
            assert_discharge_rate=1000,
            **dict(sig, assert_immediate_soc_target=100),
        )
        if failed:
            return failed

        # The export has reached its target and stopped (Hold exporting is Demand on the inverter): exactly the
        # moment in #5358 where the battery went on from 4% to 0%
        export_window = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}]
        failed |= run_execute_test(
            my_predbat,
            "reserve_hold_after_export_target",
            export_window_best=export_window,
            export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 4)],
            soc_kw=0.4,
            reserve_via_discharge_rate=True,
            assert_status="Hold exporting",
            assert_discharge_rate=0,
            **sig,
        )
    finally:
        my_predbat.inverters = saved_inverters
        if saved_num_inverters is None:
            my_predbat.args.pop("num_inverters", None)
        else:
            my_predbat.args["num_inverters"] = saved_num_inverters
    return failed


def run_execute_tests(my_predbat):
    print("**** Running execute tests ****\n")

    failed = test_export_target_soc_percent(my_predbat)
    failed |= test_fetch_inverter_data_extra_pv_sensors(my_predbat)
    failed |= test_fetch_inverter_data_extra_pv_sensors_invalid_value(my_predbat)
    failed |= test_fetch_inverter_data_no_extra_pv_when_sensors_match_inverters(my_predbat)
    failed |= test_inverter_reads_battery_export_permitted(my_predbat)
    failed |= test_fetch_inverter_data_battery_export_not_permitted(my_predbat)
    failed |= test_reserve_above_soc_inverter_types()
    failed |= test_hold_in_charge_window_inverter_types(my_predbat)
    failed |= test_explicit_inverter_mode_types(my_predbat)
    failed |= test_explicit_mode_when_balancing(my_predbat)
    failed |= test_discharge_to_target_inverter_types()
    failed |= test_reserve_full_only_above_80_inverter_types()
    failed |= test_reserve_full_only_above_80_reaches_the_inverter(my_predbat)
    failed |= test_reserve_via_discharge_rate_inverter_types(my_predbat)
    if failed:
        return failed

    reset_inverter(my_predbat)
    failed |= test_reserve_hold_via_discharge_rate(my_predbat)
    if failed:
        return failed

    reset_inverter(my_predbat)
    failed |= test_soliscloud_hold_in_charge_window(my_predbat)
    if failed:
        return failed

    reset_inverter(my_predbat)
    # Service-driven inverters, so execute_plan() makes the immediate calls after the rates are set and
    # each scenario's {power} check applies (#5252). The test inverters stub the calls, so no service runs.
    my_predbat.args["charge_start_service"] = "charge_start"
    my_predbat.args["discharge_start_service"] = "discharge_start"

    charge_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}]
    charge_window_best_slot = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "kwh": 7.5}]
    charge_window_best_no_slot = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "kwh": 0}]
    charge_window_best_soon = [{"start": my_predbat.minutes_now + 5, "end": my_predbat.minutes_now + 60, "average": 1}]
    charge_window_best2 = [{"start": my_predbat.minutes_now + 30, "end": my_predbat.minutes_now + 60, "average": 1}]
    charge_window_best3 = [{"start": my_predbat.minutes_now - 30, "end": my_predbat.minutes_now, "average": 1}, {"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}]
    charge_window_best4 = [{"start": my_predbat.minutes_now + 24 * 60, "end": my_predbat.minutes_now + 60 + 24 * 60, "average": 1}]
    charge_window_best5 = [{"start": my_predbat.minutes_now - 24 * 60, "end": my_predbat.minutes_now + 60, "average": 1}]
    charge_window_best6 = [{"start": my_predbat.minutes_now + 8 * 60, "end": my_predbat.minutes_now + 60 + 8 * 60, "average": 1}]
    charge_window_best7 = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 23 * 60, "average": 1}]
    charge_window_best7b = [{"start": 24 * 60 - 5, "end": my_predbat.minutes_now + 23 * 60, "average": 1}]
    charge_window_best7c = [{"start": 0, "end": 11 * 60, "average": 1}]
    charge_window_best7d = [{"start": 22 * 60, "end": 23 * 60, "average": 1}]
    charge_window_best8 = [{"start": 0, "end": my_predbat.minutes_now + 12 * 60, "average": 1}]
    charge_window_best9 = [{"start": my_predbat.minutes_now + 60, "end": my_predbat.minutes_now + 90, "average": 1}]
    charge_window_best_short = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 15, "average": 1}]
    charge_limit_best0 = [10]
    charge_limit_best = [10, 10]
    charge_limit_best2 = [5]
    charge_limit_best3 = [8]
    charge_limit_best_frz = [1]
    export_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}]
    export_window_best2 = [{"start": my_predbat.minutes_now - 30, "end": my_predbat.minutes_now + 90, "average": 1}]
    export_window_best3 = [{"start": my_predbat.minutes_now + 30, "end": my_predbat.minutes_now + 90, "average": 1}]
    export_window_best4 = [{"start": my_predbat.minutes_now + 15, "end": my_predbat.minutes_now + 90, "average": 1}]
    export_window_best5 = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 23 * 60, "average": 1}]
    export_window_best6 = [{"start": my_predbat.minutes_now + 60, "end": my_predbat.minutes_now + 90, "average": 1}]
    export_window_best7 = [{"start": 0, "end": my_predbat.minutes_now + 12 * 60, "average": 1}]
    export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 0)]
    export_limits_best2 = [50]
    export_limits_best3 = [50.5]
    export_limits_best_frz = [99]

    inverters = [ActiveTestInverter(0, 0, 10.0, my_predbat.now_utc), ActiveTestInverter(1, 0, 10.0, my_predbat.now_utc)]
    my_predbat.inverters = inverters
    my_predbat.args["num_inverters"] = 2

    failed = False
    failed |= run_execute_test(my_predbat, "off", assert_reserve=-1)
    my_predbat.holiday_days_left = 2
    failed |= run_execute_test(my_predbat, "off_holiday", assert_status="Demand (Holiday)", assert_reserve=-1)
    my_predbat.holiday_days_left = 0

    failed |= run_execute_test(my_predbat, "no_charge", charge_window_best=charge_window_best, charge_limit_best=charge_limit_best, assert_reserve=-1)

    # Control SOC only: the inverter runs its own charge window and Predbat only sets the target. While that window is
    # running with a target above the reserve the battery is charging, and Predbat says so - but still programs nothing
    # beyond the target, so no immediate charge is sent (#5991)
    soc_only_window = {"inverter_charge_time_minutes_start": my_predbat.minutes_now - 30, "inverter_charge_time_minutes_end": my_predbat.minutes_now + 60}
    failed |= run_execute_test(my_predbat, "soc_only_charge_running", charge_window_best=charge_window_best, charge_limit_best=charge_limit_best, soc_kw=5, assert_reserve=-1, assert_status="Charging", **soc_only_window)
    failed |= run_execute_test(my_predbat, "soc_only_charge_held", charge_window_best=charge_window_best, charge_limit_best=charge_limit_best2, soc_kw=6, assert_reserve=-1, assert_soc_target=50, assert_status="Hold charging", **soc_only_window)
    # A target at the reserve charges nothing
    failed |= run_execute_test(my_predbat, "soc_only_target_at_reserve", charge_window_best=charge_window_best, charge_limit_best=charge_limit_best_frz, soc_kw=5, assert_reserve=-1, assert_status="Demand", **soc_only_window)
    # The inverter's window has finished, so nothing is charging even though the plan's window covers now
    failed |= run_execute_test(
        my_predbat,
        "soc_only_inverter_window_over",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        soc_kw=5,
        assert_reserve=-1,
        assert_status="Demand",
        inverter_charge_time_minutes_start=my_predbat.minutes_now - 60,
        inverter_charge_time_minutes_end=my_predbat.minutes_now,
    )
    # Freezing export in Demand mode pauses charging, so it must leave the inverter's own charge alone
    my_predbat.set_freeze_export_during_demand = True
    try:
        failed |= run_execute_test(
            my_predbat, "soc_only_charge_running_freeze_demand", charge_window_best=charge_window_best, charge_limit_best=charge_limit_best, soc_kw=5, assert_reserve=-1, assert_status="Charging", assert_pause_charge=False, **soc_only_window
        )
    finally:
        my_predbat.set_freeze_export_during_demand = False
    failed |= run_execute_test(my_predbat, "no_charge2", set_charge_window=True, set_export_window=True, set_discharge_during_charge=False)
    failed |= run_execute_test(my_predbat, "no_charge3", set_charge_window=True, set_export_window=True, set_discharge_during_charge=False, has_timed_pause=False)
    failed |= run_execute_test(my_predbat, "no_charge_future", set_charge_window=True, set_export_window=True, charge_window_best=charge_window_best4, charge_limit_best=charge_limit_best)
    failed |= run_execute_test(my_predbat, "no_charge_future_hybrid", set_charge_window=True, set_export_window=True, charge_window_best=charge_window_best4, charge_limit_best=charge_limit_best, inverter_hybrid=True)
    failed |= run_execute_test(
        my_predbat,
        "no_charge_future_no_soc",
        set_charge_window=True,
        set_export_window=True,
        charge_window_best=charge_window_best4,
        charge_limit_best=charge_limit_best,
        has_target_soc=False,
        assert_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_charge_future_no_enable_time",
        set_charge_window=True,
        set_export_window=True,
        charge_window_best=charge_window_best4,
        charge_limit_best=charge_limit_best,
        has_target_soc=True,
        has_charge_enable_time=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_charge_future_no_enable_time_hybrid",
        set_charge_window=True,
        set_export_window=True,
        charge_window_best=charge_window_best4,
        charge_limit_best=charge_limit_best,
        has_target_soc=True,
        has_charge_enable_time=False,
        inverter_hybrid=True,
        assert_soc_target=0,
    )
    if failed:
        return failed

    # Iboost hold tests
    my_predbat.iboost_enable = True
    my_predbat.iboost_prevent_discharge = True
    my_predbat.iboost_running_full = True
    failed |= run_execute_test(my_predbat, "no_charge_iboost", set_charge_window=True, set_export_window=True, assert_pause_discharge=True, assert_status="Hold for iBoost", soc_kw=1, assert_immediate_soc_target=10)

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_iboost",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_pause_discharge=True,
        assert_status="Freeze charging, Hold for iBoost",
        assert_discharge_rate=1000,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_iboost2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_pause_discharge=False,
        assert_status="Freeze charging, Hold for iBoost",
        assert_discharge_rate=0,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
        assert_reserve=100,
        has_timed_pause=False,
    )
    if failed:
        return failed

    # Inverter is actively Charging, not merely holding - the discharge-hold action is correctly
    # skipped (status is in ["Exporting", "Charging"]), so no pause/reserve change happens. The
    # "Hold for iBoost" annotation must not be appended either, since nothing was actually held for
    # iBoost this cycle - it should stay coupled to whether the hold action fired, not fire regardless.
    failed |= run_execute_test(
        my_predbat,
        "charge_iboost_no_hold_text",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_pause_discharge=False,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    if failed:
        return failed

    my_predbat.iboost_prevent_discharge = False
    failed |= run_execute_test(my_predbat, "no_charge_iboost2", set_charge_window=True, set_export_window=True)
    my_predbat.iboost_running_full = False
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        soc_kw=9.5,
        soc_kw_array=[5, 4.5],
    )
    if failed:
        return failed

    # Here inverter 0 is below target (still charging) and inverter 1 is already above target
    # (holding). The headline status shows "Charging" - the most active state present across the
    # fleet (#4446) - rather than whichever inverter happened to be processed last, since the fleet
    # overall genuinely is still charging until inverter 0 catches up.
    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_status_extra=" target Charging 90%-100.0% / Hold charging 100%-100.0%",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        soc_kw=9.5,
        soc_kw_array=[4.5, 5],
    )
    if failed:
        return failed

    # Here the target is 5 and we are at 5 so we will hold charge with a pause
    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance3",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        soc_kw=5,
        soc_kw_array=[2.0, 3.0],
        assert_soc_target_array=[100, 100],
        assert_immediate_soc_target_array=[40, 60],
        assert_pause_discharge=True,
    )
    if failed:
        return failed

    # We the battery level is 6kWh and the target is 5kWh, we will hold charge and let it discharge.
    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance4",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        soc_kw=6,
        soc_kw_array=[3.0, 3.0],
        assert_soc_target_array=[100, 100],
        assert_immediate_soc_target=50,
        assert_pause_discharge=False,
        assert_reserve=51,
    )
    if failed:
        return failed

    # Here the battery level is 7kWh and we target 5kWh, we will hold charge and let it discharge.
    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance5",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        soc_kw=7,
        soc_kw_array=[3.0, 4.0],
        assert_soc_target_array=[100, 100],
        assert_immediate_soc_target_array=[40, 60],
        assert_pause_discharge=False,
        assert_reserve_array=[41, 61],
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance6",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_soc_target_array=[80, 20],
        assert_immediate_soc_target_array=[80, 20],
        soc_kw=4,
        soc_kw_array=[3.5, 0.5],
    )
    if failed:
        return failed
    # Changed for #4856 F2: the fleet target is 8 kWh, and the fleet is at 5.5 kWh now, so 2.5 kWh must be added.
    # Inverter 0 is already full (5.0 of 5.0 kWh), so inverter 1 takes all of it: 0.5 + 2.5 = 3.0 kWh = 60%, and the fleet reaches 8 kWh.
    # This used to give inverter 1 only its rate share (1.25 kWh, 35%) and lose inverter 0's share, leaving the fleet short of the target at 6.75 kWh.
    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance7",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best3,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_soc_target_array=[100, 60],
        assert_immediate_soc_target_array=[100, 60],
        soc_kw=5.5,
        soc_kw_array=[5, 0.5],
        # A normal charge, including the inverter whose share is 100%, is not flagged as a freeze
        assert_battery_target_freeze=False,
    )
    if failed:
        return failed

    # Here the battery level is 4kWh and we target 5kWh, we will charge.
    # We add 1 kWh which is 0.5kWh per inverter, hence going from 20%->30% and 60%->70% SOC, which is the target.
    failed |= run_execute_test(
        my_predbat,
        "charge_imbalance8",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=780,
        soc_kw=4,
        soc_kw_array=[1.0, 3.0],
        assert_soc_target_array=[30, 70],
        assert_immediate_soc_target_array=[30, 70],
        assert_pause_discharge=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_low_power1",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        battery_max_rate=2000,
    )
    if failed:
        return failed

    # 60 minutes - 10 minute margin = 50 minutes to add 0.5kWh to each battery (x2 inverters)
    # (60 / 50) * 500 = 600
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power2a",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=600,
        battery_max_rate=2000,
    )
    if failed:
        return failed

    # Same window, but 1kW of PV forecast across the 60 minutes (1kWh, over the 0.1kWh threshold).
    # Throttling would cap how much of that PV reaches the battery, so charge at the max rate instead
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power_pv",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=2000,
        battery_max_rate=2000,
        pv_forecast=1.0,
    )
    if failed:
        return failed

    # A trace of PV (0.05kWh over the window) is under the threshold, low power charging still applies
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power_pv_trace",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=600,
        battery_max_rate=2000,
        pv_forecast=0.05,
    )
    if failed:
        return failed

    # 60 minutes - 10 minute margin = 50 minutes to add 0.4kWh to each battery (x2 inverters)
    # (60 / 50) * 400 = 480
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power2b",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9.2,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=500,  # Low power picks 500W; the old execute-side 10% (200W) check suppressed the change and left 600, the single 5% (100W) deadband does not
        battery_max_rate=2000,
    )
    if failed:
        return failed

    # 60 minutes - 30 minute margin = 30 minutes to add 0.4kWh to each battery (x2 inverters)
    # (60 / 20) * 400 = 1200
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power2c",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9.2,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        charge_low_power_margin=40,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=1200,
        battery_max_rate=2000,
    )
    if failed:
        return failed

    # 60 minutes - 10 minute margin = 50 minutes to add 0.45kWh to each battery (x2 inverters)
    # (60 / 50) * 450 = 540
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power2d",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9.1,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=600,
        battery_max_rate=2000,
    )
    if failed:
        return failed

    my_predbat.battery_charge_power_curve = {
        100: 0.50,
        99: 0.50,
        98: 0.50,
        97: 0.50,
        96: 0.50,
        95: 0.50,
        94: 1.00,
        93: 1.00,
        92: 1.00,
        91: 1.00,
        90: 1.00,
        89: 1.00,
        88: 1.00,
        87: 1.00,
        86: 1.00,
        85: 1.00,
    }

    # 60 minutes - 10 minute margin = 50 minutes to add 0.75kWh to each battery (x2 inverters)
    # (60 / 50) * 750 = 900
    # But with the low power curve it will go at half rate from 95%

    failed |= run_execute_test(
        my_predbat,
        "charge_low_power3a",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=8.0,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=1300,
        battery_max_rate=2000,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_low_power_short",
        charge_window_best=charge_window_best_short,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=9.835,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 15,
        assert_charge_rate=1300,  # Keep current rate as it is over the max rate we will achieve anyhow
        battery_max_rate=2000,
    )
    if failed:
        return failed

    # No impact at 10 degrees
    failed |= run_execute_test(
        my_predbat,
        "charge_low_power_temp1",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=8.0,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=1300,
        battery_max_rate=2000,
        battery_temperature=10,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_low_power_temp2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=8.0,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=1300,
        battery_max_rate=2000,
        battery_temperature=3,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_low_power_temp3",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        soc_kw=8.0,
        set_charge_window=True,
        set_export_window=True,
        set_charge_low_power=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_rate=2000,
        battery_max_rate=2000,
        battery_temperature=1,
    )
    if failed:
        return failed

    # Reset curve
    my_predbat.battery_charge_power_curve = {}

    failed |= run_execute_test(
        my_predbat,
        "charge_long",
        charge_window_best=charge_window_best8,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=my_predbat.minutes_now,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 12 * 60,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_no_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_target_soc=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_no_enable_time",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_charge_enable_time=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_no_enable_time_no_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_target_soc=False,
        has_charge_enable_time=False,
    )
    if failed:
        return failed

    # Here the current SOC is 9kWh and the target is 5kWh
    # but set_charge_during_charge is false so we should pause the discharge.
    failed |= run_execute_test(
        my_predbat,
        "charge2a",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        set_discharge_during_charge=False,
        assert_discharge_rate=1000,
        assert_pause_discharge=True,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
        assert_reserve=51,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge2b",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=5,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_discharge_rate=1000,
        assert_pause_discharge=True,
        assert_reserve=0,
        assert_immediate_soc_target=50,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge2c",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=5,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_discharge_rate=0,
        assert_pause_discharge=False,
        assert_reserve=51,
        assert_immediate_soc_target=50,
        has_timed_pause=False,
    )
    # Here the target is 5kWh and we are at 9kWh, so we will hold charge and let it discharge.
    failed |= run_execute_test(
        my_predbat,
        "charge2d",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
        assert_reserve=51,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge2e",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        soc_kw=0,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_discharge_rate=0,
        assert_pause_discharge=False,
        assert_reserve=0,
        assert_immediate_soc_target=50,
        assert_charge_time_enable=True,
        assert_soc_target=50,
        has_timed_pause=False,
        set_discharge_during_charge=False,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge3",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        soc_kw=4,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        set_discharge_during_charge=False,
        assert_discharge_rate=1000,
        assert_pause_discharge=True,
        assert_soc_target=50,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge4_no_reserve",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=5,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_discharge_rate=1000,
        assert_pause_discharge=True,
        assert_immediate_soc_target=50,
        set_reserve_enable=False,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge4_no_reserve_no_pause",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=5,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_discharge_rate=0,
        assert_pause_discharge=False,
        assert_immediate_soc_target=50,
        assert_soc_target=50,
        set_reserve_enable=False,
        has_timed_pause=False,
        assert_charge_time_enable=True,
    )
    if failed:
        return failed

    # Here the target is 5kWh and we are at 9kWh so we will let it discharge.
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_reserve_max1",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
        reserve_max=50,
        has_timed_pause=False,
        assert_reserve_array=[50, 50],
    )
    if failed:
        return failed

    # Here the reserve can't hold so we keep charging on with target 50%
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_reserve_max1b",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=780,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=50,
        reserve_max=10,
        has_timed_pause=False,
        assert_reserve_array=[0, 0],
    )
    if failed:
        return failed

    # No target SoC, reserve or pause (Sigenergy): stop rather than freeze, so the battery covers the house down to the target (#5937)
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_no_target_soc_no_reserve",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=0,
        assert_immediate_soc_target=0,
        assert_immediate_charge_soc_freeze_array=[False, False],
        set_reserve_enable=False,
        has_timed_pause=False,
        has_target_soc=False,
        has_charge_enable_time=False,
    )
    # Its rates are claimed as demand, so the crosscharge balancer does not hold the discharge against a charging fleet
    for inverter in my_predbat.inverters:
        owner = my_predbat.inverter_rate_intent[inverter.id].get("owner")
        if owner != "demand":
            print("ERROR: Inverter {} discharging to target should claim its rates as demand, got {}".format(inverter.id, owner))
            failed = True
    if failed:
        return failed

    # The same inverter at the target holds with a freeze, as #5541 intended
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_no_target_soc_no_reserve_at_target",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=5.1,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=780,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=50,
        assert_immediate_soc_target=50,
        set_reserve_enable=False,
        has_timed_pause=False,
        has_target_soc=False,
        has_charge_enable_time=False,
    )
    if failed:
        return failed

    # With set_discharge_during_charge off the plan never discharges in the window, so keep holding
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_no_target_soc_no_reserve_no_discharge",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=780,
        assert_discharge_rate=0,
        assert_pause_discharge=False,
        assert_soc_target=50,
        assert_immediate_soc_target=50,
        set_reserve_enable=False,
        has_timed_pause=False,
        has_target_soc=False,
        has_charge_enable_time=False,
        set_discharge_during_charge=False,
    )
    if failed:
        return failed

    # A rate-controlled inverter (Huawei) also needs its discharge rate back, or a zero rate still holds the battery
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = True
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_no_target_soc_no_reserve_with_rate",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=0,
        assert_immediate_soc_target=0,
        assert_immediate_charge_soc_freeze_array=[False, False],
        set_reserve_enable=False,
        has_timed_pause=False,
        has_target_soc=False,
        has_charge_enable_time=False,
    )
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = False
    if failed:
        return failed

    # A car hold still holds the battery at its current SoC while discharging to the target
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_no_target_soc_no_reserve_car",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging, Hold for car",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=0,
        assert_pause_discharge=False,
        assert_soc_target=0,
        assert_immediate_soc_target=90,
        assert_immediate_charge_soc_freeze_array=[True, True],
        car_slot=charge_window_best_slot,
        car_charging_from_battery=False,
        set_reserve_enable=False,
        has_timed_pause=False,
        has_target_soc=False,
        has_charge_enable_time=False,
    )
    if failed:
        return failed

    # Here the target is 5kWh and we are at 9kWh so we will let it discharge.
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_reserve_max2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target_array=[100, 100],
        assert_immediate_soc_target_array=[60, 40],
        assert_reserve_array=[61, 41],
        reserve_max=90,
        has_timed_pause=False,
        soc_kw_array=[5, 4],
    )
    if failed:
        return failed

    # Inverters with their own reserve limits (98% and 45%): the targets are the same, only the way of holding differs
    mixed = dict(set_charge_window=True, set_export_window=True, soc_max=20, reserve_max_array=[98, 45], has_timed_pause_array=[False, False])
    failed |= run_execute_test(
        my_predbat,
        "reserve_max_mixed_freeze",
        charge_window_best=charge_window_best,
        charge_limit_best=[1],
        soc_kw=16,
        assert_reserve_array=[81, 0],
        assert_soc_target_array=[100, 80],
        assert_discharge_rate=0,
        assert_charge_time_enable_array=[False, True],
        assert_charge_end_time_minutes_array=[-1, my_predbat.minutes_now + 60],
        assert_status="Freeze charging",
        assert_immediate_soc_target=80,
        **mixed,
    )
    failed |= run_execute_test(
        my_predbat,
        "reserve_max_mixed_hold",
        charge_window_best=charge_window_best,
        charge_limit_best=[12],
        soc_kw=12,
        assert_reserve_array=[61, 0],
        assert_soc_target_array=[100, 60],
        assert_discharge_rate=0,
        assert_charge_time_enable_array=[False, True],
        assert_charge_end_time_minutes_array=[-1, my_predbat.minutes_now + 60],
        assert_status="Hold charging",
        assert_immediate_soc_target=60,
        **mixed,
    )
    failed |= run_execute_test(
        my_predbat,
        "reserve_max_mixed_hold_above",
        charge_window_best=charge_window_best,
        charge_limit_best=[12],
        soc_kw=16,
        assert_reserve_array=[61, 0],
        assert_soc_target_array=[100, 60],
        assert_discharge_rate=1000,
        assert_charge_time_enable_array=[False, True],
        assert_charge_end_time_minutes_array=[-1, my_predbat.minutes_now + 60],
        assert_status="Hold charging",
        assert_immediate_soc_target=60,
        **mixed,
    )
    failed |= run_execute_test(
        my_predbat,
        "reserve_max_mixed_hold_low",
        charge_window_best=charge_window_best,
        charge_limit_best=[8],
        soc_kw=8,
        assert_reserve_array=[41, 41],
        assert_soc_target_array=[100, 100],
        assert_discharge_rate=0,
        assert_status="Hold charging",
        assert_immediate_soc_target=40,
        **mixed,
    )
    failed |= run_execute_test(
        my_predbat,
        "reserve_max_mixed_car",
        car_slot=charge_window_best_slot,
        soc_kw=16,
        assert_reserve_array=[81, 81],
        assert_soc_target_array=[100, 100],
        assert_discharge_rate=0,
        assert_status="Hold for car",
        assert_immediate_soc_target=80,
        **mixed,
    )
    if failed:
        return failed

    # Hold charging above the reserve with no target SoC stops the charge, as the freeze service ignores the reserve
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_above_target_no_target_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        has_target_soc=False,
        has_timed_pause=False,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=0,
        assert_reserve_array=[51, 51],
        assert_immediate_charge_soc_target_array=[0, 0],
        assert_immediate_charge_soc_freeze_array=[False, False],
    )
    if failed:
        return failed

    # At the reserve with no target SoC there is nothing above it to hand to the house, so it still freezes
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_at_reserve_no_target_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=5.1,
        has_target_soc=False,
        has_timed_pause=False,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=0,
        assert_reserve_array=[51, 51],
        assert_immediate_charge_soc_target_array=[50, 50],
        assert_immediate_charge_soc_freeze_array=[True, True],
    )
    if failed:
        return failed

    # With a target SoC the freeze at the target is unchanged
    failed |= run_execute_test(
        my_predbat,
        "charge_hold_above_target_with_target_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging",
        soc_kw=9,
        has_target_soc=True,
        has_timed_pause=False,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_discharge_rate=1000,
        assert_pause_discharge=False,
        assert_soc_target=100,
        assert_reserve_array=[51, 51],
        assert_immediate_charge_soc_target_array=[50, 50],
        assert_immediate_charge_soc_freeze_array=[True, True],
    )
    if failed:
        return failed

    # Charge/discharge with rate
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = True
    failed |= run_execute_test(
        my_predbat,
        "charge_with_rate",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_discharge_rate=0,
    )
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = False
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_midnight1",
        charge_window_best=charge_window_best7,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=my_predbat.minutes_now,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 23 * 60,
    )
    if failed:
        return failed

    # Merged charge/freeze slots running exactly a day past the slot start: moving the start on to the current slot
    # leaves start and end on the same clock time (read back as no window, so the charge fell through to a freeze),
    # so the end must be cut to a minute short of a day
    failed |= run_execute_test(
        my_predbat,
        "charge_window_exactly_one_day",
        charge_window_best=[{"start": 12 * 60, "end": 12 * 60 + 24 * 60, "average": 1}],
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        minutes_now=12 * 60 + 15,
        assert_charge_time_enable=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=12 * 60,
        assert_charge_end_time_minutes=12 * 60 + 24 * 60 - 1,
    )
    if failed:
        return failed

    # The clock skew is added to the written times after the cap: an end skew a minute past the start skew would make
    # the day-long window equal again, so the cap leaves room for it
    my_predbat.inverter_clock_skew_end = 1
    failed |= run_execute_test(
        my_predbat,
        "charge_window_exactly_one_day_skew",
        charge_window_best=[{"start": 12 * 60, "end": 12 * 60 + 24 * 60, "average": 1}],
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        minutes_now=12 * 60 + 15,
        assert_charge_time_enable=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=12 * 60,
        assert_charge_end_time_minutes=12 * 60 + 24 * 60 - 2,
    )
    my_predbat.inverter_clock_skew_end = 0
    if failed:
        return failed

    # A day-long window that has not started yet: the "avoid wrap" guard only moves a start already in the past, so
    # here the cap alone keeps the written start and end clock times apart
    failed |= run_execute_test(
        my_predbat,
        "charge_window_exactly_one_day_future",
        charge_window_best=[{"start": 12 * 60 + 30, "end": 12 * 60 + 30 + 24 * 60, "average": 1}],
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        minutes_now=12 * 60,
        assert_charge_time_enable=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=12 * 60 + 30,
        assert_charge_end_time_minutes=12 * 60 + 30 + 24 * 60 - 1,
    )
    if failed:
        return failed

    # Reproduce an EMS which still holds yesterday's 23:30 start after midnight.
    # A capable inverter keeps the overnight window; a same-day device starts at 00:00.
    for can_span_midnight in [False, True]:
        for inverter in my_predbat.inverters:
            inverter.inv_can_span_midnight = can_span_midnight
        failed |= run_execute_test(
            my_predbat,
            "charge_retained_yesterday_start_{}".format(can_span_midnight),
            charge_window_best=[{"start": 0, "end": 330, "average": 1}],
            charge_limit_best=charge_limit_best,
            set_charge_window=True,
            set_export_window=True,
            minutes_now=45,
            inverter_charge_time_minutes_start=-30,
            inverter_charge_time_minutes_end=330,
            assert_charge_time_enable=True,
            assert_status="Charging",
            assert_charge_start_time_minutes=-30 if can_span_midnight else 0,
            assert_charge_end_time_minutes=330,
        )
        if failed:
            return failed

    # Can span midnight false test
    for inverter in my_predbat.inverters:
        inverter.inv_can_span_midnight = False
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_tomorrow_crosses_its_midnight",
        charge_window_best=[{"start": 1450, "end": 3210, "average": 1}],
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        minutes_now=1430,
        inverter_charge_time_minutes_start=1450,
        assert_charge_time_enable=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=1450,
        assert_charge_end_time_minutes=2879,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_midnight2a",
        charge_window_best=charge_window_best7,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=my_predbat.minutes_now,
        assert_charge_end_time_minutes=24 * 60 - 1,
        inverter_charge_time_minutes_start=30,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge_midnight2b",
        charge_window_best=charge_window_best7b,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=24 * 60 - 30,
        assert_charge_end_time_minutes=24 * 60 - 1,
        inverter_charge_time_minutes_start=30,
        minutes_now=24 * 60 - 5,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge_midnight2c",
        charge_window_best=charge_window_best7c,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=0,
        assert_charge_end_time_minutes=11 * 60,
        inverter_charge_time_minutes_start=12 * 60,
        minutes_now=0,
    )
    # The inverter still holds a window that finished, which now reads as tomorrow's, and the next planned
    # charge is hours away. With a charge enable switch the switch goes off between windows: left on it arms
    # every other slot the inverter has, and a GivEnergy 3-phase unit's unused 00:00-00:00 slots are live for
    # the first minute of the day (#5371)
    failed |= run_execute_test(
        my_predbat,
        "charge_midnight2d",
        charge_window_best=charge_window_best7d,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        inverter_charge_time_minutes_start=30 + 24 * 60,
    )
    # With no switch, turning the charge off means rewriting the window, so it is left alone as before (#2993)
    for inverter in my_predbat.inverters:
        inverter.charge_time_enable = True
    failed |= run_execute_test(
        my_predbat,
        "charge_midnight2d_no_enable_switch",
        charge_window_best=charge_window_best7d,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=30 + 24 * 60,
        assert_charge_end_time_minutes=-1,
        inverter_charge_time_minutes_start=30 + 24 * 60,
        has_charge_enable_time=False,
    )
    # And the switch comes back on once the next window is close enough to program
    failed |= run_execute_test(
        my_predbat,
        "charge_midnight2d_window_close",
        charge_window_best=charge_window_best7d,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=22 * 60,
        assert_charge_end_time_minutes=23 * 60,
        inverter_charge_time_minutes_start=30 + 24 * 60,
        minutes_now=22 * 60 - 10,
    )

    for inverter in my_predbat.inverters:
        inverter.inv_can_span_midnight = True
    if failed:
        return failed

    my_predbat.debug_enable = True
    failed |= run_execute_test(
        my_predbat,
        "charge_shift",
        charge_window_best=charge_window_best3,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge_shift2",
        charge_window_best=charge_window_best5,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge_shift3",
        charge_window_best=charge_window_best5,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        inverter_charge_time_minutes_start=-24 * 60,
        assert_charge_start_time_minutes=my_predbat.minutes_now,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    my_predbat.debug_enable = False

    # Reset inverters
    inverters = [ActiveTestInverter(0, 0, 10.0, my_predbat.now_utc), ActiveTestInverter(1, 0, 10.0, my_predbat.now_utc)]
    my_predbat.inverters = inverters

    failed |= run_execute_test(my_predbat, "calibration", in_calibration=True, assert_status="Calibration", assert_charge_time_enable=False, assert_reserve=0, assert_soc_target=100)

    # Regression for PR #4466: inverter 0 has a charge window and inverter 1 - processed second - is
    # in calibration mode. The headline status must be "Calibration", not "Charging" from inverter 0.
    # While inverter 1 calibrates, inverter 0 is not given this cycle's charge and the charge it was left
    # with is cancelled, so it does not grid charge at the full calibration rate, and with nothing
    # charging the charging sensor is off. Inverter 1's own modes are its firmware's and are not written.
    failed |= run_execute_test(
        my_predbat,
        "calibration_after_charging_inverter",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        in_calibration_array=[False, True],
        assert_charge_time_enable=False,
        assert_status="Calibration",
        assert_reserve=0,
        assert_soc_target=100,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_immediate_charge_soc_target_array=[0, -1],
        assert_immediate_discharge_soc_target_array=[100, -1],
        assert_is_charging=False,
    )
    # The same with inverter 0 exporting: its force export is cancelled, so it does not go on
    # exporting at the full calibration discharge rate, and the exporting sensor is off
    failed |= run_execute_test(
        my_predbat,
        "calibration_after_exporting_inverter",
        export_window_best=[{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}],
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 0)],
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        in_calibration_array=[False, True],
        assert_force_export=False,
        assert_status="Calibration",
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_charge_soc_target_array=[0, -1],
        assert_immediate_discharge_soc_target_array=[100, -1],
    )
    # The calibrating inverter first: the inverter after it has its charge cancelled all the same,
    # and the calibrating inverter's own charge and export modes are left to its firmware
    failed |= run_execute_test(
        my_predbat,
        "calibration_first_inverter",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        in_calibration_array=[True, False],
        assert_charge_time_enable=False,
        assert_status="Calibration",
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_charge_soc_target_array=[-1, 0],
        assert_immediate_discharge_soc_target_array=[-1, 100],
        assert_is_charging=False,
    )
    # Read-only still wins over calibration: nothing is written
    failed |= run_execute_test(
        my_predbat,
        "calibration_read_only",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        in_calibration_array=[False, True],
        read_only=True,
        assert_status="Read-Only",
        reserve=0,
        assert_immediate_charge_soc_target_array=[-1, -1],
        assert_immediate_discharge_soc_target_array=[-1, -1],
    )
    if failed:
        return failed

    # Calibration drops control ownership after its own writes. The immediate call cancelling inverter 0's
    # charge must land before that drop: a write it makes (the Solis FB00 energy control switch) would
    # otherwise be owned while the firmware drives the settings.
    def owning_immediate(inverter, call):
        """Wrap an immediate call so that, like write_solis_energy_control(), it confers ownership of a control."""

        def wrapped(target_soc, freeze=False):
            """Record ownership of the control, then make the call."""
            my_predbat.control_ledger.record_write("select.energy_control_{}".format(inverter.id), "energy_control", target_soc, now=1.0)
            call(target_soc, freeze=freeze)

        return wrapped

    for inverter in inverters:
        inverter.adjust_charge_immediate = owning_immediate(inverter, inverter.adjust_charge_immediate)
        inverter.adjust_export_immediate = owning_immediate(inverter, inverter.adjust_export_immediate)
    my_predbat.control_ledger.clear()
    try:
        failed |= run_execute_test(
            my_predbat,
            "calibration_after_charging_inverter_drops_ownership",
            charge_window_best=charge_window_best,
            charge_limit_best=charge_limit_best,
            set_charge_window=True,
            set_export_window=True,
            in_calibration_array=[False, True],
            assert_charge_time_enable=False,
            assert_status="Calibration",
            assert_reserve=0,
            assert_soc_target=100,
            assert_charge_start_time_minutes=-1,
            assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
            assert_immediate_charge_soc_target_array=[0, -1],
            assert_immediate_discharge_soc_target_array=[100, -1],
            assert_is_charging=False,
        )
        if my_predbat.control_ledger.records:
            print("ERROR: calibration should leave no control owned, got {}".format(sorted(my_predbat.control_ledger.records)))
            failed = True
    finally:
        for inverter in inverters:
            del inverter.adjust_charge_immediate
            del inverter.adjust_export_immediate
        my_predbat.control_ledger.clear()
    if failed:
        return failed
    failed |= run_execute_test(my_predbat, "no_charge3", set_charge_window=True, set_export_window=True)
    failed |= run_execute_test(
        my_predbat,
        "charge_read_only",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        read_only=True,
        assert_status="Read-Only",
        reserve=0,
        assert_immediate_charge_soc_target_array=[-1, -1],
        assert_immediate_discharge_soc_target_array=[-1, -1],
    )
    failed |= run_execute_test(
        my_predbat,
        "charge_axle_read_only",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        set_charge_window=True,
        set_export_window=True,
        read_only=True,
        set_read_only_axle=True,
        assert_status="Read-Only (Axle)",
        reserve=0,
        assert_immediate_charge_soc_target_array=[-1, -1],
        assert_immediate_discharge_soc_target_array=[-1, -1],
    )

    failed |= run_execute_test(
        my_predbat,
        "charge3",
        inverter_charge_time_minutes_start=1,
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge4",
        inverter_charge_time_minutes_start=24 * 60 - 1,
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=my_predbat.minutes_now,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge5",
        inverter_charge_time_minutes_start=24 * 60 - 1,
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging",
        assert_charge_start_time_minutes=my_predbat.minutes_now,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        set_reserve_enable=False,
        has_timed_pause=False,
        reserve=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_hold",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Hold charging",
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge_hold2a",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        assert_pause_discharge=True,
        assert_status="Hold charging",
        assert_discharge_rate=1000,
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge_hold2b",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        assert_pause_discharge=False,
        assert_status="Hold charging",
        assert_discharge_rate=0,
        assert_reserve=51,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
        has_timed_pause=False,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze1a",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_pause_discharge=True,
        assert_status="Freeze charging",
        assert_discharge_rate=1000,
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
    )
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze1b",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_pause_discharge=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=100,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
        has_timed_pause=False,
    )
    if failed:
        return failed

    # Freeze on reserve at a fractional SoC (60.8%): most inverters get the rounded SoC + 1 ...
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze1b_reserve_leads_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=6.08,
        assert_pause_discharge=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=62,
        assert_soc_target=100,
        assert_immediate_soc_target=61,
        has_timed_pause=False,
    )
    if failed:
        return failed

    # ... but a Powerwall charges from the grid to reach a reserve above its SoC, so it gets the SoC rounded down
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze1b_tesla_reserve_not_above_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=6.08,
        assert_pause_discharge=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=60,
        assert_soc_target=100,
        assert_immediate_soc_target=61,
        has_timed_pause=False,
        reserve_above_soc_charges_from_grid=True,
    )
    if failed:
        return failed

    # Hold charging at 49.6% against a 50% target: target + 1 normally, never above the SoC on a Powerwall
    failed |= run_execute_test(
        my_predbat,
        "charge_hold2b_tesla_reserve_not_above_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=4.96,
        assert_pause_discharge=False,
        assert_status="Hold charging",
        assert_discharge_rate=0,
        assert_reserve=49,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
        has_timed_pause=False,
        reserve_above_soc_charges_from_grid=True,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze1c",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=1,
        assert_pause_discharge=True,
        assert_status="Freeze charging",
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=10,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze1d_too_low",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        assert_charge_time_enable=True,
        soc_kw=0,
        assert_pause_discharge=False,
        assert_status="Charging",
        assert_reserve=0,
        assert_soc_target=10,
        assert_immediate_soc_target=10,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    if failed:
        return failed

    # Charge freeze, one inverter is empty and the other at 40%
    # Inverter 0 will charge to 10% while inverter 1 will freeze at current level of 40% (as it is above the reserve of 1kWh)
    # Headline status shows "Charging" - the most active state present (#4446) - since inverter 0
    # genuinely is still charging, not just whichever inverter happened to be processed last.
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_imb1",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        assert_charge_time_enable_array=[True, False],
        soc_kw=2,
        assert_pause_discharge_array=[False, True],
        assert_status="Charging",
        assert_status_extra=" target Charging 0%-10% / Freeze charging 40%",
        assert_reserve=0,
        assert_soc_target_array=[10, 100],
        assert_immediate_soc_target_array=[10, 40],
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes_array=[my_predbat.minutes_now + 60, -1],
        soc_kw_array=[0, 2],
        assert_reserve_array=[0, 0],
        assert_immediate_charge_soc_freeze_array=[False, True],
    )
    if failed:
        return failed

    # Charge freeze, one inverter is empty and the other at 40%
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_imb2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        assert_charge_time_enable_array=[False, True],
        soc_kw=2,
        assert_pause_discharge_array=[True, False],
        assert_status="Charging",
        assert_soc_target_array=[100, 10],
        assert_immediate_soc_target_array=[40, 10],
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_reserve_array=[0, 0],
        soc_kw_array=[2, 0],
    )
    if failed:
        return failed

    # Target SOC can not be lower than reserve (which is 1) so it will charge to 1 not freeze
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_imb3",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        assert_charge_time_enable_array=[False, True],
        soc_kw=0.75,
        assert_pause_discharge_array=[True, False],
        assert_status="Charging",
        assert_reserve=0,
        assert_soc_target_array=[100, 10],
        assert_immediate_soc_target_array=[10, 10],
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes_array=[-1, my_predbat.minutes_now + 60],
        soc_kw_array=[0.5, 0.25],
    )
    if failed:
        return failed

    # One inverter below the reserve, the other above it, re-balance at 10%
    # Headline status shows "Charging" - the most active state present (#4446) - since inverter 0
    # genuinely is still charging toward the target, not just whichever inverter was processed last.
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_imb4",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        assert_charge_time_enable_array=[True, False],
        soc_kw=1,
        assert_pause_discharge_array=[False, True],
        assert_status="Charging",
        assert_status_extra=" target Charging 5%-10% / Freeze charging 15%",
        assert_reserve_array=[0, 0],
        assert_soc_target_array=[10, 100],
        assert_immediate_soc_target_array=[10, 15],
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes_array=[my_predbat.minutes_now + 60, -1],
        soc_kw_array=[0.25, 0.75],
        assert_immediate_charge_soc_freeze_array=[False, True],
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_imb5",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        assert_charge_time_enable=False,
        soc_kw=1,
        assert_pause_discharge=True,
        assert_status="Freeze charging",
        assert_reserve=0,
        assert_soc_target_array=[100, 100],
        assert_immediate_soc_target=10,
        soc_kw_array=[0.5, 0.5],
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_soon",
        charge_window_best=charge_window_best_soon,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_pause_discharge=False,
        assert_status="Demand",
        assert_discharge_rate=1000,
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
    )
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_soon2",
        charge_window_best=charge_window_best_soon,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        has_target_soc=False,
        assert_pause_discharge=False,
        assert_status="Demand",
        assert_discharge_rate=1000,
        assert_reserve=0,
        assert_soc_target=0,
        assert_immediate_soc_target=100,
    )

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_no_pause",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_pause_discharge=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
        set_reserve_enable=False,
        has_timed_pause=False,
        assert_charge_time_enable=True,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_battery_target_freeze=True,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        assert_pause_discharge=True,
        assert_status="Freeze charging",
        assert_discharge_rate=1000,
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=50,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_freeze2_no_pause",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        reserve=1,
        assert_pause_discharge=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=0,
        assert_soc_target=50,
        assert_immediate_soc_target=50,
        set_reserve_enable=False,
        has_timed_pause=False,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_battery_target_freeze=True,
    )
    if failed:
        return failed

    failed |= run_execute_test(my_predbat, "charge_freeze3", charge_window_best=charge_window_best2, charge_limit_best=charge_limit_best_frz, assert_charge_time_enable=False, set_charge_window=True, set_export_window=True, soc_kw=5)

    failed |= run_execute_test(my_predbat, "no_charge4", set_charge_window=True, set_export_window=True)
    failed |= run_execute_test(
        my_predbat,
        "charge_later",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_later_hybrid",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        inverter_hybrid=True,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_later_no_soc",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_target_soc=False,
        assert_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "freeze_later_no_soc",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_target_soc=False,
        assert_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_later_no_enable_time",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_charge_enable_time=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_later_no_enable_time_hybrid",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_charge_enable_time=False,
        inverter_hybrid=True,
        assert_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "charge_later_no_enable_time_no_soc",
        charge_window_best=charge_window_best2,
        charge_limit_best=charge_limit_best,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        has_charge_enable_time=False,
        has_target_soc=False,
        assert_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(my_predbat, "charge_later2", charge_window_best=charge_window_best6, charge_limit_best=charge_limit_best, assert_charge_time_enable=False, set_charge_window=True, set_export_window=True, assert_status="Demand")
    failed |= run_execute_test(my_predbat, "no_charge5", set_charge_window=True, set_export_window=True, assert_immediate_soc_target=0)
    # Reset inverters
    inverters = [ActiveTestInverter(0, 0, 10.0, my_predbat.now_utc), ActiveTestInverter(1, 0, 10.0, my_predbat.now_utc)]
    my_predbat.inverters = inverters

    failed |= run_execute_test(my_predbat, "no_discharge", export_window_best=export_window_best, export_limits_best=export_limits_best, assert_reserve=-1)
    failed |= run_execute_test(my_predbat, "no_discharge2", export_window_best=export_window_best, export_limits_best=export_limits_best, set_charge_window=True, set_export_window=True, soc_kw=0, assert_status="Hold exporting")
    failed |= run_execute_test(
        my_predbat,
        "discharge_upcoming1",
        export_window_best=export_window_best3,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=0,
        assert_force_export=False,
        assert_discharge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 90 + 1,
    )
    failed |= run_execute_test(my_predbat, "no_discharge3b", export_window_best=export_window_best6, export_limits_best=export_limits_best, set_charge_window=True, set_export_window=True, soc_kw=0)
    failed |= run_execute_test(
        my_predbat,
        "discharge_upcoming2",
        export_window_best=export_window_best4,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=0,
        assert_force_export=False,
        assert_discharge_start_time_minutes=my_predbat.minutes_now + 15,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 90 + 1,
    )
    # Freeze should not set the timer as it doesn't actually export
    failed |= run_execute_test(
        my_predbat,
        "discharge_upcoming3",
        export_window_best=export_window_best3,
        export_limits_best=export_limits_best_frz,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=0,
        assert_force_export=False,
        assert_discharge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 90 + 1,
    )
    # GEC (GivEnergy Cloud) inverters use an immediate ECO toggle switch - ECO mode must NOT be turned off
    # before the export window actually starts, otherwise the battery stops supplying demand load early.
    # With inv_has_ge_eco_toggle=True the pre-window adjust_force_export call should pass force_export=False.
    failed |= run_execute_test(
        my_predbat,
        "discharge_upcoming_ge_eco_prewindow",
        export_window_best=export_window_best3,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        has_ge_eco_toggle=True,
        assert_force_export=False,
        assert_status="Demand",
        assert_discharge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 90 + 1,
    )
    # Confirm the existing behaviour for standard inverters (inv_has_ge_eco_toggle=False) is unchanged:
    # force_export=True is still passed to pre-program the discharge window.
    failed |= run_execute_test(
        my_predbat,
        "discharge_upcoming_std_prewindow",
        export_window_best=export_window_best3,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now + 30,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 90 + 1,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_discharge_car",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=0,
        assert_status="Hold exporting, Hold for car",
        car_slot=charge_window_best_slot,
        assert_pause_discharge=True,
        assert_discharge_rate=1000,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_discharge_car2",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=0,
        assert_status="Hold exporting, Hold for car",
        car_slot=charge_window_best_slot,
        assert_pause_discharge=False,
        assert_discharge_rate=0,
        assert_reserve=1,
        has_timed_pause=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_car_full_bat",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Exporting",
        # A fleet acting in unison must not repeat the headline status on every segment (v8.48.4 regression)
        assert_status_extra=" target 100%-0% / 100%-0%",
        # set_charge_window and set_export_window both true, actively exporting: this is the
        # combination that used to also fire an extra adjust_charge_immediate(0) call after the
        # export was started, clobbering a shared mode-select entity back off on service-template
        # inverters such as Tesla (GH#4165, GH#4641). No assert_immediate_charge_soc_target_array
        # here means it defaults to "untouched" (-1) for an "Exporting" status - i.e.
        # adjust_charge_immediate() must not have been called at all this cycle.
        car_slot=charge_window_best_slot,
        car_charging_from_battery=True,
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_immediate_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_car_full_bat2",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Exporting",
        car_slot=charge_window_best_slot,
        car_charging_from_battery=False,
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_immediate_soc_target=0,
    )
    if failed:
        return failed

    # Single-inverter status text (v8.48.4 regression): every other case in this module runs two
    # inverters, so the single-inverter rendering had no end-to-end coverage at all and shipped
    # showing the headline status twice - "Exporting target Exporting 19%-5%".
    two_inverters = my_predbat.inverters
    my_predbat.inverters = [two_inverters[0]]
    my_predbat.args["num_inverters"] = 1
    failed |= run_execute_test(
        my_predbat,
        "single_inverter_export_status",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Exporting",
        assert_status_extra=" target 100%-0%",
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_immediate_soc_target=0,
    )
    my_predbat.inverters = two_inverters
    my_predbat.args["num_inverters"] = 2
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_discharge_car_demand1",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Hold for car",
        assert_pause_discharge=True,
        car_slot=charge_window_best_slot,
        assert_immediate_soc_target=100,
        car_charging_from_battery=False,
    )
    if failed:
        return failed

    # Discharge-hold applies regardless of car_energy_reported_load; that switch controls whether EV
    # energy is included in the CT-clamp house-load model, not whether we enforce the discharge hold.
    failed |= run_execute_test(
        my_predbat,
        "no_discharge_car_demand1b",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Hold for car",
        assert_pause_discharge=True,
        car_slot=charge_window_best_slot,
        assert_immediate_soc_target=100,
        car_charging_from_battery=False,
        car_energy_reported_load=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_discharge_car_demand2",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Demand",
        assert_pause_discharge=False,
        car_slot=charge_window_best_slot,
        car_charging_from_battery=False,
        car_soc=100,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "no_discharge_car_demand1",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Demand",
        assert_pause_discharge=False,
        car_slot=charge_window_best_no_slot,
        assert_immediate_soc_target=100,
        car_charging_from_battery=False,
    )
    if failed:
        return failed

    # A slot cancelled for an export is a car that will not charge, so it does not hold the battery; a car
    # really drawing power (car_charging_now) still does, and so does a slot that is not the cancelled one
    failed |= run_execute_test(
        my_predbat,
        "car_slot_cancelled_no_hold",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Demand",
        assert_pause_discharge=False,
        car_slot=charge_window_best_slot,
        car_cancelled_for_export={0: [(charge_window_best_slot[0]["start"], charge_window_best_slot[0]["end"])]},
        car_charging_from_battery=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "car_slot_other_cancelled_holds",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Hold for car",
        assert_pause_discharge=True,
        car_slot=charge_window_best_slot,
        car_cancelled_for_export={0: [(charge_window_best_slot[0]["end"], charge_window_best_slot[0]["end"] + 30)]},
        assert_immediate_soc_target=100,
        car_charging_from_battery=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "car_now_hold_slot_cancelled",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Hold for car",
        assert_pause_discharge=True,
        car_slot=charge_window_best_slot,
        car_charging_now=True,
        car_cancelled_for_export={0: [(charge_window_best_slot[0]["start"], charge_window_best_slot[0]["end"])]},
        assert_immediate_soc_target=100,
        car_charging_from_battery=False,
    )
    if failed:
        return failed

    # car_charging_now holds the battery on its own, with no car slot: the car is drawing power, so
    # the battery must not feed it whatever the plan says. Only the slot route checks the modelled
    # car SoC - a sensor reporting the car charging outranks a model saying it is full.
    failed |= run_execute_test(
        my_predbat,
        "car_now_hold",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Hold for car",
        assert_pause_discharge=True,
        car_charging_now=True,
        assert_immediate_soc_target=100,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "car_now_hold_car_full",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Hold for car",
        assert_pause_discharge=True,
        car_charging_now=True,
        car_soc=100,
        assert_immediate_soc_target=100,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "car_now_from_battery",
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Demand",
        assert_pause_discharge=False,
        car_charging_now=True,
        car_charging_from_battery=True,
        assert_immediate_soc_target=100,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "car_now_exporting",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=100,
        assert_status="Exporting",
        car_charging_now=True,
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_immediate_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_long",
        export_window_best=export_window_best7,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 12 * 60 + 1,
        soc_kw=10,
        assert_status="Exporting",
        assert_force_export=True,
        assert_immediate_soc_target=0,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )
    if failed:
        return failed

    # A 6.3 kW inverter can use more than the remaining 0.325 kWh before the next plan.
    saved_efficiency = my_predbat.battery_loss_discharge
    my_predbat.battery_loss_discharge = 1.0
    try:
        failed |= run_execute_test(
            my_predbat,
            "discharge_near_reserve",
            export_window_best=export_window_best,
            export_limits_best=export_limits_best,
            assert_force_export=True,
            set_charge_window=True,
            set_export_window=True,
            soc_kw=2.75,
            reserve=2,
            assert_status="Exporting",
            assert_immediate_soc_target=0,
            assert_discharge_start_time_minutes=my_predbat.minutes_now,
            assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
            battery_max_rate=6300,
            assert_discharge_rate=3250,
        )
        for inverter in my_predbat.inverters:
            if inverter.immediate_discharge_power != 3250 or not inverter.discharge_rate_strict:
                print("ERROR: The discharge service must start with the capped rate")
                failed = True
        saved_balance = my_predbat.balance_inverters_enable
        my_predbat.balance_inverters_enable = True
        try:
            my_predbat.rebalance_inverter_rates()
            for inverter in my_predbat.inverters:
                if inverter.discharge_rate > 3250 or not inverter.discharge_rate_strict:
                    print("ERROR: Quick balance must respect the export cap")
                    failed = True

            # The balance poll re-applies the cap with no start_capped_export() after it: a cap write that
            # cannot be confirmed must stop the running export there and then, and record no live rate
            for inverter in my_predbat.inverters:
                inverter.discharge_rate_write_ok = False
            my_predbat.rebalance_inverter_rates()
            for inverter in my_predbat.inverters:
                if inverter.force_export or inverter.immediate_discharge_soc_target != EXPORT_LIMIT_IDLE or inverter.requested_discharge_w != 0:  # encoding-ok: the idle target execute.py passes to adjust_export_immediate()
                    print(
                        "ERROR: Inverter {} an unconfirmed cap in the balance poll must stop the export: force_export {} immediate target {} requested {}W".format(
                            inverter.id, inverter.force_export, inverter.immediate_discharge_soc_target, inverter.requested_discharge_w
                        )
                    )
                    failed = True
        finally:
            my_predbat.balance_inverters_enable = saved_balance
            for inverter in my_predbat.inverters:
                inverter.discharge_rate_write_ok = True

        # The same failure in the plan cycle: start_capped_export() must not re-arm the export it stopped,
        # so the rate it starts from has to be the 0 the failed write recorded, not the cap
        for inverter in my_predbat.inverters:
            inverter.discharge_rate_write_ok = False
            inverter.force_export = True
        try:
            failed |= run_execute_test(
                my_predbat,
                "discharge_near_reserve_cap_unconfirmed",
                export_window_best=export_window_best,
                export_limits_best=export_limits_best,
                assert_force_export=False,
                set_charge_window=True,
                set_export_window=True,
                soc_kw=2.75,
                reserve=2,
                assert_status="Exporting",
                assert_immediate_soc_target=EXPORT_LIMIT_IDLE,
                battery_max_rate=6300,
                assert_discharge_rate=3250,
            )
            for inverter in my_predbat.inverters:
                if inverter.requested_discharge_w != 0:
                    print("ERROR: Inverter {} an unconfirmed cap must record 0W requested, got {}W".format(inverter.id, inverter.requested_discharge_w))
                    failed = True
        finally:
            for inverter in my_predbat.inverters:
                inverter.discharge_rate_write_ok = True

        # The cap is written but the inverter refuses to start the export window: go to idle rather than leave it half-armed
        for inverter in my_predbat.inverters:
            inverter.force_export_result = False
            inverter.force_export = True
        try:
            failed |= run_execute_test(
                my_predbat,
                "discharge_near_reserve_force_export_refused",
                export_window_best=export_window_best,
                export_limits_best=export_limits_best,
                assert_force_export=False,
                set_charge_window=True,
                set_export_window=True,
                soc_kw=2.75,
                reserve=2,
                assert_status="Exporting",
                assert_immediate_soc_target=EXPORT_LIMIT_IDLE,
                battery_max_rate=6300,
                assert_discharge_rate=3250,
            )
        finally:
            for inverter in my_predbat.inverters:
                inverter.force_export_result = None

        failed |= run_execute_test(
            my_predbat,
            "discharge_without_reserve_headroom",
            export_window_best=export_window_best,
            export_limits_best=export_limits_best,
            set_charge_window=True,
            set_export_window=True,
            soc_kw=2.062,
            reserve=2,
            assert_status="Hold exporting",
        )
    finally:
        my_predbat.battery_loss_discharge = saved_efficiency
    if failed:
        return failed

    # Test inverter_limit_export: discharge rate during forced export should be capped to battery_max_export_rate (500) not battery_max_rate (1000)
    failed |= run_execute_test(
        my_predbat,
        "discharge_limit_export",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        battery_max_rate=1000,
        battery_max_export_rate=500,
        assert_discharge_rate=500,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_charge1",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        charge_limit_best=charge_limit_best0,
        charge_window_best=charge_window_best9,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        minutes_now=775,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_charge2",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        charge_limit_best=charge_limit_best0,
        charge_window_best=charge_window_best9,
        assert_force_export=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Charging",
        assert_immediate_soc_target=100,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 90,
        assert_charge_time_enable=True,
        minutes_now=780,
        update_plan=True,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge2_no_reserve",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best2,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=50,
        assert_soc_target=50,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        set_reserve_enable=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge2_no_reserve_no_pause",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best2,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=50,
        assert_soc_target=50,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        set_reserve_enable=False,
        has_timed_pause=False,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge2",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best2,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=50,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge3",
        export_window_best=export_window_best2,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 90 + 1,
        assert_discharge_rate=1000,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge4",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best3,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=50,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_discharge_rate=1000,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge5",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best3,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=50,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_discharge_rate=500,
        set_export_low_power=True,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_midnight1",
        export_window_best=export_window_best5,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 23 * 60 + 1,
    )
    if failed:
        return failed

    # Export window running a day past its start: the end (with the 1 minute export margin) must stay short of a day
    failed |= run_execute_test(
        my_predbat,
        "export_window_exactly_one_day",
        export_window_best=[{"start": 12 * 60, "end": 12 * 60 + 24 * 60, "average": 1}],
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        minutes_now=12 * 60 + 15,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=12 * 60,
        assert_discharge_end_time_minutes=12 * 60 + 24 * 60 - 1,
    )
    if failed:
        return failed

    # As for charge: room for an end skew past the start skew, applied when the times are written
    my_predbat.inverter_clock_skew_discharge_end = 1
    failed |= run_execute_test(
        my_predbat,
        "export_window_exactly_one_day_skew",
        export_window_best=[{"start": 12 * 60, "end": 12 * 60 + 24 * 60, "average": 1}],
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        minutes_now=12 * 60 + 15,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=12 * 60,
        assert_discharge_end_time_minutes=12 * 60 + 24 * 60 - 2,
    )
    my_predbat.inverter_clock_skew_discharge_end = 0
    if failed:
        return failed

    # As for charge: a day-long export window that has not started yet is kept short of a day by the cap alone
    failed |= run_execute_test(
        my_predbat,
        "export_window_exactly_one_day_future",
        export_window_best=[{"start": 12 * 60 + 30, "end": 12 * 60 + 30 + 24 * 60, "average": 1}],
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        minutes_now=12 * 60,
        inverter_discharge_time_minutes_start=-1,
        assert_discharge_start_time_minutes=12 * 60 + 30,
        assert_discharge_end_time_minutes=12 * 60 + 30 + 24 * 60 - 1,
    )
    if failed:
        return failed

    # Can span midnight false test
    for inverter in my_predbat.inverters:
        inverter.inv_can_span_midnight = False

    for can_span_midnight in [False, True]:
        for inverter in my_predbat.inverters:
            inverter.inv_can_span_midnight = can_span_midnight
        failed |= run_execute_test(
            my_predbat,
            "export_retained_yesterday_start_{}".format(can_span_midnight),
            export_window_best=[{"start": 0, "end": 330, "average": 1}],
            export_limits_best=export_limits_best,
            set_charge_window=True,
            set_export_window=True,
            soc_kw=10,
            minutes_now=45,
            inverter_charge_time_minutes_start=720,
            inverter_charge_time_minutes_end=780,
            inverter_discharge_time_minutes_start=-30,
            inverter_discharge_time_minutes_end=330,
            assert_force_export=True,
            assert_status="Exporting",
            assert_immediate_soc_target=0,
            assert_discharge_start_time_minutes=-30 if can_span_midnight else 0,
            assert_discharge_end_time_minutes=331 if can_span_midnight else 330,
        )
        if failed:
            return failed
    for inverter in my_predbat.inverters:
        inverter.inv_can_span_midnight = False

    failed |= run_execute_test(
        my_predbat,
        "export_tomorrow_crosses_its_midnight",
        export_window_best=[{"start": 1450, "end": 3210, "average": 1}],
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        minutes_now=1430,
        inverter_discharge_time_minutes_start=1450,
        assert_status="Demand",
        assert_force_export=True,
        assert_discharge_start_time_minutes=1450,
        assert_discharge_end_time_minutes=2879,
    )
    if failed:
        return failed

    # An export already under way keeps the start the inverter holds, rather than rewriting it to "now" every
    # cycle (one register write per cycle on a cloud inverter). Only a charge window it really overlaps moves it on:
    # an empty charge window (start == end), or one that starts exactly as the export ends, is not an overlap.
    for name, charge_start, charge_end, export_end, want_start, want_end in (
        ("export_running_keeps_start_empty_charge_window", 1440, 1440, 1440, 1250, 1439),
        ("export_running_keeps_start_touching_charge_window", 1380, 1440, 1380, 1250, 1380),
        ("export_running_moves_start_overlapping_charge_window", 1300, 1400, 1380, 1260, 1380),
    ):
        failed |= run_execute_test(
            my_predbat,
            name,
            export_window_best=[{"start": 1250, "end": export_end, "average": 1}],
            export_limits_best=export_limits_best,
            set_charge_window=True,
            set_export_window=True,
            soc_kw=10,
            minutes_now=1260,
            inverter_charge_time_minutes_start=charge_start,
            inverter_charge_time_minutes_end=charge_end,
            inverter_discharge_time_minutes_start=1250,
            inverter_discharge_time_minutes_end=export_end,
            assert_force_export=True,
            assert_status="Exporting",
            assert_immediate_soc_target=0,
            assert_discharge_start_time_minutes=want_start,
            assert_discharge_end_time_minutes=want_end,
        )
        if failed:
            return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_midnight2",
        export_window_best=export_window_best5,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=24 * 60 - 1,
    )
    for inverter in my_predbat.inverters:
        inverter.inv_can_span_midnight = True

    # Charge/discharge with rate
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = True
    failed |= run_execute_test(
        my_predbat,
        "discharge_with_rate",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_charge_rate=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )
    if failed:
        return failed

    failed |= run_execute_test(
        my_predbat,
        "discharge_freeze",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best_frz,
        assert_force_export=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Freeze exporting",
        assert_pause_charge=True,
        assert_charge_rate=0,
        assert_immediate_soc_target=90,
    )
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = False
    if failed:
        return failed
    failed |= run_execute_test(
        my_predbat,
        "discharge_freeze2",
        export_window_best=export_window_best2,
        export_limits_best=export_limits_best_frz,
        assert_force_export=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Freeze exporting",
        assert_pause_charge=True,
        assert_charge_rate=1000,
        assert_immediate_soc_target=90,
    )
    failed |= run_execute_test(
        my_predbat,
        "discharge_freeze2b",
        export_window_best=export_window_best2,
        export_limits_best=export_limits_best_frz,
        assert_force_export=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Freeze exporting",
        assert_pause_charge=False,
        assert_charge_rate=0,
        assert_immediate_soc_target=90,
        has_timed_pause=False,
    )
    # Freeze exporting is not a force export: discharge stays live in demand, so a car slot must
    # still hold the battery (discharge rate 0, reserve pinned at SoC+1) rather than drain into the car (#5612)
    failed |= run_execute_test(
        my_predbat,
        "discharge_freeze_car",
        export_window_best=export_window_best2,
        export_limits_best=export_limits_best_frz,
        car_slot=charge_window_best_slot,
        assert_force_export=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Freeze exporting, Hold for car",
        assert_pause_charge=False,
        assert_charge_rate=0,
        assert_discharge_rate=0,
        assert_reserve=91,
        assert_immediate_soc_target=90,
        assert_immediate_discharge_soc_target_array=[90] * len(my_predbat.inverters),
        has_timed_pause=False,
    )
    # On a timed-pause inverter the freeze has already claimed the single pause write for charge only, so the
    # car hold cannot also pause discharge - the status must not claim a hold that never reached the inverter
    failed |= run_execute_test(
        my_predbat,
        "discharge_freeze_car_timed_pause",
        export_window_best=export_window_best2,
        export_limits_best=export_limits_best_frz,
        car_slot=charge_window_best_slot,
        assert_force_export=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=9,
        assert_status="Freeze exporting",
        assert_pause_charge=True,
        assert_pause_discharge=False,
        assert_charge_rate=1000,
        assert_immediate_soc_target=90,
    )
    failed |= run_execute_test(my_predbat, "no_charge5", set_charge_window=True, set_export_window=True)
    failed |= run_execute_test(
        my_predbat, "car", car_slot=charge_window_best_slot, set_charge_window=True, set_export_window=True, assert_status="Hold for car", assert_pause_discharge=True, assert_discharge_rate=1000, soc_kw=1, assert_immediate_soc_target=10
    )
    failed |= run_execute_test(
        my_predbat,
        "car2",
        car_slot=charge_window_best_slot,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold for car",
        assert_pause_discharge=False,
        assert_discharge_rate=0,
        has_timed_pause=False,
        soc_kw=1,
        assert_immediate_soc_target=10,
        assert_reserve=11,
    )
    # A Powerwall honours no reserve between 80 and 100 (GH#6046), so a car hold above 80% asks for 100: the battery
    # is topped up from the grid rather than allowed to run into the car
    failed |= run_execute_test(
        my_predbat,
        "car2_powerwall_above_80_holds_at_100",
        car_slot=charge_window_best_slot,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold for car",
        assert_pause_discharge=False,
        assert_discharge_rate=0,
        has_timed_pause=False,
        soc_kw=8.6,
        assert_immediate_soc_target=86,
        assert_reserve=100,
        reserve_above_soc_charges_from_grid=True,
        reserve_full_only_above_80=True,
    )
    # At or below 80% the Powerwall honours the reserve, so the car hold is the SoC rounded down as before
    failed |= run_execute_test(
        my_predbat,
        "car2_powerwall_below_80_holds_at_soc",
        car_slot=charge_window_best_slot,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold for car",
        assert_pause_discharge=False,
        assert_discharge_rate=0,
        has_timed_pause=False,
        soc_kw=6.0,
        assert_immediate_soc_target=60,
        assert_reserve=60,
        reserve_above_soc_charges_from_grid=True,
        reserve_full_only_above_80=True,
    )
    # A freeze is not a car hold: above 80% it still asks for the SoC, leaving the device component to hold it
    # near that level (teslemetry's band rule) rather than fill it to 100
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_powerwall_above_80_asks_for_soc",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=8.6,
        assert_pause_discharge=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=86,
        assert_soc_target=100,
        assert_immediate_soc_target=86,
        has_timed_pause=False,
        reserve_above_soc_charges_from_grid=True,
        reserve_full_only_above_80=True,
    )
    failed |= run_execute_test(
        my_predbat,
        "car_charge",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        soc_kw=0,
        car_slot=charge_window_best_slot,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging, Hold for car",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_immediate_soc_target=100,
        assert_pause_discharge=True,
    )
    # #3899: holding the car off the battery must not ratchet reserve while the battery is actually
    # charging - it is filling from the grid, so it cannot be feeding the car, and tracking a rising
    # SoC costs a register write per 1%. Reserve resets for the duration instead; the "car2" scenario
    # above covers it being latched at SoC+1 once charging is no longer running.
    failed |= run_execute_test(
        my_predbat,
        "car_charge_no_reserve_ratchet",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        soc_kw=5,
        car_slot=charge_window_best_slot,
        assert_charge_time_enable=True,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Charging, Hold for car",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_immediate_soc_target=100,
        has_timed_pause=False,
        assert_pause_discharge=False,
        assert_reserve=0,
    )
    # #5419: nor may it pin the discharge rate to 0 while charging - a charging battery cannot feed the car, and
    # some GivEnergy inverters will not grid-charge at all with the rate at 0 and the SoC on the reserve. The
    # scenario above asserts the rate staying at its maximum. Once the battery stops charging and holds instead,
    # it can feed the car again, so the rate hold must still apply there:
    failed |= run_execute_test(
        my_predbat,
        "car_charge2_no_pause",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        soc_kw=10,
        car_slot=charge_window_best_slot,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging, Hold for car",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_immediate_soc_target=50,
        assert_soc_target=100,
        assert_reserve=100,
        has_timed_pause=False,
        assert_pause_discharge=False,
        assert_discharge_rate=0,
    )
    failed |= run_execute_test(
        my_predbat,
        "car_charge2",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best2,
        soc_kw=10,
        car_slot=charge_window_best_slot,
        assert_charge_time_enable=False,
        set_charge_window=True,
        set_export_window=True,
        assert_status="Hold charging, Hold for car",
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=-1,
        assert_immediate_soc_target=50,
        assert_soc_target=100,
        assert_reserve=51,
        assert_pause_discharge=True,
    )
    failed |= run_execute_test(
        my_predbat,
        "car_discharge",
        car_slot=charge_window_best_slot,
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        assert_force_export=True,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )

    # Reset test
    for inverter in my_predbat.inverters:
        inverter.current_hold_cycle_calls = []
        inverter.current_holds_released_directions = []
    my_predbat.reset_inverter()
    # Safe mode is not a hold: reset releases the 0 A current holds of each direction it rewrites - here both windows are on (#5972)
    for inverter in my_predbat.inverters:
        if sorted(inverter.current_holds_released_directions) != ["charge", "discharge"]:
            print("ERROR: reset_inverter should release inverter {} charge and discharge holds, got {}".format(inverter.id, inverter.current_holds_released_directions))
            failed = True
    failed |= run_execute_test(
        my_predbat,
        "demand_after_reset",
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_reserve=0,
        assert_immediate_soc_target=0,
        assert_soc_target=100,
    )

    # Test for bug fix: charge_limit_best[0] comparison and unit conversion
    # Bug 1: self.charge_limit_best != self.reserve was comparing list to scalar (always True)
    # Bug 2: self.soc_kw was used directly instead of calc_percent_limit(self.soc_kw, self.soc_max)
    # This test verifies freeze charge works correctly with proper percent conversion
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_target_soc_percent_conversion",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_frz,  # [1] = reserve, triggers freeze charge
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,  # 5 kWh current level
        soc_max=10,  # 10 kWh max -> 50% SoC
        assert_status="Freeze charging",
        assert_pause_discharge=True,
        assert_soc_target=100,  # Freeze charge sets target to 100%
        assert_immediate_soc_target=50,  # Current SoC% should be 50%, not 5%
    )
    if failed:
        return failed

    # Test for GitHub issue #3107: Floating point rounding causes freeze charge mismatch
    # When charge_limit_best is rounded to 0.5 kWh but reserve is 0.51 kWh (5% of 10.149 kWh)
    # they should both equal 5% and trigger freeze charge, not hold charge
    charge_limit_best_rounded = [0.5]  # 0.5 kWh is the charge limit rounded down by dp2() from ~0.507 (5% of 10.149 kWh)
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_rounding_issue_3107",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best_rounded,  # 0.5 kWh rounds to 5%
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10.048,  # Current SoC at 99%
        soc_max=10.149,  # Real-world battery size
        reserve=0.51,  # 5% of 10.149 = 0.50745, rounds to 0.51 with dp3()
        assert_status="Freeze charging",  # Should be freeze, not "Hold charging"
        assert_pause_discharge=True,
        assert_soc_target=100,
        assert_immediate_soc_target=99,  # Current SoC% = 10.048/10.149 = ~99%
    )
    if failed:
        return failed

    # iBoost hold without timed pause (lines 476-478): discharge rate set to 0 instead of pause
    my_predbat.iboost_enable = True
    my_predbat.iboost_prevent_discharge = True
    my_predbat.iboost_running_full = True
    failed |= run_execute_test(
        my_predbat,
        "no_charge_iboost_no_pause",
        set_charge_window=True,
        set_export_window=True,
        has_timed_pause=False,
        assert_status="Hold for iBoost",
        soc_kw=1,
        assert_immediate_soc_target=10,
        assert_pause_discharge=False,
        assert_discharge_rate=0,
        assert_reserve=11,  # soc_percent=10, min(10+1, 100)=11
    )
    my_predbat.iboost_enable = False
    my_predbat.iboost_prevent_discharge = False
    my_predbat.iboost_running_full = False
    if failed:
        return failed

    # set_freeze_export_during_demand tests (lines 419-433): demand mode prevents charging
    my_predbat.set_freeze_export_during_demand = True

    # Sub-test: inv_charge_discharge_with_rate=True + inv_has_timed_pause=True (lines 423-428)
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = True
    failed |= run_execute_test(
        my_predbat,
        "freeze_export_demand_with_rate",
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand [Freeze exporting]",
        assert_charge_rate=0,
        assert_pause_charge=True,
        assert_discharge_rate=1000,
    )
    for inverter in my_predbat.inverters:
        inverter.inv_charge_discharge_with_rate = False
    if failed:
        return failed

    # Sub-test: inv_charge_discharge_with_rate=False + inv_has_timed_pause=True (lines 426-428)
    failed |= run_execute_test(
        my_predbat,
        "freeze_export_demand_timed_pause",
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand [Freeze exporting]",
        assert_charge_rate=1000,
        assert_pause_charge=True,
        assert_discharge_rate=1000,
    )
    if failed:
        return failed

    # The same single pause write leaves a car hold unable to pause discharge here too, so no hold is published;
    # the charge freeze service call the hold drives (immediate target = current SoC) still goes out
    failed |= run_execute_test(
        my_predbat,
        "freeze_export_demand_timed_pause_car",
        car_slot=charge_window_best_slot,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=1,
        assert_status="Demand [Freeze exporting]",
        assert_charge_rate=1000,
        assert_pause_charge=True,
        assert_pause_discharge=False,
        assert_discharge_rate=1000,
        assert_immediate_soc_target=10,
        assert_immediate_charge_soc_target_array=[10] * len(my_predbat.inverters),
    )
    if failed:
        return failed

    # Sub-test: inv_charge_discharge_with_rate=False + inv_has_timed_pause=False (lines 429-431)
    failed |= run_execute_test(
        my_predbat,
        "freeze_export_demand_no_pause",
        set_charge_window=True,
        set_export_window=True,
        has_timed_pause=False,
        assert_status="Demand [Freeze exporting]",
        assert_charge_rate=0,
        assert_pause_charge=False,
        assert_discharge_rate=1000,
    )

    my_predbat.set_freeze_export_during_demand = False
    if failed:
        return failed

    # Export with inv_has_discharge_enable_time=False (lines 505-506): soc_target set to 0
    for inverter in my_predbat.inverters:
        inverter.inv_has_discharge_enable_time = False
    failed |= run_execute_test(
        my_predbat,
        "export_no_discharge_enable_time",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        assert_status="Exporting",
        assert_soc_target=0,
        assert_immediate_soc_target=0,
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )
    for inverter in my_predbat.inverters:
        inverter.inv_has_discharge_enable_time = True
    if failed:
        return failed

    # Export with inverter_hybrid=True (lines 511-513): soc_target set to 0 (no AC-coupled reset)
    failed |= run_execute_test(
        my_predbat,
        "export_hybrid",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=5,
        inverter_hybrid=True,
        assert_status="Exporting",
        assert_soc_target=0,
        assert_immediate_soc_target=0,
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
    )
    if failed:
        return failed

    # Charge freeze approaching, not yet charging, inv_has_target_soc=False (line 534-536)
    # Pre-set charge_end_time_minutes so the approaching-window SOC path is entered even though
    # disable_charge_window() (not adjust_charge_window()) is called at the approaching-window step
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_approaching_no_target_soc",
        charge_window_best=charge_window_best_soon,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        has_target_soc=False,
        inverter_charge_time_minutes_end=my_predbat.minutes_now + 60,
        assert_status="Demand",
        assert_charge_time_enable=False,
        assert_soc_target=0,
    )
    if failed:
        return failed

    # Charge freeze approaching, not yet charging, inv_has_target_soc=True (lines 537-540): hold at 100%
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_approaching_with_target_soc",
        charge_window_best=charge_window_best_soon,
        charge_limit_best=charge_limit_best_frz,
        set_charge_window=True,
        set_export_window=True,
        has_target_soc=True,
        inverter_charge_time_minutes_end=my_predbat.minutes_now + 60,
        assert_status="Demand",
        assert_charge_time_enable=False,
        assert_soc_target=100,
    )
    if failed:
        return failed

    # Alert status append (lines 629-630)
    my_predbat.alert_active_keep = {my_predbat.minutes_now: 1}
    failed |= run_execute_test(
        my_predbat,
        "status_alert",
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand [Alert]",
    )
    my_predbat.alert_active_keep = {}
    if failed:
        return failed

    # Manual SoC status append (lines 631-632)
    my_predbat.manual_soc_keep = {my_predbat.minutes_now: 1}
    failed |= run_execute_test(
        my_predbat,
        "status_manual_soc",
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand [Manual SoC]",
    )
    my_predbat.manual_soc_keep = {}
    if failed:
        return failed

    # Export window overlaps charge window (line 317): discharge_start_time_minutes is in the past,
    # within the charge window range, so the export start is clamped to max(window start, minutes_now)
    for inverter in my_predbat.inverters:
        inverter.discharge_start_time_minutes = 100
    failed |= run_execute_test(
        my_predbat,
        "export_overlap_charge_window",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        inverter_charge_time_minutes_end=my_predbat.minutes_now + 60,
        assert_status="Exporting",
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_immediate_soc_target=0,
    )
    if failed:
        return failed

    # Export window would wrap over 24 hours (lines 330-331): start time gets realigned to the
    # nearest plan_interval_minutes boundary rather than left far in the past, and the end is cut
    # to a minute short of a day (written as clock times, a 25 hour window would end at 13:01 today)
    export_window_best_long = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 1500, "average": 1}]
    for inverter in my_predbat.inverters:
        inverter.discharge_start_time_minutes = -1
    failed |= run_execute_test(
        my_predbat,
        "export_window_wrap_avoid",
        export_window_best=export_window_best_long,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        assert_status="Exporting",
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 24 * 60 - 1,
        assert_immediate_soc_target=0,
    )
    if failed:
        return failed

    # Export window end coincides with the charge window start (line 342): the 1 minute margin
    # normally added to the export end time is dropped to avoid overlapping the charge window
    for inverter in my_predbat.inverters:
        inverter.discharge_start_time_minutes = my_predbat.minutes_now + 1000
    failed |= run_execute_test(
        my_predbat,
        "export_overlap_charge_start",
        export_window_best=export_window_best,
        export_limits_best=export_limits_best,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=10,
        inverter_charge_time_minutes_start=my_predbat.minutes_now + 60,
        assert_status="Exporting",
        assert_force_export=True,
        assert_discharge_start_time_minutes=my_predbat.minutes_now,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60,
        assert_immediate_soc_target=0,
    )
    for inverter in my_predbat.inverters:
        inverter.discharge_start_time_minutes = -1
    if failed:
        return failed

    # Register write counter feeds the Prometheus metric (line 613)
    my_predbat.inverters[0].count_register_writes = 1
    failed |= run_execute_test(
        my_predbat,
        "register_writes_metric",
        set_charge_window=True,
        set_export_window=True,
    )
    if failed:
        return failed

    # quick_inverter_data_update (lines 890-895): no-inverters guard and the happy path
    saved_inverters = my_predbat.inverters
    my_predbat.inverters = None
    if my_predbat.quick_inverter_data_update() is not False:
        print("ERROR: quick_inverter_data_update should return False when inverters is None")
        failed = True
    my_predbat.inverters = saved_inverters
    if failed:
        return failed

    if my_predbat.quick_inverter_data_update() is not True:
        print("ERROR: quick_inverter_data_update should return True")
        failed = True
    if failed:
        return failed

    # Template mode (#4965): update_pred() early-returns before fetch_config_options(), so the
    # attributes update_status() reads were never created - the quick update must skip rather
    # than AttributeError every 120 seconds. Deleting the attribute reproduces that state.
    saved_template = my_predbat.args.get("template")
    had_skew = "inverter_clock_skew_discharge_start" in my_predbat.__dict__
    saved_skew = my_predbat.__dict__.pop("inverter_clock_skew_discharge_start", None)
    my_predbat.args["template"] = True
    try:
        result = my_predbat.quick_inverter_data_update()
    finally:
        if had_skew:
            my_predbat.inverter_clock_skew_discharge_start = saved_skew
        if saved_template is None:
            my_predbat.args.pop("template", None)
        else:
            my_predbat.args["template"] = saved_template
    if result is not False:
        print("ERROR: quick_inverter_data_update should return False in template mode")
        failed = True
    if failed:
        return failed

    failed |= test_freeze_flags_do_not_leak_between_scenarios(my_predbat)
    if failed:
        return failed

    failed |= test_quick_poll_rebalance_guards(my_predbat)
    if failed:
        return failed

    failed |= test_stored_intent_is_the_executor_baseline(my_predbat)
    if failed:
        return failed

    failed |= test_balance_holds_do_not_raise_notifications(my_predbat)
    if failed:
        return failed

    failed |= test_balance_release_is_also_silent(my_predbat)
    if failed:
        return failed

    failed |= test_poll_clamps_stored_rates_to_refreshed_ceilings(my_predbat)
    if failed:
        return failed

    failed |= test_read_only_mode_writes_no_rates(my_predbat)
    if failed:
        return failed

    failed |= test_monitor_mode_writes_no_rates(my_predbat)
    if failed:
        return failed

    failed |= test_a_claimed_rate_is_written_even_when_rates_are_not_reset(my_predbat)
    if failed:
        return failed

    failed |= test_control_soc_only_sets_targets_without_writing_rates(my_predbat)
    if failed:
        return failed

    failed |= test_poll_does_not_apply_stale_intent_during_calibration(my_predbat)
    if failed:
        return failed

    failed |= test_calibration_discards_intent_collected_so_far(my_predbat)
    if failed:
        return failed

    failed |= test_crosscharge_is_prevented_through_execute_plan(my_predbat)
    if failed:
        return failed

    failed |= test_crosscharge_is_prevented_through_the_inverter_poll(my_predbat)
    if failed:
        return failed

    failed |= test_pv_surplus_holds_the_discharger_not_the_chargers(my_predbat)
    if failed:
        return failed

    failed |= test_executor_rate_survives_a_balance_hold(my_predbat)
    if failed:
        return failed

    failed |= test_discharge_balancing_through_execute_plan(my_predbat)
    if failed:
        return failed

    failed |= test_charge_balancing_through_execute_plan(my_predbat)
    if failed:
        return failed

    # Mixed fleet exporting to empty at 70% of fleet max. With a target of 0 the per-inverter
    # needs are the raw SoCs (9:1), which is NOT proportional to the rate ceilings (2600:1000) -
    # so the allocation genuinely differs from uniform scaling. The fuller inverter does more of
    # the work, and the fleet still delivers exactly the power the planner costed.
    export_window_best_alloc = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 20.0}]
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_export_allocation",
        export_window_best=export_window_best_alloc,
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 0, 0.7)],
        assert_force_export=True,
        soc_kw=10.0,
        soc_kw_array=[9.0, 1.0],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        battery_max_rate_array=[2600, 1000],
        set_charge_window=True,
        set_export_window=True,
        set_export_low_power=True,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        # Uniform scaling would give [1820, 700]. Allocating by need instead sends the fuller
        # inverter to 2268W and the emptier one to 252W - and 2268 + 252 = 2520 = 3600W * 0.7,
        # exactly the fleet power the planner costed.
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_discharge_rate_array=[2268, 252],
        assert_charge_rate_array=[2600, 1000],
    )
    if failed:
        return failed

    # Same heterogeneous fleet exporting at FULL power. The planned fleet power then equals the sum
    # of the ceilings, so every inverter clamps at its own maximum and the allocation collapses to
    # today's uniform scaling exactly. That provable no-op outside low power mode is what lets the
    # allocator ship without a switch, so it is pinned here rather than left as an argument.
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_export_full_rate_is_a_no_op",
        export_window_best=export_window_best_alloc,
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 0, 1.0)],
        assert_force_export=True,
        soc_kw=10.0,
        soc_kw_array=[9.0, 1.0],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        battery_max_rate_array=[2600, 1000],
        set_charge_window=True,
        set_export_window=True,
        set_export_low_power=True,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_discharge_rate_array=[2600, 1000],
        assert_charge_rate_array=[2600, 1000],
    )
    if failed:
        return failed

    # An inverter with nothing left to shed takes none of the budget and its share spills to the
    # one that can still deliver, so the fleet keeps putting out the power the planner costed
    # instead of sagging as inverters reach target one by one.
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_export_at_target_spills",
        export_window_best=export_window_best_alloc,
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 0, 0.7)],
        assert_force_export=True,
        soc_kw=9.5,
        soc_kw_array=[9.5, 0.0],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        battery_max_rate_array=[2600, 1000],
        set_charge_window=True,
        set_export_window=True,
        set_export_low_power=True,
        assert_status="Exporting",
        assert_immediate_soc_target=0,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        # Inverter 1 is at its target and takes none of the budget; its share spills to inverter 0,
        # so the fleet still delivers 2520W = 3600W * 0.7, the power the planner costed. Uniform
        # scaling would have given [1820, 700] and the fleet would have sagged to 1820W once
        # inverter 1 hit target.
        assert_discharge_rate_array=[2520, 0],
        assert_charge_rate_array=[2600, 1000],
    )
    if failed:
        return failed

    # Mixed fleet: 9.5kWh/2600W alongside 5.2kWh/1500W, one with timed pause and one without.
    # Nothing planned, so each inverter resets to its OWN maximum rather than a shared one -
    # which is what the per-inverter arrays exist to express. Asserts the plumbing, not new behaviour.
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_idle",
        soc_kw=7.35,
        soc_kw_array=[4.75, 2.6],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        battery_max_rate_array=[2600, 1500],
        has_timed_pause_array=[True, False],
        set_charge_window=True,
        set_export_window=True,
        assert_status="Demand",
        assert_charge_rate_array=[2600, 1500],
        assert_discharge_rate_array=[2600, 1500],
    )
    if failed:
        return failed

    # A freeze-charge hold on a mixed fleet: the inverter with timed pause holds via pause mode,
    # the one without expresses the same hold as discharge rate 0. That split is the F5 / #829
    # shape - with two writers the balancer's reset loop raised the zero back to max. This
    # characterises today's behaviour so the intent refactor has a regression guard.
    charge_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 5.0}]
    charge_limit_best = [my_predbat.reserve]
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_freeze_hold",
        charge_window_best=charge_window_best,
        charge_limit_best=charge_limit_best,
        soc_kw=7.35,
        soc_kw_array=[4.75, 2.6],
        soc_max=14.7,
        soc_max_array=[9.5, 5.2],
        battery_max_rate=2600,
        has_timed_pause_array=[True, False],
        set_charge_window=True,
        set_export_window=True,
        set_discharge_during_charge=False,
        assert_status="Freeze charging",
        assert_pause_discharge_array=[True, False],
        assert_discharge_rate_array=[2600, 0],
        assert_charge_rate_array=[2600, 2600],
        assert_immediate_soc_target=50,
        # Inverter 0 holds via pause mode so its reserve is untouched; inverter 1 has no timed
        # pause, so the hold is carried by reserve at soc_percent + 1 instead.
        assert_reserve_array=[0, 51],
    )
    if failed:
        return failed

    # A forced export to 30% at 70% power on two 5 kWh inverters at 80%, with different export rates (inverter_limit_export).
    # The change is shared by export rate, so the 3 kW inverter is sent to 5% and the 1 kW one to 55%, and they still have to shed
    # 3.75 and 1.25 kWh. The planned 2800W (4000W x 0.7) is allocated by those needs: 2100 + 700. Shared by the equal charge
    # rate it was [30, 30], needs of 2.5 kWh each, which gave [1800, 1000] (#4856 F2). The immediate export (discharge_start_service)
    # is sent the same per-inverter targets, so an inverter that stops itself at its target stops at its own share, not at the fleet's 30%.
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_export_target_follows_export_rate",
        export_window_best=export_window_best_alloc,
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 30, 0.7)],
        assert_force_export=True,
        soc_kw=8.0,
        soc_kw_array=[4.0, 4.0],
        soc_max=10.0,
        soc_max_array=[5.0, 5.0],
        battery_max_rate=2600,
        battery_max_rate_array=[2600, 2600],
        battery_max_export_rate_array=[3000, 1000],
        reserve=0,  # no reserve, so the only limit on each inverter is its export rate (the harness default of 1 kWh would hold the 3 kW inverter at its 0.5 kWh reserve first)
        set_charge_window=True,
        set_export_window=True,
        set_export_low_power=True,
        assert_status="Exporting",
        assert_immediate_discharge_soc_target_array=[5, 55],
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_discharge_rate_array=[2100, 700],
    )
    if failed:
        return failed

    # The same fleet with equal export rates but different charge/discharge rates: a forced export ignores the discharge rate,
    # so the inverters share the change equally (both to 30%, needs of 2.5 kWh each) and the planned 2600W (5200W x 0.5) is
    # split 1300 + 1300. Had the discharge rate been used they would have been sent to 5% and 55%, giving [1950, 650].
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_export_target_ignores_discharge_rate",
        export_window_best=export_window_best_alloc,
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 30, 0.5)],
        assert_force_export=True,
        soc_kw=8.0,
        soc_kw_array=[4.0, 4.0],
        soc_max=10.0,
        soc_max_array=[5.0, 5.0],
        battery_max_rate=2600,
        battery_max_rate_array=[3000, 1000],
        battery_max_export_rate_array=[2600, 2600],
        reserve=0,  # no reserve, so the only limit on each inverter is its export rate (the harness default of 1 kWh would hold the 3 kW inverter at its 0.5 kWh reserve first)
        set_charge_window=True,
        set_export_window=True,
        set_export_low_power=True,
        assert_status="Exporting",
        assert_immediate_soc_target=30,
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_charge_rate_array=[3000, 1000],  # not under test: the harness sets charge and discharge rates from battery_max_rate_array together
        assert_discharge_rate_array=[1300, 1300],
    )
    if failed:
        return failed

    # A forced export to 30% on two 5 kWh inverters at 80% with a 10% reserve (0.5 kWh each) and export rates of 3 kW / 1 kW. Shared by
    # export rate the 3 kW inverter would shed 3.75 kWh, which takes it below its reserve, so it sheds only the 3.5 kWh it has room for and
    # the 1 kW inverter takes the other 0.25 kWh (1.5 kWh in all). The planned 2000W (4000W x 0.5) is allocated by those needs: 1400 + 600.
    # Equal rates, as before, gave needs of 2.5 kWh each and [1000, 1000]; without the redistribution the 1 kW inverter would shed only 1.25 kWh, giving [1473, 526].
    # The immediate export targets are the same shares: 0.5 kWh of 5 = 10% (its reserve) and 2.5 kWh of 5 = 50%.
    failed |= run_execute_test(
        my_predbat,
        "mixed_fleet_export_target_reserve_redistributes",
        export_window_best=export_window_best_alloc,
        export_limits_best=[pack_export_limit(EXPORT_MODE_TARGET, 30, 0.5)],
        assert_force_export=True,
        soc_kw=8.0,
        soc_kw_array=[4.0, 4.0],
        soc_max=10.0,
        soc_max_array=[5.0, 5.0],
        reserve=1,
        battery_max_rate=2600,
        battery_max_rate_array=[2600, 2600],
        battery_max_export_rate_array=[3000, 1000],
        set_charge_window=True,
        set_export_window=True,
        set_export_low_power=True,
        assert_status="Exporting",
        assert_immediate_discharge_soc_target_array=[10, 50],
        assert_discharge_end_time_minutes=my_predbat.minutes_now + 60 + 1,
        assert_discharge_rate_array=[1400, 600],
    )
    if failed:
        return failed

    for control_monitor_test in (
        test_control_monitor_charging_counts_once,
        test_control_monitor_slow_reading_grace,
        test_control_monitor_expectation_after_start_service,
        test_control_monitor_exporting_expectation,
        test_control_monitor_read_only_records_nothing,
        test_control_monitor_read_only_between_plan_runs,
        test_control_monitor_calibration_records_nothing,
        test_control_monitor_uses_written_rate,
        test_expected_battery_rates,
        test_control_monitor_tapered_charge_not_failing,
        test_control_monitor_deep_taper_judges_stall_only,
        test_control_monitor_invalid_battery_power_not_judged,
        test_control_monitor_export_target_respects_inverter_reserve,
        test_control_monitor_slot_stops_at_freeze_window,
        test_control_monitor_calibration_seen_on_quick_poll,
    ):
        failed |= control_monitor_test(my_predbat)
        if failed:
            return failed

    return failed


def test_freeze_flags_do_not_leak_between_scenarios(my_predbat):
    """
    fetch_inverter_data() narrows the freeze capability flags for an inverter that doesn't support
    freeze and never widens them back. In production fetch_config_options() re-derives them from raw
    config every cycle, so the narrowing lasts one cycle; run_execute_test() calls
    fetch_inverter_data() directly, so without re-deriving them the narrowing would persist for the
    rest of the process and silently disable freeze in every later scenario.
    """
    print("**** Running test_freeze_flags_do_not_leak_between_scenarios ****")
    failed = False
    # These run here rather than at the end of the module: the last scenario leaves my_predbat.isCharging
    # set, and tests further down the registry (test_optimise_all_windows' charging-skew check) read it.
    # set_charge_freeze_only is a safeguard as well as a planning restriction: a charge limit above
    # the reserve can still reach execution from a plan built before the switch was turned on, and
    # the battery must not be charged from the grid when it does.
    charge_window_freeze_only = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 60, "average": 1}]
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_only_off_grid_charges",
        charge_window_best=charge_window_freeze_only,
        charge_limit_best=[10],
        set_charge_window=True,
        set_export_window=True,
        soc_kw=1,
        assert_charge_time_enable=True,
        assert_status="Charging",
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    if failed:
        return failed

    # Same plan, switch on - must behave exactly like the charge_freeze1c freeze scenario above
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_only_on_clamps_to_freeze",
        charge_window_best=charge_window_freeze_only,
        charge_limit_best=[10],
        set_charge_window=True,
        set_export_window=True,
        soc_kw=1,
        set_charge_freeze_only=True,
        assert_charge_time_enable=False,
        assert_pause_discharge=True,
        assert_status="Freeze charging",
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=10,
    )
    if failed:
        return failed

    # Turning the switch back off restores grid charging - the clamp must not be sticky
    failed |= run_execute_test(
        my_predbat,
        "charge_freeze_only_off_again_grid_charges",
        charge_window_best=charge_window_freeze_only,
        charge_limit_best=[10],
        set_charge_window=True,
        set_export_window=True,
        soc_kw=1,
        assert_charge_time_enable=True,
        assert_status="Charging",
        assert_reserve=0,
        assert_soc_target=100,
        assert_immediate_soc_target=100,
        assert_charge_start_time_minutes=-1,
        assert_charge_end_time_minutes=my_predbat.minutes_now + 60,
    )
    if failed:
        return failed

    saved = [(inverter.inv_support_charge_freeze, inverter.inv_support_discharge_freeze) for inverter in my_predbat.inverters]

    for inverter in my_predbat.inverters:
        inverter.inv_support_charge_freeze = False
        inverter.inv_support_discharge_freeze = False
    run_execute_test(my_predbat, "freeze_unsupported_inverter", set_charge_window=True, set_export_window=True)

    for inverter, (support_charge, support_discharge) in zip(my_predbat.inverters, saved):
        inverter.inv_support_charge_freeze = support_charge
        inverter.inv_support_discharge_freeze = support_discharge
    run_execute_test(my_predbat, "freeze_supported_inverter_after", set_charge_window=True, set_export_window=True)

    for name in ("set_charge_freeze", "set_export_freeze", "set_export_freeze_only", "set_charge_freeze_only"):
        expected = my_predbat.get_arg(name)
        actual = getattr(my_predbat, name)
        if actual != expected:
            print("ERROR: {} leaked from the previous scenario - is {} but config says {}".format(name, actual, expected))
            failed = True

    return failed
