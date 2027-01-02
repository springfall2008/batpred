# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

from unittest.mock import patch


def test_republish_dashboard(my_predbat):
    """
    A Home Assistant restart drops every state Predbat posted. republish_dashboard(), run on the
    15 second tick after the web socket reconnects, must post every dashboard item again with its
    last value, including those a component publishes on a slow cycle such as the ML load forecast.
    """
    print("**** Running republish_dashboard tests ****")
    failed = False
    ha = my_predbat.ha_interface
    entity = "sensor.{}_load_ml_forecast".format(my_predbat.prefix)
    app_entity = "switch.{}_republish_test".format(my_predbat.prefix)

    my_predbat.dashboard_item(entity, state="active", attributes={"results": {"2026-12-03T17:00:00+0000": 0.5}, "friendly_name": "ML Load Forecast"})
    my_predbat.dashboard_item(app_entity, state="on", attributes={"friendly_name": "Republish test"}, app="test")

    # Home Assistant restarts and forgets both
    ha.dummy_items.pop(entity, None)
    ha.dummy_items.pop(app_entity, None)

    # The flag the web socket sets on reconnect is consumed by the next 15 second tick, once
    my_predbat.update_pending = False
    my_predbat.republish_pending = True
    quiet = ["check_entity_refresh", "validate_config_check_retry", "dynamic_load_car_poll", "car_charging_now_poll", "octopus_cap_poll", "quick_inverter_data_update"]
    with patch.object(ha, "websocket_active", True, create=True):
        with patch.multiple(my_predbat, **{name: lambda *args, **kwargs: None for name in quiet}):
            # While the reconnect's state re-read is still owed (Home Assistant has not finished starting), nothing is posted
            ha.states_refresh_pending = True
            with patch.object(ha, "refresh_states_after_reconnect", return_value=False, create=True):
                my_predbat.update_time_loop(None)
            if not my_predbat.republish_pending or ha.get_state(entity) is not None:
                print("ERROR: dashboard republished while the state re-read was still owed")
                failed = True
            ha.states_refresh_pending = False

            my_predbat.update_time_loop(None)
            if my_predbat.republish_pending:
                print("ERROR: republish_pending still set after update_time_loop")
                failed = True
            if ha.get_state(entity) != "active":
                print("ERROR: {} state is {} after republish, expected active".format(entity, ha.get_state(entity)))
                failed = True
            if ha.get_state(entity, attribute="results") != {"2026-12-03T17:00:00+0000": 0.5}:
                print("ERROR: {} results attribute not republished: {}".format(entity, ha.get_state(entity, attribute="results")))
                failed = True
            if ha.get_state(app_entity) != "on":
                print("ERROR: {} state is {} after republish, expected on".format(app_entity, ha.get_state(app_entity)))
                failed = True

            # The next tick has no reconnect behind it, so it posts nothing
            ha.dummy_items.pop(entity, None)
            my_predbat.update_time_loop(None)
            if ha.get_state(entity) is not None:
                print("ERROR: {} posted again on a tick with no reconnect".format(entity))
                failed = True

    my_predbat.dashboard_values.pop(entity, None)
    my_predbat.dashboard_values.pop(app_entity, None)
    my_predbat.dashboard_index_app.pop(app_entity, None)
    if entity in my_predbat.dashboard_index:
        my_predbat.dashboard_index.remove(entity)
    return failed
