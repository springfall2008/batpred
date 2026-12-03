# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long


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

    my_predbat.republish_dashboard()
    if ha.get_state(entity) != "active":
        print("ERROR: {} state is {} after republish, expected active".format(entity, ha.get_state(entity)))
        failed = True
    if ha.get_state(entity, attribute="results") != {"2026-12-03T17:00:00+0000": 0.5}:
        print("ERROR: {} results attribute not republished: {}".format(entity, ha.get_state(entity, attribute="results")))
        failed = True
    if ha.get_state(app_entity) != "on":
        print("ERROR: {} state is {} after republish, expected on".format(app_entity, ha.get_state(app_entity)))
        failed = True

    my_predbat.dashboard_values.pop(entity, None)
    my_predbat.dashboard_values.pop(app_entity, None)
    my_predbat.dashboard_index_app.pop(app_entity, None)
    if entity in my_predbat.dashboard_index:
        my_predbat.dashboard_index.remove(entity)
    return failed
