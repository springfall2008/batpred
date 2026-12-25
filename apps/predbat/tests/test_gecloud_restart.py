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
Tests for restarting GE Cloud from the state it saved (#6924): the device list, device info, last status and HTTP 429 hold.

The real GECloudDirect runs against the fake GE Cloud on a simulated clock. Each "restart" builds a new Predbat and a new
component that share only the storage, so nothing else - not even Home Assistant's states - carries over.
"""

import copy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from gecloud import DEVICE_REFRESH_SECONDS, RATE_LIMIT_COOLDOWN_SECONDS, RATE_LIMIT_INITIAL_SECONDS
from mock_base import CoordinatorHarness
from tests.gecloud_budget_harness import TEMPLATE_INVERTER_ARGS, HarnessGECloud
from tests.gecloud_fake_cloud import HARNESS_SERIAL, FakeGECloud
from tests.component_sim_harness import MemoryStorage, no_sleep
from tests.test_infra import run_async

SERIAL = HARNESS_SERIAL.lower()
SOC_ENTITY = "sensor.predbat_gecloud_{}_battery_percent".format(SERIAL)
TIME_ENTITY = "sensor.predbat_gecloud_{}_time".format(SERIAL)
ALLOWANCE_USED = "You've used today's fair usage allowance of 333 calls on your personal API keys. It resets at midnight UK time."
BURST = "Too Many Attempts."
START = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


class Site:
    """One GE Cloud site across several Predbat restarts: the fake cloud, the clock and the storage are what lasts."""

    def __init__(self):
        """A site with one inverter at 63%, nothing saved yet."""
        self.now = START
        self.storage = MemoryStorage()
        self.fake = FakeGECloud(battery_kwh=9.5, rate_w=3600, clock=lambda: self.now)
        self.fake.soc_percent = 63.0
        self.my_predbat = None
        self.gecloud = None
        self.statuses = []

    def start(self, minutes=0, api_key="key-one", **settings):
        """Start a new Predbat and GE Cloud component minutes later, and return whether its first run() succeeded."""
        # Imported here: unit_test imports this module, so a module level import would be circular
        from unit_test import create_predbat

        self.now += timedelta(minutes=minutes)
        my_predbat = create_predbat()
        for arg in TEMPLATE_INVERTER_ARGS + ["inverter_type"]:
            my_predbat.args.pop(arg, None)
        my_predbat.args_from_apps_yaml = copy.deepcopy(my_predbat.args)
        self.statuses = []
        my_predbat.record_status = lambda message, *args, **kwargs: self.statuses.append(message)
        coordinator_harness = CoordinatorHarness(my_predbat)
        arguments = {"ge_cloud_direct": True, "automatic": True}
        arguments.update(settings)
        self.gecloud = HarnessGECloud(my_predbat, api_key=api_key, **arguments)
        self.gecloud.component_name = "gecloud"
        self.gecloud.test_storage = self.storage
        coordinator_harness.register("gecloud", self.gecloud)
        self.my_predbat = my_predbat
        return self.run(0, first=True)

    def run(self, seconds, first=False, minutes=0):
        """One run() of the component, minutes later, keeping only the calls it made."""
        self.now += timedelta(minutes=minutes)
        self.gecloud.sim_now = self.now
        self.fake.calls.clear()
        with patch("aiohttp.ClientSession", self.fake.session_factory()), patch("asyncio.sleep", no_sleep):
            return run_async(self.gecloud.run(seconds, first))

    def categories(self):
        """The categories of the calls the last run() made, without repeats."""
        return {call.category for call in self.fake.calls}

    def saved(self, filename):
        """What is in storage under filename, or None."""
        return self.storage.data.get(("gecloud", filename))


def _expect(condition, message):
    """Print a failure message and return True when the condition does not hold."""
    if not condition:
        print("ERROR: {}".format(message))
        return True
    return False


def test_restart_uses_saved_devices():
    """A restart a few minutes later reads neither the device list nor the device info, and is configured the same."""
    failed = False
    site = Site()
    failed |= _expect(site.start(), "the cold start should succeed")
    failed |= _expect({"device_list", "evc", "device_info"} <= site.categories(), "a cold start should read the devices, made {}".format(site.categories()))
    args = {key: site.my_predbat.args.get(key) for key in TEMPLATE_INVERTER_ARGS + ["inverter_type", "num_inverters"]}
    cold_calls = len(site.fake.calls)

    failed |= _expect(site.start(minutes=3), "the restart should succeed")
    print("Cold start {} calls, restart {}".format(cold_calls, len(site.fake.calls)))
    repeated = {"device_list", "evc", "device_info", "site", "account"} & site.categories()
    failed |= _expect(not repeated, "the restart read {} again".format(repeated))
    failed |= _expect({"status", "meter", "register_read"} <= site.categories(), "the restart should still read live data and the control registers, made {}".format(site.categories()))
    restarted = {key: site.my_predbat.args.get(key) for key in args}
    failed |= _expect(restarted == args and args["inverter_type"] == ["GEC"], "the restart configured {} rather than {}".format(restarted, args))
    # Device info is still fetched once it is a day old
    failed |= _expect(site.start(minutes=24 * 60) and "device_info" in site.categories(), "day-old device info should be fetched at start-up, made {}".format(site.categories()))
    return failed


def test_restart_during_allowance_hold():
    """Restarting hours into an allowance hold configures the inverter with the last battery reading, and makes no call until it ends."""
    failed = False
    site = Site()
    site.start()
    site.fake.refusal = ALLOWANCE_USED
    site.run(300, minutes=5)
    until = site.gecloud.rate_limit_until
    failed |= _expect(until is not None and site.saved("rate_limit"), "the refusal should start a hold and save it")

    failed |= _expect(site.start(minutes=5 * 60), "a start during the hold should succeed from the saved state")
    failed |= _expect(not site.fake.calls, "a start during the hold made {} calls".format(len(site.fake.calls)))
    failed |= _expect(site.gecloud.rate_limit_until == until and site.gecloud.rate_limit_allowance, "the hold should still end at {}, got {}".format(until, site.gecloud.rate_limit_until))
    failed |= _expect(site.my_predbat.args.get("inverter_type") == ["GEC"], "the inverter should be configured, inverter_type is {}".format(site.my_predbat.args.get("inverter_type")))
    failed |= _expect(site.my_predbat.args.get("soc_percent") == [SOC_ENTITY], "soc_percent is {}".format(site.my_predbat.args.get("soc_percent")))
    soc = site.my_predbat.get_arg("soc_percent", default=0.0, index=0)
    failed |= _expect(float(soc) == 63.0, "the last battery reading should be published, not 0%, got {}".format(soc))
    # Carried forward over the hold as it would be without the restart, or the clock skew check restarts Predbat again
    published = datetime.fromisoformat(site.my_predbat.get_state_wrapper(TIME_ENTITY).replace("Z", "+00:00"))
    failed |= _expect(abs(site.now - published) <= timedelta(minutes=5), "the inverter time was published as {} at {}".format(published, site.now))
    failed |= _expect(any("daily API allowance is used up" in status for status in site.statuses), "the hold should be reported again, got {}".format(site.statuses))
    # Nothing was read or repaired, so nothing may be marked as done
    failed |= _expect(site.gecloud.default_options_stamp is None and site.gecloud.control_reread_reason, "the start-up register work should still be due after the hold")

    site.run(600, minutes=10)
    failed |= _expect(not site.fake.calls, "a later cycle in the hold made {} calls".format(len(site.fake.calls)))

    # After the hold everything the start could not read is read at once, not up to 12 hours later
    site.fake.refusal = None
    site.now = until
    failed |= _expect(site.run(660), "the first run after the hold should succeed")
    failed |= _expect({"status", "register_read"} <= site.categories(), "the first run after the hold should read the status and control registers, made {}".format(site.categories()))
    failed |= _expect(site.gecloud.rate_limit_until is None and not site.saved("rate_limit"), "the saved hold should be cleared once GivEnergy answers, storage has {}".format(site.saved("rate_limit")))
    return failed


def test_refused_with_nothing_saved():
    """With no saved state a refused start fails as it always did, but the hold it started is kept for the next one."""
    failed = False
    site = Site()
    site.fake.refusal = ALLOWANCE_USED
    failed |= _expect(not site.start(), "a refused start with nothing saved should fail")
    failed |= _expect("inverter_type" not in site.my_predbat.args, "nothing should be configured, inverter_type is {}".format(site.my_predbat.args.get("inverter_type")))
    failed |= _expect(not site.saved("devices"), "a refused device list must not be saved, got {}".format(site.saved("devices")))
    failed |= _expect(not site.start(minutes=10) and not site.fake.calls, "a restart in the hold should make no call, made {}".format(len(site.fake.calls)))
    return failed


def test_refused_with_no_current_reading():
    """A fresh refusal with only an old battery reading saved does not start: Predbat would plan from it, or from 0%."""
    failed = False
    site = Site()
    site.start()
    site.fake.refusal = BURST
    failed |= _expect(not site.start(minutes=3 * 60), "a start with a 3-hour-old reading and no hold to explain it should fail")
    failed |= _expect("inverter_type" not in site.my_predbat.args, "nothing should be configured without a reading")
    # The list itself is not in doubt, so the retry uses it once GivEnergy answers
    site.fake.refusal = None
    failed |= _expect(site.run(120, first=True, minutes=2) and "device_list" not in site.categories(), "the retry should start from the saved list, made {}".format(site.categories()))

    # A reading a few minutes old is what a Predbat left running would be planning from
    site.fake.refusal = BURST
    failed |= _expect(site.start(minutes=3), "a start refused 3 minutes after the last reading should succeed")
    failed |= _expect(site.my_predbat.args.get("inverter_type") == ["GEC"], "the inverter should be configured from the recent reading")
    return failed


def test_changed_key_ignores_saved_state():
    """A changed API key starts from neither the old account's devices nor its hold, and the key itself is not stored."""
    failed = False
    site = Site()
    site.start()
    site.fake.refusal = ALLOWANCE_USED
    site.run(300, minutes=5)
    site.fake.refusal = None
    failed |= _expect("key-one" not in str(site.storage.data), "the API key must not be written to storage")
    failed |= _expect(site.start(minutes=1, api_key="key-two"), "a start with a new key should call GivEnergy and succeed")
    failed |= _expect({"device_list", "evc", "device_info"} <= site.categories(), "a new key should read the devices, made {}".format(site.categories()))
    failed |= _expect(site.start(minutes=1, api_key="key-two") and "device_list" not in site.categories(), "the new key's own list should then be used")
    return failed


def test_partner_token_fingerprints():
    """A partner connection is recognised by the token version it started with or a refreshed one, but not by another's."""
    failed = False
    site = Site()
    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    oauth = {"api_key": "token-a", "auth_method": "oauth", "token_expires_at": expires}
    site.start(token_hash="version-1", **oauth)
    site.gecloud.token_hash = "version-2"
    site.run(300, minutes=5)
    for version, known in (("version-1", True), ("version-2", True), ("version-9", False)):
        storage = copy.deepcopy(site.storage)
        failed |= _expect(site.start(minutes=1, token_hash=version, **oauth), "a start with token {} should succeed".format(version))
        failed |= _expect(("device_list" not in site.categories()) == known, "token {} should {}use the saved list, made {}".format(version, "" if known else "not ", site.categories()))
        site.storage = storage
    return failed


def test_out_of_date_list_is_corrected():
    """A saved list missing an inverter is used to start, then corrected by the device check, which is not put off by restarts."""
    failed = False
    site = Site()
    site.start()
    added = copy.deepcopy(site.fake.device_data())
    added["inverter"]["serial"] = "SA0000H002"
    single = site.fake.device_data
    answered = site.fake.respond
    site.fake.respond = lambda endpoint, params, body: (200, [single(), added]) if endpoint == "communication-device" else answered(endpoint, params, body)

    failed |= _expect(site.start(minutes=10) and site.gecloud.device_list == [SERIAL], "the restart should use the saved list, got {}".format(site.gecloud.device_list))
    site.run(60, minutes=1)
    failed |= _expect(site.gecloud.device_list == [SERIAL], "a list 11 minutes old should not be re-read yet, got {}".format(site.gecloud.device_list))
    # Started again once the list is as old as the device check allows: checked straight away, not 6 hours from now
    failed |= _expect(site.start(minutes=DEVICE_REFRESH_SECONDS // 60) and site.gecloud.device_list == [SERIAL], "an old list should still be used to start, got {}".format(site.gecloud.device_list))
    site.run(60, minutes=1)
    failed |= _expect(site.gecloud.device_list == [SERIAL, "sa0000h002"], "the device check should add the new inverter, got {}".format(site.gecloud.device_list))
    failed |= _expect(site.saved("devices")["devices"]["battery"] == [SERIAL, "sa0000h002"], "the corrected list should be saved")
    return failed


def test_wrong_saved_list_is_dropped():
    """A saved list GivEnergy no longer recognises, or a check that finds no batteries, is not started from again."""
    failed = False
    # The inverter was replaced: its status is not found, so the next attempt reads the list as a cold start does
    site = Site()
    site.start()
    site.fake.error_status = 404
    failed |= _expect(not site.start(minutes=60), "a start with no status for the saved inverter should fail")
    failed |= _expect(not site.saved("devices"), "the saved list should be dropped, got {}".format(site.saved("devices")))
    site.fake.error_status = None
    failed |= _expect(site.run(120, first=True, minutes=2) and "device_list" in site.categories(), "the retry should read the device list, made {}".format(site.categories()))

    # A rejected key fails the start as before, even with a recent reading saved
    site.fake.error_status = 401
    failed |= _expect(not site.start(minutes=2), "a start with the key rejected should fail")

    # The device check's warning says to restart if the batteries really have gone, so that restart must read the list
    site = Site()
    site.start()
    answered = site.fake.respond
    site.fake.respond = lambda endpoint, params, body: (200, []) if endpoint == "communication-device" else answered(endpoint, params, body)
    site.run(DEVICE_REFRESH_SECONDS, minutes=10)
    failed |= _expect(site.gecloud.device_list == [SERIAL] and not site.saved("devices"), "a check finding no batteries should keep polling but forget the saved list, got {}".format(site.saved("devices")))
    failed |= _expect(not site.start(minutes=1) and "device_list" in site.categories(), "the restart should read the device list, made {}".format(site.categories()))
    return failed


def test_burst_hold_backoff_kept():
    """A burst hold's back-off carries on through a restart for as long as it would without one, then starts afresh."""
    failed = False
    for wait_seconds, expected in ((0, RATE_LIMIT_INITIAL_SECONDS * 4), (RATE_LIMIT_COOLDOWN_SECONDS, RATE_LIMIT_INITIAL_SECONDS)):
        site = Site()
        site.fake.refusal = BURST
        site.start()
        site.now = site.gecloud.rate_limit_until
        site.run(120, first=True)
        failed |= _expect(site.gecloud.rate_limit_seconds == RATE_LIMIT_INITIAL_SECONDS * 2, "the second refusal should double the hold, got {}s".format(site.gecloud.rate_limit_seconds))
        site.now = site.gecloud.rate_limit_until + timedelta(seconds=wait_seconds)
        site.start()
        failed |= _expect(site.fake.calls, "a hold that is over should not stop the start-up calls")
        failed |= _expect(site.gecloud.rate_limit_seconds == expected, "a refusal {}s after the hold should hold for {}s, got {}s".format(wait_seconds, expected, site.gecloud.rate_limit_seconds))
    return failed


def test_unusable_saved_state():
    """Damaged saved files, or a hold no refusal could have asked for, are ignored rather than stopping the start."""
    failed = False
    site = Site()
    site.start()
    good = copy.deepcopy(site.storage.data)
    credentials = site.saved("devices")["credentials"]
    far = (site.now + timedelta(days=30)).isoformat()
    damaged = {
        "devices": [["x"], {"credentials": credentials}, dict(site.saved("devices"), devices={"battery": SERIAL}), dict(site.saved("devices"), read_at="yesterday"), dict(site.saved("devices"), credentials="x")],
        "status": [["x"], {"credentials": credentials, "devices": {SERIAL: {"status": "Normal"}}}, {"credentials": credentials, "devices": [SERIAL]}],
        "rate_limit": [["x"], {"credentials": credentials, "until": "later", "since": 5}, {"credentials": credentials, "until": far, "since": site.now.isoformat(), "seconds": 60}],
    }
    for filename, versions in damaged.items():
        for data in versions:
            site.storage.data = copy.deepcopy(good)
            site.storage.data[("gecloud", filename)] = data
            failed |= _expect(site.start(minutes=1) and site.gecloud.device_list == [SERIAL], "a start with {} saved as {} should succeed".format(filename, data))
            failed |= _expect(filename != "devices" or "device_list" in site.categories(), "a damaged device list should be read again, saved as {}".format(data))
    return failed


def test_evc_only_restart():
    """An EV charger only site starts from its saved charger list during a hold, with the charger's name but not its old status."""
    failed = False
    site = Site()
    charger = {"uuid": "evc-1", "alias": "Drive", "serial_number": "EVC0001", "status": "Charging", "type": "GivEVC", "online": True, "went_offline_at": None}
    settings = {"ge_cloud_direct": False, "evc_direct": True, "automatic": False, "automatic_evc": True}
    handle = site.fake.handle

    def with_charger(method, url, body):
        """Answer the EV charger endpoints, which the fake does not model, and pass everything else on."""
        if "/ev-charger" not in url or site.fake.refusal is not None:
            return handle(method, url, body)
        return 200, {"data": charger if url.endswith("/evc-1") else [charger] if url.endswith("/ev-charger") else []}

    site.fake.handle = with_charger
    failed |= _expect(site.start(**settings), "the charger only cold start should succeed")
    site.fake.refusal = ALLOWANCE_USED
    # The fake's own handler does not know the charger endpoints, so refuse them here
    site.fake.handle = lambda method, url, body: (429, {"message": ALLOWANCE_USED})
    site.run(300, minutes=5)

    def unexpected(method, url, body):
        """No call may be made during the hold."""
        raise AssertionError("call to {} during the hold".format(url))

    site.fake.handle = unexpected
    failed |= _expect(site.start(minutes=60, **settings), "a charger only start during the hold should succeed")
    failed |= _expect(site.gecloud.evc_device.get("evc-1", {}).get("serial_number") == "EVC0001", "the charger's serial should be restored, got {}".format(site.gecloud.evc_device))
    failed |= _expect("status" not in site.gecloud.evc_device.get("evc-1", {}), "the charger's old status must not be restored, got {}".format(site.gecloud.evc_device))
    failed |= _expect("evc0001" in str(site.my_predbat.args.get("car_charging_energy")), "the charger should be wired into the car plan, got {}".format(site.my_predbat.args.get("car_charging_energy")))
    failed |= _expect(site.my_predbat.get_state_wrapper("sensor.predbat_gecloud_unknown_evc_power_active_import") is None, "no entity may be published for a charger with no serial")

    # Monitoring the inverters since: the saved list has none, so it is read
    site.fake.handle = with_charger
    site.fake.refusal = None
    site.now = START + timedelta(days=1)
    failed |= _expect(site.start(ge_cloud_direct=True, evc_direct=True, automatic=True) and site.gecloud.device_list == [SERIAL], "turning on inverter monitoring should read the inverters, got {}".format(site.gecloud.device_list))
    return failed


def run_gecloud_restart_tests(my_predbat):
    """Tests for restarting GE Cloud from saved state (#6924). Returns True on failure."""
    print("**** Running GE Cloud restart tests ****")
    failed = False
    for test in (
        test_restart_uses_saved_devices,
        test_restart_during_allowance_hold,
        test_refused_with_nothing_saved,
        test_refused_with_no_current_reading,
        test_changed_key_ignores_saved_state,
        test_partner_token_fingerprints,
        test_out_of_date_list_is_corrected,
        test_wrong_saved_list_is_dropped,
        test_burst_hold_backoff_kept,
        test_unusable_saved_state,
        test_evc_only_restart,
    ):
        print("Running {}".format(test.__name__))
        if test():
            print("ERROR: {} failed".format(test.__name__))
            failed = True
    return failed
