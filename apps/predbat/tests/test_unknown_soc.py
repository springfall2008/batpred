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
charge. update_status() now keeps the last reading, and fetch_inverter_data() fails the run when there is no last reading.
"""

from inverter import Inverter
from tests.test_execute import ActiveTestInverter


def test_unknown_soc(my_predbat):
    """fetch_inverter_data() refuses a run while the SoC has no number and no last reading, and update_status() keeps the last reading."""
    print("**** test_unknown_soc ****")
    failed = False
    ha = my_predbat.ha_interface
    entities = ("sensor.test_soc", "sensor.test_soc_2")
    saved = (my_predbat.inverters, my_predbat.args.get("num_inverters"), my_predbat.args.get("soc_percent"), my_predbat.args.get("soc_kw"), {entity: ha.dummy_items.get(entity) for entity in entities})

    def check(name, expected):
        nonlocal failed
        result = my_predbat.fetch_inverter_data()
        if bool(result) != expected:
            print("ERROR: {} should give fetch_inverter_data() {}, got {}".format(name, expected, result))
            failed = True

    def unread_inverter(id):
        """An inverter that has not read a SoC yet, and reads 5 kWh when it updates."""
        inverter = ActiveTestInverter(id, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)
        inverter.soc_kw = None
        inverter.update_status = lambda minutes_now, quiet=False: setattr(inverter, "soc_kw", 5)
        return inverter

    def set_state(entity, state):
        if state is None:
            ha.dummy_items.pop(entity, None)
        else:
            ha.dummy_items[entity] = state

    try:
        my_predbat.args["num_inverters"] = 1
        # None is an entity with no state in the cache; a missing key from dummy_items is the same
        for key in ("soc_percent", "soc_kw"):
            my_predbat.args.pop("soc_percent", None)
            my_predbat.args.pop("soc_kw", None)
            my_predbat.args[key] = "sensor.test_soc"
            for state, expected in (("unknown", False), ("unavailable", False), (None, False), ("50", True), (50, True), (0, True)):
                set_state("sensor.test_soc", state)
                # No inverters yet (Predbat has just started), and an inverter with no reading, have nothing to keep
                my_predbat.inverters = []
                check("{} {!r} with no inverters".format(key, state), expected)
                my_predbat.inverters = [unread_inverter(0)]
                check("{} {!r} with no last reading".format(key, state), expected)
                # An inverter with a last reading keeps it, so the run goes ahead
                my_predbat.inverters = [ActiveTestInverter(0, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)]
                check("{} {!r} with a last reading".format(key, state), True)

        # A per-inverter list: one unreadable SoC with nothing to keep fails the run
        my_predbat.args.pop("soc_percent", None)
        my_predbat.args["soc_kw"] = list(entities)
        my_predbat.args["num_inverters"] = 2
        for states, expected in ((("unknown", "50"), False), (("50", "unknown"), False), (("50", "40"), True)):
            for entity, state in zip(entities, states):
                set_state(entity, state)
            my_predbat.inverters = [unread_inverter(i) for i in range(2)]
            check("soc_kw list {}".format(states), expected)

        # One entity string for two inverters is a valid setup (index 1 reads the same entity), so it must still run
        my_predbat.args["soc_kw"] = "sensor.test_soc"
        ha.dummy_items["sensor.test_soc"] = "50"
        my_predbat.inverters = [unread_inverter(i) for i in range(2)]
        check("one SoC entity shared by two inverters", True)

        # Inverter.update_status() keeps the last reading while the SoC has no number, and takes the next number
        my_predbat.args["num_inverters"] = 1
        inv = Inverter(my_predbat, 0, quiet=True)
        for state, expected in (("5", 5.0), ("unknown", 5.0), ("unavailable", 5.0), (None, 5.0), ("3", 3.0)):
            set_state("sensor.test_soc", state)
            inv.update_status(my_predbat.minutes_now, quiet=True)
            if inv.soc_kw != expected * inv.battery_scaling:
                print("ERROR: update_status() with soc_kw {!r} should give soc_kw {}, got {}".format(state, expected * inv.battery_scaling, inv.soc_kw))
                failed = True
    finally:
        my_predbat.inverters, num_inverters, soc_percent, soc_kw, soc_states = saved
        for key, value in (("num_inverters", num_inverters), ("soc_percent", soc_percent), ("soc_kw", soc_kw)):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
        for entity, state in soc_states.items():
            set_state(entity, state)
    return failed
