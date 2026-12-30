# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


def first_future_option(my_predbat, item):
    """
    Pick the first selectable time option from a manual dropdown, preferring a non-today day label

    A today label can parse as a past slot at day boundaries, so one is only used as a fallback.
    """
    today_label = my_predbat.now_utc.strftime("%a")
    fallback = None
    for option in item.get("options", []):
        if not option or option == "off" or option.startswith("+") or option.startswith("["):
            continue
        if not option.startswith(today_label + " "):
            return option
        if fallback is None:
            fallback = option
    return fallback


def test_off_option_first(my_predbat):
    """
    Test that off is the first option in each manual override dropdown (#5105)

    The dropdowns are up to 48 hours long, so off at the end of the list means scrolling
    through every slot just to cancel the overrides.
    """
    failed = 0
    print("Test manual dropdown off option ordering")

    # One config item per dropdown builder: manual_times(), manual_rates() and api_select_update()
    for config_item, select in (("manual_charge", my_predbat.manual_select), ("manual_import_rates", my_predbat.manual_select), ("manual_api", my_predbat.api_select)):
        select(config_item, "off")
        options = my_predbat.config_index.get(config_item, {}).get("options", [])
        if not options:
            print(f"ERROR: T9 No options found for {config_item}")
            failed = 1
        elif options[0] != "off":
            print(f"ERROR: T10 Expected off to be the first option of {config_item}, got {options[0]} from {options[:3]}")
            failed = 1
        elif options.count("off") != 1:
            print(f"ERROR: T11 Expected exactly one off option in {config_item}, got {options.count('off')}")
            failed = 1

    # Off stays first once a slot is selected, and still cancels the selection
    charge_item = my_predbat.config_index.get("manual_charge")
    future_time = first_future_option(my_predbat, charge_item)
    if not future_time:
        print("ERROR: T12 No future time options found for manual_charge")
        return 1

    my_predbat.manual_select("manual_charge", future_time)
    options = charge_item.get("options", [])
    if options[0] != "off":
        print(f"ERROR: T13 Expected off to remain the first option after selecting {future_time}, got {options[0]}")
        failed = 1
    if "[" + future_time + "]" not in options:
        print(f"ERROR: T14 Expected {future_time} to be marked as selected in the options, got {options[:3]}")
        failed = 1

    my_predbat.manual_select("manual_charge", "off")
    charge_value = charge_item.get("value", "")
    if charge_value != "off":
        print(f"ERROR: T15 Expected off to clear the manual_charge selection, got {charge_value}")
        failed = 1

    # Clean up
    my_predbat.manual_select("manual_import_rates", "off")
    my_predbat.api_select("manual_api", "off")

    return failed


def test_manual_select_requests_replan(my_predbat):
    """
    A stored override requests a re-plan from manual_select() itself, so no caller can forget to (#6597).
    Selections it ignores (unknown item, empty value, the "+" current-value line) must not re-plan.
    """
    failed = 0
    item = my_predbat.config_index.get("manual_charge")
    future_time = first_future_option(my_predbat, item) if item else None
    if not future_time:
        print("ERROR: R1 No future time option found for manual_charge")
        return 1

    cases = [
        ("manual_charge", future_time, True),
        ("manual_charge", "[" + future_time + "]", True),
        ("manual_soc_max", future_time + "=80", True),
        ("manual_soc_max", "[" + future_time + "=80]", True),
        ("manual_charge", "off", True),
        ("no_such_item", future_time, False),
        ("manual_charge", "", False),
        ("manual_charge", "+" + future_time, False),
    ]
    for config_item, value, expect_replan in cases:
        my_predbat.update_pending = False
        my_predbat.plan_valid = True
        my_predbat.manual_select(config_item, value)
        replan = my_predbat.update_pending and not my_predbat.plan_valid
        if replan != expect_replan:
            print(f"ERROR: R2 manual_select({config_item!r}, {value!r}) re-plan expected {expect_replan}, got update_pending={my_predbat.update_pending} plan_valid={my_predbat.plan_valid}")
            failed = 1

    my_predbat.manual_select("manual_charge", "off")
    my_predbat.manual_select("manual_soc_max", "off")
    return failed


def run_test_manual_select(my_predbat):
    """
    Test manual select dropdowns for force charge, export, demand
    Tests for bugs:
    1. Same time period can be selected for multiple conflicting states
    2. Same time period can be selected multiple times for the same state
    3. Past time periods are not removed from summary line
    """
    failed = 0
    print("Test manual select dropdowns")

    # Reset all manual selects
    my_predbat.manual_select("manual_charge", "off")
    my_predbat.manual_select("manual_export", "off")
    my_predbat.manual_select("manual_demand", "off")

    # Get a future time from the dropdown options
    charge_item = my_predbat.config_index.get("manual_charge")
    if not charge_item or not charge_item.get("options"):
        print("ERROR: T1 No options found for manual_charge")
        return 1

    # Find first selectable option, preferring a non-today day label to avoid past-slot parsing at day boundaries
    future_time_label = first_future_option(my_predbat, charge_item)

    if not future_time_label:
        print("ERROR: T2 No future time options found")
        return 1

    future_time = future_time_label
    print(f"Using test time: {future_time_label}")

    # Test 1: Select a time for force charge
    my_predbat.manual_select("manual_charge", future_time)
    charge_value = my_predbat.config_index.get("manual_charge").get("value", "")
    if future_time not in charge_value:
        print(f"ERROR: T3 Expected {future_time} in manual_charge value, got {charge_value}")
        failed = 1

    # Test 2: Select same time for force export - should remove it from force charge
    my_predbat.manual_select("manual_export", future_time)
    export_value = my_predbat.config_index.get("manual_export").get("value", "")
    charge_value_after = my_predbat.config_index.get("manual_charge").get("value", "")

    if future_time not in export_value:
        print(f"ERROR: T4 Expected {future_time} in manual_export value, got {export_value}")
        failed = 1

    # The time should be removed from manual_charge after being selected in manual_export
    if future_time in charge_value_after and charge_value_after != "off":
        print(f"ERROR: T5 Expected {future_time} to be removed from manual_charge, but got {charge_value_after}")
        failed = 1

    # Test 3: Try to select the same time again for export (should not create duplicates)
    my_predbat.manual_select("manual_export", future_time)
    export_value_after = my_predbat.config_index.get("manual_export").get("value", "")

    # Count occurrences of the time in the value (should only appear once)
    time_count = export_value_after.count(future_time)
    if time_count > 1:
        print(f"ERROR: T6 Expected {future_time} to appear once in manual_export, but appeared {time_count} times: {export_value_after}")
        failed = 1

    # Test 4: Select same time for demand - should remove from export
    my_predbat.manual_select("manual_demand", future_time)
    demand_value = my_predbat.config_index.get("manual_demand").get("value", "")
    export_value_after2 = my_predbat.config_index.get("manual_export").get("value", "")

    if future_time not in demand_value:
        print(f"ERROR: T7 Expected {future_time} in manual_demand value, got {demand_value}")
        failed = 1

    if future_time in export_value_after2 and export_value_after2 != "off":
        print(f"ERROR: T8 Expected {future_time} to be removed from manual_export, but got {export_value_after2}")
        failed = 1

    # Clean up
    my_predbat.manual_select("manual_charge", "off")
    my_predbat.manual_select("manual_export", "off")
    my_predbat.manual_select("manual_demand", "off")

    failed |= test_off_option_first(my_predbat)
    failed |= test_manual_select_requests_replan(my_predbat)

    if failed:
        print("Manual select tests FAILED")
    else:
        print("Manual select tests PASSED")

    return failed
