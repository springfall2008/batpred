"""Accepted observations for the multi-device and HTTP-only provider paths."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from component_base import observe_telemetry, telemetry_number, telemetry_time
from deye import DeyeAPI
from enphase import EnphaseAPI
from solax import SolaxAPI
from solis import SolisAPI
from tests.test_deye_api import MockDeye


def _observe(api):
    """Attach an isolated event collector to a minimal real provider instance."""
    events = []
    api.base = SimpleNamespace(component_telemetry_observer=events.append)
    return events


async def _call(operation):
    """Execute a retry operation without adding timing to this parser test."""
    return await operation()


async def _provider_checks():
    """Exercise actual parser entry points, accepted zeros and held multi-battery state."""
    for invalid in (None, True, float("nan"), float("inf"), "bad"):
        assert telemetry_number(invalid) is None
    assert telemetry_number("0") == 0
    at = datetime(2026, 11, 4, tzinfo=timezone.utc)
    assert telemetry_time(at.isoformat()) == at
    assert telemetry_time(at.isoformat().replace("+00:00", "Z")) == at
    assert telemetry_time(int(at.timestamp() * 1000), "milliseconds") == at
    assert telemetry_time(int(at.timestamp() * 1000), "auto") == at
    for invalid in (None, True, "bad", "2026-11-04T00:00:00", float("inf")):
        assert telemetry_time(invalid) is None

    deye = MockDeye()
    events = _observe(deye)
    deye._post = AsyncMock(return_value={"success": True, "deviceDataList": [{"deviceSn": "A", "collectionTime": int(at.timestamp()), "dataList": [{"key": "SOC", "value": 0}]}]})
    await DeyeAPI.fetch_device_data(deye, "A")
    assert events[-1]["values"]["soc"] == 0 and "soc" in events[-1]["updated_fields"]
    assert events[-1]["sample_time"] == at
    deye._post.return_value["deviceDataList"][0]["deviceSn"] = "OTHER"
    await DeyeAPI.fetch_device_data(deye, "A")
    assert len(events) == 1
    deye._post.return_value["deviceDataList"][0]["deviceSn"] = "A"
    deye._post.return_value["deviceDataList"][0]["dataList"].append({"key": "SOC", "value": 50})
    await DeyeAPI.fetch_device_data(deye, "A")
    assert "soc" not in events[-1]["updated_fields"]

    # A model with no TotalSolarPower resolves pv_power from the per-string DCPowerPV<n> readings;
    # that metric was measured, so it must be reported as updated rather than held.
    deye_strings = MockDeye()
    events = _observe(deye_strings)
    deye_strings._post = AsyncMock(
        return_value={"success": True, "deviceDataList": [{"deviceSn": "A", "collectionTime": int(at.timestamp()), "dataList": [{"key": "SOC", "value": 40}, {"key": "DCPowerPV1", "value": 300}, {"key": "DCPowerPV2", "value": 200}]}]}
    )
    await DeyeAPI.fetch_device_data(deye_strings, "A")
    assert events[-1]["values"]["pv_power"] == 500
    assert "pv_power" in events[-1]["updated_fields"] and "pv_power" not in events[-1]["held_fields"]

    # The observer accepts the same success flag as the fetch path (any truthy value).
    deye_flag = MockDeye()
    events = _observe(deye_flag)
    deye_flag._post = AsyncMock(return_value={"success": 1, "deviceDataList": [{"deviceSn": "A", "collectionTime": int(at.timestamp()), "dataList": [{"key": "SOC", "value": 40}]}]})
    await DeyeAPI.fetch_device_data(deye_flag, "A")
    assert len(events) == 1 and "soc" in events[-1]["updated_fields"]

    solis = SolisAPI.__new__(SolisAPI)
    events = _observe(solis)
    solis._with_retry = _call
    solis._execute_request = AsyncMock(return_value={"sn": "A", "batteryCapacitySoc": 0, "batteryVoltage": 50, "dataTimestamp": int(at.timestamp() * 1000)})
    await solis.get_inverter_detail("A")
    assert events[-1]["sample_time"] == at and "batteryCapacitySoc" in events[-1]["updated_fields"]
    solis._execute_request.return_value["batteryVoltage"] = 0
    await solis.get_inverter_detail("A")
    assert not events[-1]["updated_fields"]

    enphase = EnphaseAPI.__new__(EnphaseAPI)
    events = _observe(enphase)
    enphase.battery_status = {}
    enphase._save_cache = AsyncMock()
    enphase.request_json = AsyncMock(return_value={"storages": [{"max_capacity": 1000, "available_energy": 500, "last_report": int(at.timestamp())}, {"max_capacity": 1000, "available_energy": 500, "last_report": int(at.timestamp()) + 60}]})
    await enphase.get_battery_status("SITE")
    await enphase.get_battery_status("SITE")
    assert len(events) == 2 and events[-1]["sample_time"] == at
    assert events[-1]["values"]["soc_percent"] == 50
    enphase.request_json.return_value["storages"][0]["last_report"] = None
    await enphase.get_battery_status("SITE")
    assert events[-1]["sample_time"] is None

    solax = SolaxAPI.__new__(SolaxAPI)
    events = _observe(solax)
    solax.device_info = {key: {"deviceType": 2} for key in ("A", "B")}
    solax.plant_batteries = {"PLANT": ["A", "B"]}
    solax.realtime_device_data = {key: {"deviceSn": key, "batterySOC": 50, "batteryRemainings": 5, "batteryVoltage": 400, "dataTime": at.isoformat()} for key in ("A", "B")}
    solax.query_device_realtime_data = AsyncMock(return_value=[{}])
    await solax.query_device_realtime_data_all("PLANT")
    assert events[-1]["device_id"] == "PLANT" and events[-1]["values"]["batteryRemainings"] == 10
    assert events[-1]["sample_time"] == at
    solax.query_device_realtime_data.side_effect = [[{}], None]
    await solax.query_device_realtime_data_all("PLANT")
    assert len(events) == 1  # A held pack cannot renew a plant aggregate.
    solax.query_device_realtime_data.side_effect = None
    solax.realtime_device_data["A"]["deviceSn"] = "FOREIGN"
    await solax.query_device_realtime_data_all("PLANT")
    assert len(events) == 1

    # Exercise the real fetch/apply path for a synthetic battery and an empty response.
    solax.query_device_realtime_data = SolaxAPI.query_device_realtime_data.__get__(solax)
    solax.device_info = {"INV": {"deviceType": 1, "plantId": "PLANT", "registerNo": "REG"}, "INV_battery": {"deviceType": 2, "plantId": "PLANT"}}
    solax.plant_batteries = {"PLANT": ["INV_battery"]}
    solax.realtime_device_failed = set()
    solax.log = lambda message: None
    battery = {"deviceSn": "PACK", "registerNo": "PACK_REG", "batterySOC": 50, "batteryRemainings": 5, "batteryVoltage": 400, "dataTime": at.isoformat()}
    solax.fetch_single_result = AsyncMock(side_effect=[([{}], None), ([battery], None)])
    await solax.query_device_realtime_data_all("PLANT")
    assert len(events) == 2 and events[-1]["sample_time"] == at
    params = solax.fetch_single_result.await_args.kwargs["params"]
    assert params["snList"] == ["INV"] and params["requestSnType"] == 1
    solax.device_info["FOREIGN"] = {"plantId": "OTHER", "deviceType": 2}
    for invalid in (dict(battery, deviceSn=""), dict(battery, plantId="OTHER"), dict(battery, deviceSn="INV"), dict(battery, deviceSn="FOREIGN")):
        solax.fetch_single_result.side_effect = [([{}], None), ([invalid], None), ([{}], None)]
        await solax.query_device_realtime_data_all("PLANT")
        assert len(events) == 2

    solax.fetch_single_result.side_effect = [([{}], None), ([], None), ([{}], None)]
    await solax.query_device_realtime_data_all("PLANT")
    assert len(events) == 2 and "INV_battery" in solax.realtime_device_failed


async def _mechanism_checks():
    """observe_telemetry: a stand-in without the attribute is skipped, a raising builder never reaches the poll."""
    stand_in = SimpleNamespace()
    observe_telemetry(stand_in, lambda: 1 / 0)  # No observer attribute, no log: must not even call the builder.
    messages = []
    quiet = SimpleNamespace(telemetry_observer=None, log=messages.append)
    observe_telemetry(quiet, lambda: 1 / 0)
    assert not messages
    loud = SimpleNamespace(telemetry_observer=lambda event: None, log=messages.append)
    observe_telemetry(loud, lambda: {}["secret-token"])
    assert len(messages) == 1 and "(KeyError)" in messages[0] and "secret-token" not in messages[0]

    # Through a real provider: the poll's result is the same with a builder that raises.
    at = int(datetime(2026, 11, 4, tzinfo=timezone.utc).timestamp() * 1000)
    detail = {"sn": "A", "batteryCapacitySoc": 40, "batteryVoltage": 50, "dataTimestamp": at}

    async def make(observed):
        solis = SolisAPI.__new__(SolisAPI)
        solis.base = SimpleNamespace(component_telemetry_observer=lambda event: None) if observed else SimpleNamespace()
        solis.log = messages.append
        solis._with_retry = _call
        solis._execute_request = AsyncMock(return_value=dict(detail))
        return solis

    expected = await (await make(False)).get_inverter_detail("A")
    solis = await make(True)

    def explode(*args):
        raise RuntimeError("boom")

    solis._observe_inverter_detail = explode
    assert await solis.get_inverter_detail("A") == expected
    assert "(RuntimeError)" in messages[-1]


async def _solax_two_plant_checks():
    """With two plants each plant is reported once per cycle, and the requests made are unchanged."""
    at = datetime(2026, 11, 4, tzinfo=timezone.utc)
    solax = SolaxAPI.__new__(SolaxAPI)
    events = _observe(solax)
    solax.device_info = {key: {"deviceType": 2} for key in ("A", "B", "C", "D")}
    solax.plant_batteries = {"P1": ["A", "B"], "P2": ["C", "D"]}
    solax.realtime_device_data = {key: {"deviceSn": key, "batterySOC": 50, "batteryRemainings": 5, "batteryVoltage": 400, "dataTime": at.isoformat()} for key in ("A", "B", "C", "D")}
    solax.query_device_realtime_data = AsyncMock(return_value=[{}])
    for plant in ("P1", "P2"):
        await solax.query_device_realtime_data_all(plant)
    assert solax.query_device_realtime_data.await_count == 8  # Every call still queries every device.
    assert [event["device_id"] for event in events] == ["P1", "P2"]


def run_provider_observation_tests(my_predbat):
    """Run the timestamp and applied-sample regression checks through the standard harness."""
    asyncio.run(_provider_checks())
    asyncio.run(_mechanism_checks())
    asyncio.run(_solax_two_plant_checks())
    return False
