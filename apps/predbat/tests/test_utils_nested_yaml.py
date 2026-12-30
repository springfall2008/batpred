# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# pylint: disable=line-too-long
# pylint: disable=consider-using-f-string

"""Tests for utils.update_nested_yaml_value - the dot-path writer shared by the web apps.yaml
batch editor (WebInterface.html_apps_post) and the chat agent's set_apps_config tool (#4768).

The function's contract, as its docstring states it: a key must already exist to be changed. It
raises KeyError when any path segment - including the final one - is not present, which is what
gives both callers their "a key must already exist" rule for free. The "[n]" segments navigate
lists by position, and a bare numeric final segment is tried as an integer key, which is how a
path like "battery.0" reaches a dict PyYAML parsed with integer keys.

These are pure-function tests: no PredBat instance and no mock Home Assistant is needed, so the
runner accepts my_predbat for registry compatibility only, exactly as test_utils_allocate.py does.
"""

from utils import update_nested_yaml_value


def _key_error(data, path):
    """Call update_nested_yaml_value and return the KeyError message, or None when it did not raise.

    The plain try/except + None-return idiom test_web.py uses for its KeyError assertions, kept
    out of pytest.raises because the suite runs on the repo's own runner, not pytest.
    """
    try:
        update_nested_yaml_value(data, path, "value")
    except KeyError as error:
        return str(error)
    return None


def test_dot_path_updates_an_existing_key():
    """
    The core contract: a nested key that exists is updated in place, and nothing else moves.
    """
    data = {"battery": {"charge_low": {"normal": 40, "peak": 60}}, "num_inverters": 1}
    update_nested_yaml_value(data, "battery.charge_low.normal", 30)
    assert data == {"battery": {"charge_low": {"normal": 30, "peak": 60}}, "num_inverters": 1}, data


def test_top_level_key_path_without_dots():
    """
    A path with no dots is a plain top-level key, the shape set_apps_config gets for "num_inverters".
    """
    data = {"num_inverters": 1, "other": {"a": 1}}
    update_nested_yaml_value(data, "num_inverters", 3)
    assert data["num_inverters"] == 3, data
    assert data["other"] == {"a": 1}, data


def test_bracket_index_updates_the_list_item():
    """
    A "[n]" final segment updates the list item at that position - the apps.yaml editor's path for
    a forecast_solar azimuth, for instance.
    """
    data = {"forecast_solar": [{"azimuth": 90}, {"azimuth": 180}]}
    update_nested_yaml_value(data, "forecast_solar[1].azimuth", 270)
    assert data["forecast_solar"][1]["azimuth"] == 270, data
    assert data["forecast_solar"][0]["azimuth"] == 90, data


def test_bracket_index_as_the_final_key():
    """
    A "[n]" segment can be the final key itself, writing the list item directly (the index branch
    of the final-key handler, not the dict one).
    """
    data = {"slots": [10, 20, 30]}
    update_nested_yaml_value(data, "slots[2]", 99)
    assert data["slots"] == [10, 20, 99], data


def test_intermediate_bracket_index_navigates_the_list():
    """
    An "[n]" segment in the middle of the path navigates through the list to the dict it holds.
    """
    data = {"forecast_solar": [{"settings": {"azimuth": 90}}, {"settings": {"azimuth": 180}}]}
    update_nested_yaml_value(data, "forecast_solar[0].settings.azimuth", 45)
    assert data["forecast_solar"][0]["settings"]["azimuth"] == 45, data
    assert data["forecast_solar"][1]["settings"]["azimuth"] == 180, data


def test_missing_intermediate_key_raises_key_error():
    """
    A key in the middle of the path that is not present raises KeyError saying so - the caller's
    "a key must already exist" rule, enforced by the writer rather than by each caller.
    """
    data = {"battery": {"charge_low": 40}}
    message = _key_error(data, "battery.missing.deep")
    assert message is not None, "a missing intermediate key should raise KeyError"
    assert "Key 'missing' not found" in message, message
    assert data == {"battery": {"charge_low": 40}}, data


def test_missing_final_key_raises_key_error():
    """
    A final key that is not present raises KeyError - including the non-numeric form, which has no
    integer-key retry behind it.
    """
    data = {"battery": {}}
    message = _key_error(data, "battery.reserve")
    assert message is not None, "a missing final key should raise KeyError"
    assert "Final key 'reserve' not found" in message, message
    assert data == {"battery": {}}, data


def test_missing_numeric_final_key_raises_key_error():
    """
    A numeric final segment is retried as an integer key, and a dict holding neither the string
    "0" nor the integer 0 still raises KeyError - the retry must not invent the key.
    """
    data = {"battery": {}}
    message = _key_error(data, "battery.0")
    assert message is not None, "a missing numeric final key should raise KeyError"
    assert "Final key '0' not found" in message, message
    assert data == {"battery": {}}, data


def test_numeric_segment_updates_an_integer_keyed_dict():
    """
    A bare numeric final segment reaches a dict PyYAML parsed with integer keys: the string form
    is not a key, the integer form is, and the writer finds it by retrying the segment as an int.
    """
    data = {"battery": {0: "off-peak", 1: "peak"}}
    update_nested_yaml_value(data, "battery.0", "changed")
    assert data["battery"][0] == "changed", data
    assert data["battery"][1] == "peak", data


def test_out_of_range_bracket_index_raises_key_error():
    """
    An "[n]" segment whose index is past the end of the list raises KeyError saying it is out of
    range - both as an intermediate segment and as the final key.
    """
    data = {"slots": [10, 20]}
    message = _key_error(data, "slots[5]")
    assert message is not None, "an out-of-range final index should raise KeyError"
    assert "out of range" in message, message
    message = _key_error(data, "slots[5].name")
    assert message is not None, "an out-of-range intermediate index should raise KeyError"
    assert "out of range" in message, message
    assert data == {"slots": [10, 20]}, data


def test_bracket_index_on_a_non_list_raises_key_error():
    """
    An "[n]" segment applied to something that is not a list raises the same out-of-range KeyError
    rather than a TypeError from the subscript.
    """
    data = {"battery": {"charge_low": 40}}
    message = _key_error(data, "battery.charge_low[0]")
    assert message is not None, "an index into a non-list should raise KeyError"
    assert "out of range" in message, message
    assert data == {"battery": {"charge_low": 40}}, data


def run_update_nested_yaml_tests(my_predbat):
    """
    Run the update_nested_yaml_value tests.

    my_predbat is accepted for registry compatibility but unused - these tests need no PredBat
    instance and no mock Home Assistant.

    Returns:
    - bool: True if any test failed
    """
    print("**** Running update_nested_yaml_value tests ****\n")
    failed = False
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
                print("Test {}: PASSED".format(name))
            except AssertionError as error:
                print("ERROR: Test {} FAILED: {}".format(name, error))
                failed = True
    return failed
