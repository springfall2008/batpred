"""Fixed startup routing for a controlling Hub and GivEnergy Cloud.

Only a complete, explicitly enabled installation can use managed routes.
Ordinary sites keep discovery's existing selection and control behaviour.
Missing evidence can stop writes but must never transfer them.
"""

import json
import re


def _serials(values):
    """Return a unique, canonical inventory or an empty set for an invalid source."""
    if not isinstance(values, list) or not 1 <= len(values) <= 4:
        return set()
    if not all(isinstance(s, str) and re.fullmatch("[A-Z0-9]{6,24}", s) for s in values):
        return set()
    return set(values) if len(set(values)) == len(values) else set()


def assignments(snapshot):
    """None means unmanaged. An empty mapping means configured but unsafe to write."""
    if not isinstance(snapshot, dict) or "battery_routes" not in snapshot:
        return None
    route = snapshot["battery_routes"]
    if not isinstance(route, dict) or type(route.get("version")) is not int or route["version"] != 1:
        return {}
    if not route.get("device_id") or route["device_id"] != snapshot.get("gateway_device_id") or snapshot.get("gateway_display_only", False) is not False:
        return {}
    if snapshot.get("ge_cloud_direct") is not True or snapshot.get("ge_cloud_automatic") is not True:
        return {}
    if snapshot.get("ge_cloud_inverter_control", True) is not True:
        return {}
    local = _serials(route.get("local"))
    cloud = _serials(route.get("cloud"))
    if not local or not cloud or len(local | cloud) > 4:
        return {}
    # Hub entity names use the last six characters. Never let two slots alias.
    if len({s[-6:] for s in local}) != len(local):
        return {}
    # When no preference was saved, default to the Hub wherever it can see the unit.
    # A supplied map must be complete. Never guess a writer after a partial update.
    writers = route.get("writers", {s: "gateway" if s in local else "gecloud" for s in local | cloud})
    if not isinstance(writers, dict) or set(writers) != local | cloud:
        return {}
    for serial, source in writers.items():
        if not (source == "gateway" and serial in local or source == "gecloud" and serial in cloud):
            return {}
    return writers


def choose_source(candidates, serials, writers):
    """Constrain a direct inverter to its startup source without breaking up a plant."""
    if writers is None or len(serials) != 1:
        return candidates
    wanted = writers.get(next(iter(serials)).upper())
    return [item for item in candidates if item[1] == wanted]


def _matches(report, source, expected):
    """Match actual driven units, ignoring solar-only sensors and rejecting duplicate or grouped controllers."""
    if report.get("automatic") is not True:
        return False
    found = []
    for row in report.get("inverters", []):
        if not row.get("inverter_type"):
            continue
        serial = row.get("hardware_ids", {}).get("serial")
        if not serial or row.get("composition") != "direct" or row.get("serials"):
            return False
        if row.get("device_id", "").casefold() != (source + ":" + serial).casefold():
            return False
        if source == "gateway" and (row.get("info", {}).get("vendor") != "GivEnergy" or row["inverter_type"] != "GWMQTT"):
            return False
        if source == "gecloud" and row["inverter_type"] != "GEC":
            return False
        found.append(serial.upper())
    return _serials(found) == set(expected)


def _verified(component):
    """Recheck both live discovery reports and the resulting slots at the point of use."""
    base = getattr(component, "base", None)
    snapshot = getattr(base, "args_from_apps_yaml", None)
    writers = assignments(snapshot)
    if not writers:
        return writers
    route = snapshot["battery_routes"]
    coordinator = getattr(getattr(base, "components", None), "coordinator", None)
    reports = getattr(coordinator, "reports", {})
    bindings = getattr(coordinator, "bindings", None) or {}
    rows = bindings.get("inverters", [])
    if len(rows) != len(writers):
        return {}
    for source, inventory in (("gateway", "local"), ("gecloud", "cloud")):
        if not _matches(reports.get(source, {}), source, route[inventory]):
            return {}
    seen = {}
    for row in rows:
        if row.get("origin") != "discovered" or row.get("composition") != "direct" or len(row.get("serials", [])) != 1:
            return {}
        serial = row["serials"][0].upper()
        if row.get("device_id", "").upper() != (str(row.get("source")) + ":" + serial).upper():
            return {}
        seen[serial] = row.get("source")
    if seen != writers:
        return {}
    hub = base.components.get_component("gateway")
    if getattr(hub, "gateway_device_id", None) != route["device_id"] or getattr(getattr(hub, "_last_status", None), "device_id", None) != route["device_id"]:
        return {}
    if getattr(hub, "gateway_display_only", False) or (getattr(component, "component_name", None) == "gateway" and component is not hub):
        return {}
    return writers


def can_write(component, source, serial):
    """Require a matching assigned writer, including on a retry after discovery changes."""
    writers = _verified(component)
    return writers is None or (isinstance(serial, str) and writers.get(serial.upper()) == source)


def hub_message_allowed(hub, command, fields):
    """Allow serial-scoped battery commands, unrelated EV control and a return to read-only."""
    if command == "ev" or (command == "set_read_only" and fields.get("enable") is True):
        return True
    writers = _verified(hub)
    if writers is None:
        return True
    if not writers:
        return False
    if command == "set_commanded_serials":
        serials = fields.get("serials")
        if not isinstance(serials, list) or not serials or not all(isinstance(s, str) for s in serials):
            return False
        selected = {s for s, source in writers.items() if source == "gateway"}
        return len(serials) == len(selected) and {s.upper() for s in serials} == selected
    if command == "set_read_only":
        return fields.get("enable") is False and "gateway" in writers.values()
    serial = fields.get("serial")
    return isinstance(serial, str) and writers.get(serial.upper()) == "gateway"


def allow_plan(hub):
    """A retained whole-site plan cannot represent a partial fleet."""
    writers = _verified(hub)
    return writers is None or set(writers.values()) == {"gateway"}


def allow_publish(hub, topic, payload):
    """Recheck queued messages on the MQTT loop immediately before transmission."""
    if topic == getattr(hub, "topic_schedule", None):
        return allow_plan(hub)
    if topic != getattr(hub, "topic_command", None) or assignments(getattr(hub.base, "args_from_apps_yaml", None)) is None:
        return True
    try:
        fields = json.loads(payload)
    except (TypeError, ValueError):
        return False
    return isinstance(fields, dict) and hub_message_allowed(hub, fields.get("command"), fields)
