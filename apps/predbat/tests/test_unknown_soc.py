# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
An unreadable battery SoC must not be planned from as 0%.

Right after Home Assistant restarts, an inverter integration's SoC sensor can read unknown for a few seconds while the web socket
reconnect has already forced a plan. Inverter.update_status() turned that into 0%, so the plan saw an empty battery and forced a
charge. fetch_inverter_data() now fails the run instead, and the next run reads the real SoC.
"""

from tests.test_execute import ActiveTestInverter


def test_unknown_soc(my_predbat):
    """fetch_inverter_data() refuses a run while the SoC reads unknown, unavailable or is missing, and accepts a number."""
    print("**** test_unknown_soc ****")
    failed = False
    ha = my_predbat.ha_interface
    saved = (my_predbat.inverters, my_predbat.args.get("num_inverters"), my_predbat.args.get("soc_percent"), my_predbat.args.get("soc_kw"), ha.dummy_items.get("sensor.test_soc"))
    try:
        my_predbat.inverters = [ActiveTestInverter(0, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)]
        my_predbat.args["num_inverters"] = 1
        # None is an entity with no state in the cache; a missing key from dummy_items is the same
        for key in ("soc_percent", "soc_kw"):
            my_predbat.args.pop("soc_percent", None)
            my_predbat.args.pop("soc_kw", None)
            my_predbat.args[key] = "sensor.test_soc"
            for state, expected in (("unknown", False), ("unavailable", False), (None, False), ("50", True), (50, True), (0, True)):
                if state is None:
                    ha.dummy_items.pop("sensor.test_soc", None)
                else:
                    ha.dummy_items["sensor.test_soc"] = state
                result = my_predbat.fetch_inverter_data()
                if bool(result) != expected:
                    print("ERROR: {} {!r} should give fetch_inverter_data() {}, got {}".format(key, state, expected, result))
                    failed = True
        # One entity string for two inverters is a valid setup (index 1 reads the same entity), so it must still run
        my_predbat.inverters = [ActiveTestInverter(i, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc) for i in range(2)]
        my_predbat.args["num_inverters"] = 2
        ha.dummy_items["sensor.test_soc"] = "50"
        if not my_predbat.fetch_inverter_data():
            print("ERROR: one SoC entity shared by two inverters should still give fetch_inverter_data() True")
            failed = True
    finally:
        my_predbat.inverters, num_inverters, soc_percent, soc_kw, soc_state = saved
        for key, value in (("num_inverters", num_inverters), ("soc_percent", soc_percent), ("soc_kw", soc_kw)):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        if soc_state is None:
            ha.dummy_items.pop("sensor.test_soc", None)
        else:
            ha.dummy_items["sensor.test_soc"] = soc_state
    return failed
