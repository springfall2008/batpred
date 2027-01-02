# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# myenergi API library.
# Supports both the direct "director" API (digest auth, /cgi-* endpoints) that
# pymyenergi and the ha-myenergi integration use, and the official 3rd party API
# documented at https://api-docs.s18.myenergi.net/
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""myenergi Zappi and Eddi integration.

Provides monitoring of myenergi Zappi EV chargers and Eddi hot water diverters,
automatic wiring of their energy sensors into Predbat's car charging and iboost
inputs, and send/cancel boost controls. Two interchangeable transports cover the
two myenergi APIs: a direct digest-authenticated transport that any myenergi owner
can configure today, and a bearer-token transport for the official 3rd party API.
"""

import argparse
import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import aiohttp

from component_base import ComponentBase, new_http_session, writes
from coordinator import charger_with_stub_car
from mock_base import CoordinatorHarness, MockBase
from oauth_mixin import OAuthMixin
from predbat_metrics import record_api_call
from car_charger_control import CarChargerControl, ChargerControlDeferred, parse_control_setting

MYENERGI_DIRECTOR_URL = "https://director.myenergi.net"
MYENERGI_CLOUD_URL = "https://api.s18.myenergi.net"

API_TIMEOUT = 30
USER_AGENT = "Wget/1.14 (linux-gnu)"

DEVICE_KIND_ZAPPI = "zappi"
DEVICE_KIND_EDDI = "eddi"
SUPPORTED_KINDS = (DEVICE_KIND_ZAPPI, DEVICE_KIND_EDDI)

# Device id prefixes. The direct API uses a single letter, the cloud API two letters.
DIRECT_PREFIX = {DEVICE_KIND_ZAPPI: "Z", DEVICE_KIND_EDDI: "E"}
CLOUD_PREFIX = {DEVICE_KIND_ZAPPI: "ZA", DEVICE_KIND_EDDI: "ED"}

# The "Charging" label appears in three unrelated tables below (a Zappi's numeric
# status, its plug status, and the cloud status translation) plus the component's
# charging binary sensor, all of which must agree on the exact string.
STATUS_CHARGING = "Charging"

# Index tables used by the direct API's numeric status fields.
ZAPPI_CHARGE_MODES = ["None", "Fast", "Eco", "Eco+", "Stopped"]
ZAPPI_STATES = ["Unknown", "Paused", "Unknown", STATUS_CHARGING, "Boosting", "Completed"]
EDDI_STATES = ["Unknown", "Paused", "Unknown", "Diverting", "Boosting", "Max temp reached", "Stopped"]

ZAPPI_PLUG_STATES = {
    "A": "EV Disconnected",
    "B1": "EV Connected",
    "B2": "Waiting for EV",
    "C1": "EV ready to charge",
    "C2": STATUS_CHARGING,
    "D1": "EV ready to charge",
    "D2": STATUS_CHARGING,
    "F": "Fault",
}

EDDI_BOOST_TARGETS = {"heater1": 1, "heater2": 2, "relay1": 11, "relay2": 12}
EDDI_DEFAULT_BOOST_TARGET = "heater1"

# The cloud API reports modes and statuses as strings. These maps translate them into
# the same vocabulary the direct API's index tables produce, so both transports emit
# identical MyEnergiDevice values for equivalent device states.
CLOUD_MODE_TO_NAME = {"fast": "Fast", "eco": "Eco", "eco+": "Eco+", "stop": "Stopped"}

# The supply modes that can be set, and their cloud-API spelling. Derived from the map
# above so the two vocabularies cannot drift apart. ZAPPI_CHARGE_MODES[0] ("None") is a
# state the device reports, not a mode either API accepts.
ZAPPI_MODE_TO_CLOUD = {name: cloud for cloud, name in CLOUD_MODE_TO_NAME.items()}

CLOUD_STATUS_TO_NAME = {
    "ev_not_connected": "Paused",
    "waiting_for_surplus": "Paused",
    "waiting_for_ev": "Paused",
    "charge_delayed": "Paused",
    "smart_charge_delay": "Paused",
    "charge_complete": "Completed",
    "charging": STATUS_CHARGING,
    "boosting": "Boosting",
    "stopped": "Stopped",
    "diverting": "Diverting",
    "hot": "Max temp reached",
    "starting": "Paused",
    "dsr": "Paused",
}

# Zappi boost energy limits, from the 3rd party API schema. The direct API accepts the
# same range in practice, so both transports validate against these.
BOOST_ENERGY_MIN = 1
BOOST_ENERGY_MAX = 99
BOOST_MINUTES_MIN = 0
BOOST_MINUTES_MAX = 240

# Boosting a Zappi is only accepted while it is in one of the green-energy modes.
ZAPPI_BOOSTABLE_MODES = ("Eco", "Eco+")

# The two modes Predbat-led charge control drives a Zappi between, and the mode a
# released Zappi falls back to when nothing was saved to restore.
ZAPPI_MODE_CHARGING = "Fast"
ZAPPI_MODE_STOPPED = "Stopped"
ZAPPI_MODE_RELEASE = "Eco+"

# Where the control switch state is persisted, so turning control off survives a restart.
MYENERGI_STORAGE_MODULE = "myenergi"
MYENERGI_CONTROL_STATE = "control_state"
# And each held Zappi's own mode, so a restart cannot lose where to put it back.
MYENERGI_CONTROL_MODES = "control_saved_modes"
# When each Zappi was last seen online, so the offline grace survives a restart (#6117)
MYENERGI_ZAPPI_LIVENESS = "zappi_last_online"

# aiohttp only grew DigestAuthMiddleware and ClientSession(middlewares=...) in 3.12, and
# the direct transport cannot authenticate without them. requirements.txt pins the floor,
# but a hand-managed install can still be older, so say what to do rather than failing
# with a bare AttributeError from deep inside the first request.
AIOHTTP_DIGEST_REQUIRED = "the direct myenergi transport needs aiohttp 3.12 or newer for digest authentication (installed: {}) - upgrade aiohttp, or set myenergi_auth_method to oauth"


class MyEnergiError(Exception):
    """Base class for every myenergi transport failure."""


class MyEnergiAuthError(MyEnergiError):
    """Raised when myenergi rejects the supplied credentials."""


class MyEnergiApiError(MyEnergiError):
    """Raised when a myenergi request fails for a non-authentication reason."""


@dataclass
class MyEnergiDevice:
    """One normalised myenergi device, identical in shape across both transports."""

    device_id: str
    kind: str
    serial: str
    name: str
    online: bool
    status: str
    mode: str
    plug_status: str
    power_w: float
    grid_power_w: float
    generation_w: float
    voltage: float
    session_energy_kwh: float
    boost_active: bool
    boost_remaining_mins: int
    temp_1: Optional[float]
    temp_2: Optional[float]
    reported_at: Optional[datetime] = None
    heater_one_idle: bool = False


def _to_float(value, default=0.0):
    """Coerce a raw API value to float, returning default for None or junk."""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _index_lookup(table, index, default="Unknown"):
    """Look a numeric status code up in one of the direct API's index tables."""
    try:
        position = int(index)
    except (TypeError, ValueError):
        return default
    if 0 <= position < len(table):
        return table[position]
    return default


def _boost_units(amount):
    """Round a boost amount to the whole kWh or whole minutes both APIs expect.

    int() alone truncates toward zero, so a 9.8 kWh selection would be sent as 9.
    """
    return max(0, int(round(_to_float(amount))))


def validate_zappi_mode(device, mode):
    """Check a supply mode change is one this device can accept.

    Raises rather than defaulting, because the Eddi mode command is a different endpoint
    with its own vocabulary - falling through would silently address the wrong device.
    """
    if device.kind != DEVICE_KIND_ZAPPI:
        raise MyEnergiApiError("cannot set a supply mode on device kind '{}'".format(device.kind))
    if mode not in ZAPPI_MODE_TO_CLOUD:
        raise MyEnergiApiError("unknown Zappi supply mode '{}'".format(mode))


def digest_auth_available():
    """Return True when the installed aiohttp provides the digest auth middleware."""
    return hasattr(aiohttp, "DigestAuthMiddleware")


def _optional_temp(value):
    """Return an Eddi probe temperature, or None when no probe is connected.

    myenergi reports 127 for an unconnected probe and a negative value when the
    reading is unknown; publishing either as a temperature would be misleading.
    """
    if value is None:
        return None
    try:
        temperature = float(value)
    except (TypeError, ValueError):
        return None
    if temperature >= 127 or temperature < 0:
        return None
    return temperature


def eddi_timestamp(raw):
    """Direct feed dat/tim are UTC, even when the hub observes daylight saving.

    See the myenergi API team response at https://myenergi.info/viewtopic.php?p=4749
    Compare instants, since a poll can return a cached reading during an outage.
    """
    try:
        return datetime.strptime(f"{raw['dat']} {raw['tim']}", "%d-%m-%Y %H:%M:%S").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, TypeError):
        return None


def normalise_direct_device(raw, kind):
    """Convert one direct API device record into a MyEnergiDevice.

    Args:
        raw: A single device dict from a /cgi-jstatus-* response.
        kind: Either DEVICE_KIND_ZAPPI or DEVICE_KIND_EDDI.
    """
    serial = str(raw.get("sno", "") or "")
    # The direct API has no online flag, so a dead Zappi still on the account is listed like a live one (#6117).
    # A live Zappi always reports its pilot state, and a dead one was seen reporting none, so a missing pst is
    # read as offline. The raw field is checked rather than the mapped plug status, so a pilot code this module
    # does not know yet still counts as a reading. An Eddi has no equivalent field and stays online.
    online = True
    if kind == DEVICE_KIND_ZAPPI:
        status = _index_lookup(ZAPPI_STATES, raw.get("sta"))
        mode = _index_lookup(ZAPPI_CHARGE_MODES, raw.get("zmo"))
        raw_plug = str(raw.get("pst", "") or "").strip()
        online = bool(raw_plug)
        plug_status = ZAPPI_PLUG_STATES.get(raw_plug, "")
        boost_active = status == "Boosting"
        boost_remaining_mins = 0
        temp_1 = None
        temp_2 = None
    else:
        status = _index_lookup(EDDI_STATES, raw.get("sta"))
        mode = "Stopped" if status == "Stopped" else "Normal"
        plug_status = ""
        boost_active = int(_to_float(raw.get("bsm"))) == 1
        boost_remaining_mins = int(round(_to_float(raw.get("rbt")) / 60.0))
        temp_1 = _optional_temp(raw.get("tp1"))
        temp_2 = _optional_temp(raw.get("tp2"))

    return MyEnergiDevice(
        device_id=DIRECT_PREFIX[kind] + serial,
        kind=kind,
        serial=serial,
        name="{}-{}".format(kind, serial),
        online=online,
        status=status,
        mode=mode,
        plug_status=plug_status,
        power_w=_to_float(raw.get("div")),
        grid_power_w=_to_float(raw.get("grd")),
        generation_w=_to_float(raw.get("gen")),
        voltage=_to_float(raw.get("vol")) / 10.0,
        session_energy_kwh=_to_float(raw.get("che")),
        boost_active=boost_active,
        boost_remaining_mins=boost_remaining_mins,
        temp_1=temp_1,
        temp_2=temp_2,
        reported_at=eddi_timestamp(raw) if kind == DEVICE_KIND_EDDI else None,
        # Heater number and priority must both be one. Require explicit zeroes
        # for manual boost, timed boost and diversion. Example direct payload:
        # https://myenergi.info/viewtopic.php?p=49555
        heater_one_idle=kind == DEVICE_KIND_EDDI and all(type(raw.get(key)) in (int, float, str) and _to_float(raw[key], None) == expected for key, expected in (("hno", 1), ("hpri", 1), ("bsm", 0), ("bst", 0), ("div", 0))),
    )


def normalise_cloud_device(raw, meta):
    """Convert one cloud API status response into a MyEnergiDevice.

    Args:
        raw: The body of GET /devices/{id}/status.
        meta: The matching device entry from GET /devices, used for the id, alias
              and online flag that the status response does not carry.
    """
    kind = DEVICE_KIND_ZAPPI if str(raw.get("deviceClass", "")).upper() == "ZAPPI" else DEVICE_KIND_EDDI
    serial = str(meta.get("serialNumber", "") or "")
    device_id = str(meta.get("deviceId", "") or "")
    if not serial and device_id:
        serial = device_id[2:]

    status = CLOUD_STATUS_TO_NAME.get(str(raw.get("deviceStatus", "") or "").lower(), "Unknown")
    if kind == DEVICE_KIND_ZAPPI:
        mode = CLOUD_MODE_TO_NAME.get(str(raw.get("supplyMode", "") or "").lower(), "Unknown")
        plug_status = ZAPPI_PLUG_STATES.get(str(raw.get("pilotState", "") or ""), "")
        boost_active = bool(raw.get("boostCharge", False))
    else:
        mode = "Stopped" if status == "Stopped" else "Normal"
        plug_status = ""
        boost_active = bool(raw.get("boostActive", False))

    return MyEnergiDevice(
        device_id=device_id or (CLOUD_PREFIX[kind] + serial),
        kind=kind,
        serial=serial,
        name=meta.get("alias") or "{}-{}".format(kind, serial),
        online=bool(meta.get("online", True)),
        status=status,
        mode=mode,
        plug_status=plug_status,
        # The cloud API reports power in kW, the direct API in W. Normalise to W.
        power_w=_to_float(raw.get("actualPower")) * 1000.0,
        grid_power_w=_to_float(raw.get("gridPower")) * 1000.0,
        generation_w=_to_float(raw.get("genPower")) * 1000.0,
        voltage=0.0,
        session_energy_kwh=_to_float(raw.get("sessionEnergy")),
        boost_active=boost_active,
        boost_remaining_mins=0,
        # The cloud API does not expose Eddi probe temperatures
        temp_1=None,
        temp_2=None,
    )


class MyEnergiTransport(ABC):
    """Wire-format adapter for one of the two myenergi APIs.

    This is the only layer that knows how a myenergi request is shaped. Everything
    above it works in terms of MyEnergiDevice, so adding or changing a transport
    never touches publishing, auto-configuration or the controls.
    """

    def __init__(self, log, session_factory=None):
        """Store the logging function and session factory and initialise the one-shot warning set."""
        self.log = log
        # Called for every HTTP session; the owning component passes its http_session
        self._session_factory = session_factory or new_http_session
        self._warned_stubs = set()

    @abstractmethod
    async def connect(self):
        """Establish and validate the connection. Returns True on success."""

    @abstractmethod
    async def fetch_devices(self):
        """Return a list of MyEnergiDevice for every supported device found."""

    @abstractmethod
    async def send_boost(self, device, amount, target_time=None):
        """Start a boost on a device.

        Args:
            device: The MyEnergiDevice to boost.
            amount: kWh for a Zappi, minutes for an Eddi.
            target_time: Optional "HH:MM" completion time, Zappi smart boost only.
        """

    @abstractmethod
    async def cancel_boost(self, device):
        """Cancel an active boost on a device."""

    @abstractmethod
    async def set_mode(self, device, mode):
        """Set a device's supply mode, named as ZAPPI_CHARGE_MODES spells it."""

    def _not_implemented(self, what):
        """Warn once that a control is not implemented in this release, and return False."""
        if what not in self._warned_stubs:
            self._warned_stubs.add(what)
            self.log("Warn: myenergi: {} is not implemented in this release".format(what))
        return False

    async def set_priority(self, device, priority):
        """Set the device diversion priority. Not implemented in this release."""
        return self._not_implemented("set_priority")

    async def set_min_green_level(self, device, level):
        """Set the Zappi minimum green level. Not implemented in this release."""
        return self._not_implemented("set_min_green_level")

    async def set_phase_setting(self, device, phase):
        """Set the Zappi phase setting. Not implemented in this release."""
        return self._not_implemented("set_phase_setting")

    async def get_schedule(self, device):
        """Read the device charging schedule. Not implemented in this release."""
        return self._not_implemented("get_schedule")

    async def set_schedule(self, device, schedule):
        """Write the device charging schedule. Not implemented in this release."""
        return self._not_implemented("set_schedule")


class MyEnergiDirectTransport(MyEnergiTransport):
    """Transport for the direct myenergi API used by pymyenergi and ha-myenergi.

    Authenticates with HTTP digest, using the hub serial as the username and the
    API key generated at myaccount.myenergi.com as the password. myenergi shards
    accounts across servers, so the first request goes to director.myenergi.net,
    whose X_MYENERGI-asn response header names the host to use from then on.
    """

    def __init__(self, log, hub_serial, api_key, session_factory=None):
        """Store credentials and start with an unresolved active server."""
        super().__init__(log, session_factory)
        self.hub_serial = str(hub_serial)
        self.api_key = api_key
        self.base_url = None
        self.needs_asn_refresh = True

    def _new_session(self):
        """Create an aiohttp session carrying the digest auth middleware."""
        if not digest_auth_available():
            raise MyEnergiApiError(AIOHTTP_DIGEST_REQUIRED.format(getattr(aiohttp, "__version__", "unknown")))
        digest = aiohttp.DigestAuthMiddleware(self.hub_serial, self.api_key)
        return self._session_factory(middlewares=(digest,), headers={"User-Agent": USER_AGENT})

    def _update_asn(self, headers):
        """Follow the active server named by the X_MYENERGI-asn response header."""
        asn = headers.get("X_MYENERGI-asn")
        if not asn:
            raise MyEnergiAuthError("no X_MYENERGI-asn header returned - check the hub serial and API key")
        new_url = "https://" + asn
        if new_url != self.base_url:
            self.log("Info: myenergi: active server is {}".format(new_url))
            self.base_url = new_url

    async def _resolve_asn(self):
        """Ask director.myenergi.net which server this account lives on.

        Wrapped in the same status/timeout handling as _request, since this
        cold-start call targets a different host (the shared director, not the
        account's own server) and is the request most likely to hit a network
        failure. A non-200 response is reported as MyEnergiApiError rather than
        diagnosed as bad credentials - an outage or error page from the director
        has no reason to carry the ASN header, so the missing-header check only
        applies once the request itself actually succeeded.
        """
        path = "/cgi-jstatus-E"
        try:
            async with self._new_session() as session:
                async with session.get(MYENERGI_DIRECTOR_URL + path, timeout=aiohttp.ClientTimeout(total=API_TIMEOUT)) as response:
                    if response.status == 401:
                        record_api_call("myenergi", success=False, reason="auth_error")
                        raise MyEnergiAuthError("myenergi rejected the credentials for {}".format(path))
                    if response.status != 200:
                        self.needs_asn_refresh = True
                        reason = "server_error" if response.status >= 500 else "client_error"
                        record_api_call("myenergi", success=False, reason=reason)
                        raise MyEnergiApiError("HTTP {} from {}".format(response.status, path))
                    self._update_asn(response.headers)
                    record_api_call("myenergi", success=True)
        except asyncio.TimeoutError as exc:
            self.needs_asn_refresh = True
            record_api_call("myenergi", success=False, reason="connection_error")
            raise MyEnergiApiError("timed out calling {}".format(path)) from exc
        except aiohttp.ClientError as exc:
            self.needs_asn_refresh = True
            record_api_call("myenergi", success=False, reason="connection_error")
            raise MyEnergiApiError("request to {} failed: {}".format(path, exc)) from exc
        self.needs_asn_refresh = False

    async def _request(self, path):
        """Perform one GET against the active server, resolving the ASN if needed."""
        if self.base_url is None or self.needs_asn_refresh:
            await self._resolve_asn()
        url = self.base_url + path
        try:
            async with self._new_session() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=API_TIMEOUT)) as response:
                    if response.status == 401:
                        record_api_call("myenergi", success=False, reason="auth_error")
                        raise MyEnergiAuthError("myenergi rejected the credentials for {}".format(path))
                    if response.status != 200:
                        self.needs_asn_refresh = True
                        reason = "server_error" if response.status >= 500 else "client_error"
                        record_api_call("myenergi", success=False, reason=reason)
                        raise MyEnergiApiError("HTTP {} from {}".format(response.status, path))
                    # The missing-header check runs only once the request itself succeeded,
                    # for the same reason _resolve_asn() orders it this way: an outage or an
                    # error page has no reason to carry the ASN header, and reporting that as
                    # bad credentials sends the user off to regenerate a perfectly good key.
                    self._update_asn(response.headers)
                    try:
                        payload = await response.json(content_type=None)
                    except (ValueError, TypeError) as exc:
                        record_api_call("myenergi", success=False, reason="decode_error")
                        raise MyEnergiApiError("could not decode the response from {}".format(path)) from exc
                    record_api_call("myenergi", success=True)
                    return payload
        except asyncio.TimeoutError as exc:
            self.needs_asn_refresh = True
            record_api_call("myenergi", success=False, reason="connection_error")
            raise MyEnergiApiError("timed out calling {}".format(path)) from exc
        except aiohttp.ClientError as exc:
            self.needs_asn_refresh = True
            record_api_call("myenergi", success=False, reason="connection_error")
            raise MyEnergiApiError("request to {} failed: {}".format(path, exc)) from exc

    async def connect(self):
        """Resolve the active server, which also validates the credentials."""
        await self._resolve_asn()
        return True

    async def fetch_devices(self):
        """Fetch every device in one /cgi-jstatus-* call and normalise the supported ones.

        The response is a list of single-key dicts, one per device family, plus
        housekeeping entries such as {"asn": ...} and {"fwv": ...} that are skipped.
        """
        payload = await self._request("/cgi-jstatus-*")
        devices = []
        if not isinstance(payload, list):
            return devices
        for group in payload:
            if not isinstance(group, dict):
                continue
            for kind, records in group.items():
                if kind not in SUPPORTED_KINDS or not isinstance(records, list):
                    continue
                for raw in records:
                    if isinstance(raw, dict):
                        devices.append(normalise_direct_device(raw, kind))
        return devices

    def _check_command_status(self, payload, path):
        """Raise when a /cgi-* command response reports a failure status.

        The command endpoints answer HTTP 200 whether or not they acted, carrying the
        real outcome in a {"status": N} body - a non-zero N means myenergi refused the
        command (an Eddi already at maximum temperature, a Zappi that will not accept
        the mode, an unknown device). Without this the caller would log a success and
        the switch would quietly flip back on the next poll. Only a numeric non-zero
        status counts as a failure: some endpoints answer with no body at all, and an
        unparseable body is left to the caller rather than invented into an error.
        """
        if not isinstance(payload, dict):
            return
        status = payload.get("status")
        if status is None:
            return
        try:
            code = int(status)
        except (TypeError, ValueError):
            return
        if code != 0:
            raise MyEnergiApiError("myenergi refused {} with status {}".format(path, code))

    async def set_mode(self, device, mode):
        """Set a Zappi's supply mode, e.g. Fast to charge now or Stopped to hold off."""
        validate_zappi_mode(device, mode)
        path = "/cgi-zappi-mode-Z{}-{}-0-0-0000".format(device.serial, ZAPPI_CHARGE_MODES.index(mode))
        self._check_command_status(await self._request(path), path)
        return True

    async def send_boost(self, device, amount, target_time=None):
        """Start a boost, choosing the manual or smart command for a Zappi."""
        if device.kind == DEVICE_KIND_ZAPPI:
            energy = _boost_units(amount)
            if target_time:
                # The command wants HHMM, so "7:30" has to become "0730" and not "730",
                # which myenergi would read as 07:30 shifted by a digit.
                when = str(target_time).replace(":", "").zfill(4)
                path = "/cgi-zappi-mode-Z{}-0-11-{}-{}".format(device.serial, energy, when)
            else:
                path = "/cgi-zappi-mode-Z{}-0-10-{}-0000".format(device.serial, energy)
        elif device.kind == DEVICE_KIND_EDDI:
            target = EDDI_BOOST_TARGETS[EDDI_DEFAULT_BOOST_TARGET]
            path = "/cgi-eddi-boost-E{}-10-{}-{}".format(device.serial, target, _boost_units(amount))
        else:
            raise MyEnergiApiError("cannot boost unsupported device kind '{}'".format(device.kind))
        self._check_command_status(await self._request(path), path)
        return True

    async def cancel_boost(self, device):
        """Cancel an active boost."""
        if device.kind == DEVICE_KIND_ZAPPI:
            path = "/cgi-zappi-mode-Z{}-0-2-0-0000".format(device.serial)
        elif device.kind == DEVICE_KIND_EDDI:
            target = EDDI_BOOST_TARGETS[EDDI_DEFAULT_BOOST_TARGET]
            path = "/cgi-eddi-boost-E{}-1-{}-0".format(device.serial, target)
        else:
            raise MyEnergiApiError("cannot cancel a boost on unsupported device kind '{}'".format(device.kind))
        self._check_command_status(await self._request(path), path)
        return True


# The cloud device list changes rarely, so it is cached between polls.
CLOUD_DEVICE_LIST_MAX_AGE = 30 * 60

# Model names in GET /devices that map onto the kinds this release supports.
CLOUD_MODEL_TO_KIND = {"zappi": DEVICE_KIND_ZAPPI, "eddi": DEVICE_KIND_EDDI}


class MyEnergiCloudTransport(MyEnergiTransport):
    """Transport for the official myenergi 3rd party API.

    Authenticates with a bearer JWT obtained through the OAuth2 authorization code
    flow. The token is read through a callable on every request so that a refresh
    performed by OAuthMixin on the component takes effect immediately.
    """

    def __init__(self, log, access_token_getter, session_factory=None):
        """Store the token accessor and initialise the device list cache."""
        super().__init__(log, session_factory)
        self.access_token_getter = access_token_getter
        self.device_meta = {}
        # Wall-clock stamp of the last GET /devices. A counter was tried first and never
        # advanced, so the cache never expired and a device added, removed or renamed in
        # the myenergi app stayed invisible until Predbat restarted.
        self.meta_fetched_at = 0.0

    def _headers(self):
        """Build the request headers, including the current bearer token."""
        return {
            "Authorization": "Bearer {}".format(self.access_token_getter() or ""),
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    async def _request(self, method, path, body=None):
        """Perform one cloud API request and return the decoded JSON body."""
        url = MYENERGI_CLOUD_URL + path
        try:
            async with self._session_factory(headers=self._headers()) as session:
                async with session.request(method, url, json=body, timeout=aiohttp.ClientTimeout(total=API_TIMEOUT)) as response:
                    if response.status == 401:
                        record_api_call("myenergi", success=False, reason="auth_error")
                        raise MyEnergiAuthError("myenergi rejected the access token for {}".format(path))
                    if response.status not in (200, 201, 202, 204):
                        reason = "server_error" if response.status >= 500 else "client_error"
                        record_api_call("myenergi", success=False, reason=reason)
                        raise MyEnergiApiError("HTTP {} from {} {}".format(response.status, method, path))
                    if response.status == 204:
                        record_api_call("myenergi", success=True)
                        return {}
                    try:
                        payload = await response.json(content_type=None)
                    except (ValueError, TypeError) as exc:
                        record_api_call("myenergi", success=False, reason="decode_error")
                        raise MyEnergiApiError("could not decode the response from {} {}".format(method, path)) from exc
                    record_api_call("myenergi", success=True)
                    return payload
        except asyncio.TimeoutError as exc:
            record_api_call("myenergi", success=False, reason="connection_error")
            raise MyEnergiApiError("timed out calling {} {}".format(method, path)) from exc
        except aiohttp.ClientError as exc:
            record_api_call("myenergi", success=False, reason="connection_error")
            raise MyEnergiApiError("request to {} {} failed: {}".format(method, path, exc)) from exc

    async def _refresh_device_list(self):
        """Reload GET /devices, keeping only the Zappi and Eddi entries."""
        payload = await self._request("GET", "/devices")
        if not isinstance(payload, dict):
            raise MyEnergiApiError("unexpected device list response shape from GET /devices")
        meta = {}
        for site in payload.get("sites", []) or []:
            for entry in site.get("devices", []) or []:
                kind = CLOUD_MODEL_TO_KIND.get(str(entry.get("model", "")).lower())
                device_id = entry.get("deviceId")
                if kind and device_id:
                    meta[device_id] = entry
        self.device_meta = meta
        self.meta_fetched_at = time.time()

    async def connect(self):
        """Load the device list, which also validates the access token."""
        await self._refresh_device_list()
        return True

    async def fetch_devices(self):
        """Poll status for every cached Zappi and Eddi, refreshing the list when stale.

        One device failing is tolerated so the rest stay visible, but a poll that reads
        none of the devices it knows about is a failed poll rather than an empty site,
        and raises. Returning [] there would let run() keep the previous readings and
        still stamp success, so a site whose every device was erroring would report
        healthy for as long as it kept failing.
        """
        if not self.device_meta or (time.time() - self.meta_fetched_at) >= CLOUD_DEVICE_LIST_MAX_AGE:
            await self._refresh_device_list()
        devices = []
        skipped = 0
        for device_id, meta in self.device_meta.items():
            # One device failing its status call must not cost the whole poll: the
            # remaining devices are still readable, and dropping them all would blank
            # every published entity over a single device being briefly unreachable.
            try:
                status = await self._request("GET", "/devices/{}/status".format(device_id))
            except MyEnergiApiError as exc:
                self.log("Warn: myenergi: skipping {} this poll: {}".format(device_id, exc))
                skipped += 1
                continue
            if not status:
                self.log("Warn: myenergi: no status returned for {}".format(device_id))
                skipped += 1
                continue
            devices.append(normalise_cloud_device(status, meta))
        # An account with no Zappi or Eddi at all leaves both counts at zero and is not
        # an error - only having devices and reading none of them is.
        if skipped and not devices:
            raise MyEnergiApiError("no myenergi device could be read this poll, {} skipped".format(skipped))
        return devices

    async def set_mode(self, device, mode):
        """Set a Zappi's supply mode, translating the name into the API's own spelling."""
        validate_zappi_mode(device, mode)
        body = {"supplyMode": ZAPPI_MODE_TO_CLOUD[mode]}
        await self._request("POST", "/devices/{}/mode".format(device.device_id), body=body)
        return True

    async def send_boost(self, device, amount, target_time=None):
        """Start a boost, selecting the request body shape by device class.

        Sending a Zappi body to an Eddi (or the reverse) is a documented 400, so an
        unrecognised kind is refused here rather than defaulted into the Eddi shape -
        matching MyEnergiDirectTransport.send_boost.
        """
        if device.kind == DEVICE_KIND_ZAPPI:
            body = {"mode": "normal", "parameters": {"energy": _boost_units(amount)}}
            if target_time:
                body = {"mode": "smart", "parameters": {"energy": _boost_units(amount), "targetTime": target_time}}
        elif device.kind == DEVICE_KIND_EDDI:
            body = {"durationMinutes": _boost_units(amount)}
        else:
            raise MyEnergiApiError("cannot boost unsupported device kind '{}'".format(device.kind))
        await self._request("POST", "/devices/{}/boost".format(device.device_id), body=body)
        return True

    async def cancel_boost(self, device):
        """Cancel an active boost."""
        if device.kind not in SUPPORTED_KINDS:
            raise MyEnergiApiError("cannot cancel a boost on unsupported device kind '{}'".format(device.kind))
        await self._request("DELETE", "/devices/{}/boost".format(device.device_id))
        return True


# Attribute table for the published Home Assistant entities, in the style of ohme.py
myenergi_attribute_table = {
    "status": {"friendly_name": "myenergi Status", "icon": "mdi:information-outline"},
    "mode": {"friendly_name": "myenergi Mode", "icon": "mdi:ev-station"},
    "plug_status": {"friendly_name": "myenergi Plug Status", "icon": "mdi:ev-plug-type2"},
    "plugged": {"friendly_name": "myenergi Car Plugged In", "icon": "mdi:ev-plug-type2"},
    "power": {"friendly_name": "myenergi Power", "icon": "mdi:lightning-bolt", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "session_energy": {"friendly_name": "myenergi Session Energy", "icon": "mdi:lightning-bolt", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing"},
    "charging": {"friendly_name": "myenergi Charging", "icon": "mdi:battery-charging"},
    "boost": {"friendly_name": "myenergi Boost", "icon": "mdi:rocket-launch"},
    "zappi_control": {"friendly_name": "myenergi Zappi Charge Control", "icon": "mdi:ev-station"},
    "boost_energy": {"friendly_name": "myenergi Boost Energy", "icon": "mdi:rocket-launch", "unit_of_measurement": "kWh", "min": BOOST_ENERGY_MIN, "max": BOOST_ENERGY_MAX, "step": 1},
    "boost_minutes": {"friendly_name": "myenergi Boost Minutes", "icon": "mdi:rocket-launch", "unit_of_measurement": "minutes", "min": BOOST_MINUTES_MIN, "max": BOOST_MINUTES_MAX, "step": 5},
    "temp_1": {"friendly_name": "myenergi Temperature 1", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"},
    "temp_2": {"friendly_name": "myenergi Temperature 2", "icon": "mdi:thermometer", "unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"},
}

DEFAULT_ZAPPI_BOOST_KWH = 10
DEFAULT_EDDI_BOOST_MINUTES = 60

# components.py's is_alive() marks a component failed once its last successful update is
# more than 60 minutes old, and the success timestamp is only stamped by a poll that ran.
# Capping the interval at half that window keeps a slow poll from being reported as a
# component error, while still being far slower than anyone realistically wants.
MIN_POLL_SECONDS = 60
MAX_POLL_SECONDS = 30 * 60

# How long a Zappi that has been seen online keeps its car after it stops reporting as online, or drops out of a
# poll altogether. Cars are numbered by position in the live Zappi list, so dropping a unit renumbers the ones after
# it: a Wi-Fi dropout, a hub restart or a myenergi outage must not do that, so the window is long - many times
# MAX_POLL_SECONDS. A Zappi never seen online since start-up is left out at once, and one that starts reporting again
# gets its car back on the next poll, so only the unit that has genuinely gone waits this long.
ZAPPI_OFFLINE_GRACE_SECONDS = 8 * 60 * 60
# How often the last-online times are re-saved while nothing changes. A change in which Zappis are online is saved at
# once, so this only bounds how much of the grace a restart can lose for a Zappi that is still online.
ZAPPI_LIVENESS_SAVE_SECONDS = 30 * 60


class MyEnergiAPI(ComponentBase, OAuthMixin, CarChargerControl):
    """myenergi component providing Zappi and Eddi monitoring and boost control."""

    def initialize(self, auth_method=None, hub_serial=None, api_key=None, key=None, token_expires_at=None, token_hash=None, automatic=True, enable_controls=True, poll_seconds=60, zappi_control=False, automatic_zappi=True, automatic_eddi=True):
        """Select a transport from the configured credentials and set up component state."""
        configured_auth_method = (auth_method or "direct").lower()
        self.hub_serial = hub_serial
        self.api_key = api_key
        self.automatic = automatic
        # Both halves are kept apart from automatic so either device kind can be left out
        # on its own: an Eddi owner who charges their car with something else sets
        # automatic_zappi false, and a Zappi owner whose hot water diverter is handled
        # elsewhere sets automatic_eddi false. Each defaults on, unlike ge_cloud_automatic_evc,
        # because myenergi already wires both device kinds under automatic and an upgrade
        # must not silently take that away from existing users.
        self.automatic_zappi = automatic_zappi
        self.automatic_eddi = automatic_eddi
        self.enable_controls = enable_controls
        self.zappi_control = parse_control_setting(zappi_control)
        # ComponentBase.start() calls run() on a fixed 60 second cadence, so the poll
        # interval can only be a whole number of those intervals.
        self.poll_seconds = min(MAX_POLL_SECONDS, max(MIN_POLL_SECONDS, int(round(_to_float(poll_seconds, MIN_POLL_SECONDS) / 60.0)) * 60))

        self.devices = {}
        self.boost_amounts = {}
        self.eddi_request = None
        self.eddi_attempt = None
        self.eddi_active_until = self.eddi_hold_until = 0
        self.eddi_window_end = 0
        self.eddi_started_at = 0
        self.eddi_confirmed = False
        # The mode each Zappi was in before Predbat first moved it, restored on release
        self.control_saved_modes = {}
        self.charger_control_setup("myenergi", "Zappi", MYENERGI_STORAGE_MODULE, MYENERGI_CONTROL_STATE, "control_enabled", control=self.zappi_control, switch_prefix="myenergi", control_setting="myenergi_zappi_control")
        self.queued_events = []
        self._auto_configured = False
        # Device liveness (#6117): when each Zappi was last seen online, when each device was last seen at all, the
        # time of the last poll those were judged against, the live Zappi device_ids and the Eddi device_id the inputs
        # were last configured from, and the Zappis already logged as left out, so the reason is logged once per change
        self.zappi_offline_grace = ZAPPI_OFFLINE_GRACE_SECONDS
        self.zappi_last_online = {}
        self.device_last_seen = {}
        # The device_ids the latest poll actually read, as opposed to ones carried over from an earlier poll
        self.polled_device_ids = None
        self.zappi_liveness_time = None
        self.wired_zappi_ids = None
        self.wired_eddi_id = None
        self.zappi_offline_logged = set()
        self.no_coordinator_warned = False
        # Persistence of zappi_last_online: whether it has been read back yet, and the online set and time it was last saved at
        self.zappi_liveness_loaded = False
        self.zappi_liveness_saved_online = None
        self.zappi_liveness_saved_at = None
        self.transport = None

        if configured_auth_method == "oauth":
            self._init_oauth("oauth", key, token_expires_at, "myenergi")
            # _init_oauth() sets self.auth_method to its own "oauth"/"api_key" vocabulary,
            # overwriting whatever was assigned above - keep the user-facing "direct"/"oauth"
            # value (used for logging and for tests asserting the selection) in its own
            # attribute so it never depends on a name oauth_mixin.py owns.
            self.auth_method_config = configured_auth_method
            self.token_hash = token_hash or ""
            if not key and not token_hash:
                self.log("Error: myenergi: auth_method is 'oauth' but neither myenergi_key nor myenergi_token_hash is set")
                return
            self.transport = MyEnergiCloudTransport(self.log, lambda: self.access_token, self.http_session)
        else:
            self._init_oauth("api_key", None, None, "myenergi")
            self.auth_method_config = configured_auth_method
            if not hub_serial or not api_key:
                self.log("Error: myenergi: auth_method is 'direct' but myenergi_hub_serial and myenergi_api_key are not both set")
                return
            if not digest_auth_available():
                self.log("Error: myenergi: " + AIOHTTP_DIGEST_REQUIRED.format(getattr(aiohttp, "__version__", "unknown")))
                return
            self.transport = MyEnergiDirectTransport(self.log, hub_serial, api_key, self.http_session)

    def entity_prefix(self, device):
        """Return the entity name prefix for a device, e.g. predbat_myenergi_zappi_12345678."""
        return "{}_myenergi_{}_{}".format(self.prefix, device.kind, device.serial)

    def discovery_device_id(self, device):
        """A Zappi's device_id in the discovery report, by its hardware serial."""
        return "myenergi:{}".format(device.serial)

    def build_discovery(self):
        """Describe each Zappi, and the car it charges, for the discovery catalogue.

        One charger record per Zappi in controlled_zappis() order, which the coordinator numbers the cars by,
        keyed "myenergi:{serial}" by the hardware serial, so the direct and cloud transports (whose device_ids
        differ) give the same identity. myenergi knows nothing about the vehicle, so each car is a stub. The
        entities are the four the coordinator writes the car settings from (car_charging_now follows the power
        sensor). Their names are fixed by the serial, so none is left out for not having been published yet.

        Not reported: the cloud alias (a user-chosen name) and the hub serial, which nothing here
        needs. A Zappi's serial is reported even on an install with no hub, where it doubles as the
        digest-auth username: identifiers are not secret (maintainer decision, 2 Nov 2026), and the
        API key, which is, never enters the record. An Eddi is a diverter, not a charger, and has no
        catalogue section.

        Returns None when there is no Zappi to describe.
        """
        zappis = self.controlled_zappis()
        if not zappis:
            return None
        chargers = []
        cars = []
        for device in zappis:
            prefix = self.entity_prefix(device)
            entities = {
                "car_charging_planned": {"entity_id": "sensor.{}_plug_status".format(prefix), "domain": "sensor", "access": "r"},
                "car_charging_plugged": {"entity_id": "binary_sensor.{}_plugged".format(prefix), "domain": "binary_sensor", "access": "r"},
                "car_charging_energy": {"entity_id": "sensor.{}_session_energy".format(prefix), "domain": "sensor", "access": "r"},
                "car_charging_power": {"entity_id": "sensor.{}_power".format(prefix), "domain": "sensor", "access": "r"},
            }
            charger, car = charger_with_stub_car(
                self.discovery_device_id(device),
                hardware_ids={"serial": str(device.serial)},
                info={"vendor": "myenergi", "model": DEVICE_KIND_ZAPPI},
                entities=entities,
                connection="cloud",
            )
            chargers.append(charger)
            cars.append(car)
        # Both switches gate the Zappis in automatic_config(), so both decide whether they are configured
        return {"automatic": bool(self.automatic and self.automatic_zappi), "automatic_chargers": False, "chargers": chargers, "cars": cars}

    def automatic_config(self):
        """Configure the Zappis as car chargers and the Eddi as the iboost energy sensor.

        The Zappis are handed to the discovery coordinator, which writes the car settings and num_cars from every
        integration's chargers. car_charging_energy is what car_charging_hold subtracts from house load, and the plug
        status sensor becomes car_charging_planned; without it Predbat falls back to the car_charging_threshold
        heuristic, because the regex the apps.yaml templates ship targets the third-party ha-myenergi integration's
        entity names rather than the ones this component publishes. The power sensor also becomes car_charging_now,
        which counts a car as charging from CAR_CHARGING_NOW_POWER_W, so Octopus Intelligent slot confirmation and
        the battery hold for the car see a Zappi drawing power - boosting included. A car_charging_now the user set
        in apps.yaml is kept. The report is filed first, so the coordinator has the Zappis when it opts them in.

        Eddi diverted energy feeds iboost_energy_today, which is written here and needs no coordinator.

        The Zappi and Eddi energy sensors are session-scoped and reset to zero when a session ends. That is
        handled: get_from_incrementing() clamps negative deltas to zero for the
        per-minute subtraction, and the daily totals go through minute_data_load()'s
        clean_incrementing_reverse(), which rebases the series on a reset. The residual
        limitation is narrower - minute_data() smooths a fall of less than 1 kWh as a dip
        in the data (utils.py:565) before clean_incrementing_reverse() ever looks for a
        reset (utils.py:740), so a session ending below roughly 1 kWh is under-counted.
        An intervening zero reading does not rescue it, because the dip is smoothed away
        first. That loss is in the shared cumulative series, so it affects
        car_charging_energy and iboost_today alike. Documented in docs/components-chargers.md.

        The two halves are gated separately: a Zappi is an EV charger and an Eddi is a hot
        water diverter, so automatic_zappi off leaves the Eddi in place while
        contributing no car inputs, and automatic_eddi off does the reverse, for an account
        that owns only one of the two things it does.

        Only live Zappis are configured (controlled_zappis()), and run() calls this again whenever
        that list or the Eddi pick (wired_eddi()) changes, so a Zappi that dies or comes back,
        or an Eddi added later, is picked up without a restart. When the last live Zappi or the
        Eddi goes, its settings are left on what they were rather than cleared, since another
        value may since have been set for them.
        """
        zappis = self.controlled_zappis() if self.automatic_zappi else []
        self.wired_zappi_ids = [device.device_id for device in zappis]
        eddi = self.wired_eddi()
        self.wired_eddi_id = eddi.device_id if eddi else None

        if zappis:
            self.refresh_discovery()
            self.charger_control_discovery = self.allow_automatic_charger_config(keep_user_settings=("car_charging_now",))
            if not self.charger_control_discovery and not self.no_coordinator_warned:
                self.no_coordinator_warned = True
                self.log("Warn: myenergi: automatic configuration needs the discovery coordinator, which is not available - no charger is configured")
        if eddi:
            eddi_entity = "sensor.{}_session_energy".format(self.entity_prefix(eddi))
            self.log("Info: myenergi: setting iboost_energy_today to {}".format(eddi_entity))
            self.set_arg_auto("iboost_energy_today", eddi_entity)

    def enable_control(self):
        """Decide whether Predbat-led Zappi control should run, and say why when it will not.

        Control needs automatic configuration because a Zappi is driven from its own car's
        plan, and it is auto-config that establishes which Zappi is which car.

        Only an explicit myenergi_zappi_control: true turns it on. myenergi_automatic defaults
        on, and a Zappi Predbat controls is Stopped between windows and so stops diverting
        solar in Eco/Eco+ - not something an upgrade should do to a user who never asked.
        """
        if not self.zappi_control:
            return
        if not self.automatic:
            self.log("Warn: myenergi: myenergi_zappi_control needs myenergi_automatic to map each Zappi to a car, Zappi control is disabled")
            return
        if not self.automatic_zappi:
            self.log("Warn: myenergi: myenergi_zappi_control needs myenergi_automatic_zappi to map each Zappi to a car, Zappi control is disabled")
            return
        if not self.enable_controls:
            self.log("Warn: myenergi: myenergi_zappi_control is ignored while myenergi_enable_controls is off")
            return
        self.charger_control_active = True
        self.log("Info: myenergi: Predbat-led Zappi charge control enabled")

    def controlled_zappis(self):
        """The live Zappis to drive, in serial order, which is the order they are reported to discovery.

        A dead or removed Zappi still listed on the account is left out (see zappi_is_live()),
        or it would take a car - car 0 when its serial sorts first (#6117).
        """
        return [device for device in sorted(self.devices.values(), key=lambda item: item.serial) if device.kind == DEVICE_KIND_ZAPPI and self.zappi_is_live(device)]

    def zappi_is_live(self, device):
        """Should this Zappi have a car - online now, or seen online within zappi_offline_grace of the last poll.

        Before any poll has been tracked (or for a Zappi the tracker has never seen) the device's own online flag decides.
        A Zappi that has never been online since start-up therefore gets no car at all, while one seen online keeps its
        car through a brief dropout, so a single bad poll does not renumber the cars after it.
        """
        if device.online:
            return True
        last_online = self.zappi_last_online.get(device.device_id)
        if last_online is None or self.zappi_liveness_time is None:
            return False
        return (self.zappi_liveness_time - last_online) < self.zappi_offline_grace

    def wired_eddi(self):
        """The Eddi that feeds iboost_energy_today - the first by serial - or None when there is none or the Eddi half is off."""
        if not self.automatic_eddi:
            return None
        for device in sorted(self.devices.values(), key=lambda item: item.serial):
            if device.kind == DEVICE_KIND_EDDI:
                return device
        return None

    def update_device_liveness(self, devices, now):
        """Record which devices this poll saw, and which Zappis online, and carry one that dropped out of it for the grace period.

        Returns the device dict to keep. The cloud transport skips a device whose status call fails, so without the
        carry-over a single failed call would remove a live Zappi from the car list and renumber the rest, or move
        iboost_energy_today to a second Eddi on the poll that re-wires. A device missing for longer than
        zappi_offline_grace is let go.
        """
        self.zappi_liveness_time = now
        kept = {device.device_id: device for device in devices}
        self.polled_device_ids = set(kept)
        for device in devices:
            self.device_last_seen[device.device_id] = now
            if device.kind == DEVICE_KIND_ZAPPI and device.online:
                self.zappi_last_online[device.device_id] = now
        for device_id, device in self.devices.items():
            if device_id in kept:
                continue
            last_seen = self.device_last_seen.get(device_id)
            if last_seen is not None and (now - last_seen) < self.zappi_offline_grace:
                kept[device_id] = device
        # A time past the grace decides nothing any more, so a device removed from the account is forgotten here too
        for times in (self.device_last_seen, self.zappi_last_online):
            for device_id in [device_id for device_id, when in times.items() if (now - when) >= self.zappi_offline_grace]:
                del times[device_id]
        return kept

    def log_zappi_liveness(self):
        """Log each Zappi left out of the car wiring, once until it comes back, so a user can see why it has no car.

        Silent when the Zappi half of automatic configuration is off, since no Zappi is given a car then anyway.
        """
        if not (self.automatic and self.automatic_zappi):
            return
        for device in sorted(self.devices.values(), key=lambda item: item.serial):
            if device.kind != DEVICE_KIND_ZAPPI:
                continue
            if self.zappi_is_live(device):
                if device.device_id in self.zappi_offline_logged:
                    self.zappi_offline_logged.discard(device.device_id)
                    self.log("Info: myenergi: Zappi {} is reporting again, giving it a car".format(device.serial))
            elif device.device_id not in self.zappi_offline_logged:
                self.zappi_offline_logged.add(device.device_id)
                self.log("Warn: myenergi: Zappi {} is offline (myenergi lists it but it reports no plug state or is flagged offline), leaving it out of the car inputs and charge control".format(device.serial))

    def wiring_changed(self):
        """Has what automatic_config() would configure changed since it last ran - a Zappi died, came back or was added, or the Eddi pick moved.

        Each half only counts while it is switched on, so a Zappi change cannot re-run it for a user with automatic_zappi
        off, nor an Eddi change for one with automatic_eddi off.
        """
        if self.wired_zappi_ids is None:
            return False
        zappis_changed = self.automatic_zappi and [device.device_id for device in self.controlled_zappis()] != self.wired_zappi_ids
        eddi = self.wired_eddi()
        eddi_changed = self.automatic_eddi and (eddi.device_id if eddi else None) != self.wired_eddi_id
        return bool(zappis_changed or eddi_changed)

    def charger_control_chargers(self):
        """The Zappis to drive, in serial order - see controlled_zappis()."""
        return [(device.device_id, device) for device in self.controlled_zappis()]

    def charger_control_device_id(self, key, handle):
        """The Zappi's device_id as build_discovery() reports it."""
        return self.discovery_device_id(handle)

    def plugged_state(self, device):
        """
        binary_sensor.<prefix>_plugged for a Zappi: on with a car plugged in, whether or not it is charging, off with none,
        and unavailable when the plug state is not known (not reported, or a fault) - which is no reading, not an unplug.
        """
        if device.plug_status == ZAPPI_PLUG_STATES["A"]:
            return "off"
        if device.plug_status and device.plug_status != ZAPPI_PLUG_STATES["F"]:
            return "on"
        return "unavailable"

    def charger_control_car_plugged(self, device):
        """Is a car plugged in to this Zappi - an unknown or faulted plug state reads as plugged in."""
        return device.plug_status != ZAPPI_PLUG_STATES["A"]

    def charger_control_connected(self, device):
        """Can Predbat act on this Zappi this cycle - only when this poll actually read it.

        A Zappi missing from the poll is kept, with its last reading, so it keeps its car (update_device_liveness()).
        That reading is frozen, so judging drift from it would re-send the same mode every poll to a unit that is not
        answering. Returning False leaves it alone, and held as it was, until it is read again. Before any poll has
        been tracked every Zappi counts as read.
        """
        return self.polled_device_ids is None or device.device_id in self.polled_device_ids

    def charger_control_drifted(self, device, charge):
        """Has the Zappi been put in a different mode, e.g. from the myenergi app."""
        return device.mode != (ZAPPI_MODE_CHARGING if charge else ZAPPI_MODE_STOPPED)

    @writes
    async def charger_control_send(self, device, charge, car_n):
        """Fast inside a planned window, Stopped outside one.

        Fast is the only mode that draws what the plan assumed, since the window was chosen
        for its rate rather than for sunshine.
        """
        wanted = ZAPPI_MODE_CHARGING if charge else ZAPPI_MODE_STOPPED
        # Remember where the charger was before Predbat first moved it, so release can put it back
        if device.device_id not in self.control_saved_modes:
            self.control_saved_modes[device.device_id] = device.mode
            await self.save_control_modes()
        self.log("Info: myenergi: setting {} to {} for car {}".format(device.name, wanted, car_n))
        await self.transport.set_mode(device, wanted)

    async def save_control_modes(self):
        """Persist each held Zappi's own mode, so a restart still knows where to put it back.

        Without this a restart would snapshot the Zappi afresh while it sat in Predbat's own
        Stopped, and a later release would put it "back" there, unable to charge.
        Fails soft: no Storage component just means the modes do not survive a restart.
        """
        if self.storage is None:
            return
        try:
            # Storage reports serialisation and I/O failures by returning False rather than raising
            if await self.storage.save(MYENERGI_STORAGE_MODULE, MYENERGI_CONTROL_MODES, {"modes": dict(self.control_saved_modes)}) is False:
                raise OSError("storage refused the save")
        except Exception as exc:
            self.log("Warn: myenergi: could not save the Zappi modes to restore on release, a restart may lose them: {}".format(exc))

    async def load_zappi_liveness(self, now):
        """Read back when each Zappi was last online, so a restart mid-dropout does not cost a live Zappi its car.

        Without this a Zappi that happened to be offline at start-up would be treated as dead since start-up - left out
        at once, then given its car back when it reported, renumbering the cars twice. A restored time only ever moves a
        Zappi's last-online later, and one already past the grace is dropped. Fails soft, like the saved modes.
        """
        self.zappi_liveness_loaded = True
        if self.storage is None:
            return
        try:
            saved = await self.storage.load(MYENERGI_STORAGE_MODULE, MYENERGI_ZAPPI_LIVENESS)
        except Exception as exc:
            self.log("Warn: myenergi: could not read when each Zappi was last online, an offline Zappi may lose its car early: {}".format(exc))
            return
        last_online = saved.get("last_online") if isinstance(saved, dict) else None
        if not isinstance(last_online, dict):
            return
        for device_id, when in last_online.items():
            when = _to_float(when, None)
            if when is None or (now - when) >= self.zappi_offline_grace:
                continue
            device_id = str(device_id)
            self.zappi_last_online[device_id] = max(when, self.zappi_last_online.get(device_id, when))

    async def save_zappi_liveness(self, now):
        """Save when each Zappi was last online - at once when which Zappis are online changes, otherwise every ZAPPI_LIVENESS_SAVE_SECONDS.

        Only times still inside the grace are kept, so a Zappi removed from the account is forgotten here once its grace
        has run out. Fails soft: a failed save is retried on the next poll.
        """
        if self.storage is None:
            return
        online_now = frozenset(device_id for device_id, when in self.zappi_last_online.items() if when == now)
        due = self.zappi_liveness_saved_at is None or (now - self.zappi_liveness_saved_at) >= ZAPPI_LIVENESS_SAVE_SECONDS
        if online_now == self.zappi_liveness_saved_online and not due:
            return
        current = {device_id: when for device_id, when in self.zappi_last_online.items() if (now - when) < self.zappi_offline_grace}
        try:
            if await self.storage.save(MYENERGI_STORAGE_MODULE, MYENERGI_ZAPPI_LIVENESS, {"last_online": current}) is False:
                raise OSError("storage refused the save")
        except Exception as exc:
            self.log("Warn: myenergi: could not save when each Zappi was last online, a restart may cost an offline Zappi its car early: {}".format(exc))
            return
        self.zappi_liveness_saved_online = online_now
        self.zappi_liveness_saved_at = now

    async def load_control_modes(self):
        """Restore the saved Zappi modes from storage - called once control has been decided.

        With control off and nothing held, modes left over from an earlier session are dropped:
        restored months later they would no longer be where the user left the Zappi. While a Zappi
        is still held they are kept, as releasing it needs them (#5788).
        """
        if self.storage is None:
            return
        try:
            saved = await self.storage.load(MYENERGI_STORAGE_MODULE, MYENERGI_CONTROL_MODES)
        except Exception as exc:
            self.log("Warn: myenergi: could not read the Zappi modes to restore on release: {}".format(exc))
            return
        modes = saved.get("modes") if isinstance(saved, dict) else None
        if not isinstance(modes, dict) or not modes:
            return
        if self.charger_control_active or self.charger_control_state:
            self.control_saved_modes = {str(device_id): mode for device_id, mode in modes.items()}
        else:
            await self.save_control_modes()

    @writes
    async def charger_control_release_one(self, device, charge):
        """Hand a held Zappi back, restoring the mode it had before Predbat took over.

        Falls back to Eco+ when nothing was saved, or a device reported a mode neither API
        accepts back, so that Zappi lands somewhere useful rather than being left Stopped.
        A saved Stopped is the user's own choice - the modes survive a restart, see
        save_control_modes() - and is restored like any other.
        """
        # Read, not popped: if the command fails the release is retried next cycle, and must
        # still know where to put the Zappi back
        mode = self.control_saved_modes.get(device.device_id)
        if mode not in ZAPPI_MODE_TO_CLOUD:
            mode = ZAPPI_MODE_RELEASE
        self.log("Info: myenergi: releasing {} back to {}".format(device.name, mode))
        await self.transport.set_mode(device, mode)
        # Only once it has gone through: a Zappi taken back later must snapshot its mode afresh
        if self.control_saved_modes.pop(device.device_id, None) is not None:
            await self.save_control_modes()

    @writes
    async def charger_control_hand_to_octopus(self, device, charge):
        """Hand a Zappi to Octopus in the mode it had before Predbat took over, but never Fast.

        Fast would start a grid charge outside Octopus's dispatches; Eco+ in its place only
        diverts surplus solar.
        """
        mode = self.control_saved_modes.get(device.device_id)
        if mode not in ZAPPI_MODE_TO_CLOUD or mode == ZAPPI_MODE_CHARGING:
            mode = ZAPPI_MODE_RELEASE
        self.log("Info: myenergi: handing {} to Octopus in {}".format(device.name, mode))
        await self.transport.set_mode(device, mode)
        if self.control_saved_modes.pop(device.device_id, None) is not None:
            await self.save_control_modes()

    async def charger_control_release(self):
        """Release every held Zappi, then forget every saved mode.

        Cleared only once the whole release has gone through, so a failed command keeps what
        the retry needs. Cleared entirely rather than per Zappi, so a mode saved ahead of a
        command that was refused cannot outlive the release and block a fresh snapshot later.
        """
        await super().charger_control_release()
        if self.control_saved_modes:
            self.control_saved_modes = {}
            await self.save_control_modes()

    def charger_control_can_force_hold(self, device):
        """Can a Zappi be force-held off for a slot cancelled for an export: set Stopped, with automatic configuration on.

        Automatic configuration is what gives each Zappi its car, as for Predbat-led control, so without it a slot
        cancelled for one car could hold off a Zappi another car is on.
        """
        return bool(self.automatic and self.automatic_zappi)

    def force_hand_back_mode(self, saved):
        """The mode a force hold hands a Zappi back in: the one it had, but Eco+ for Fast or one neither API accepts back.

        Fast would start a grid charge outside Octopus's dispatches. None when there is nothing to put back: the hold
        recorded nothing, or the Zappi was already Stopped, which is the user's own choice.
        """
        mode = saved.get("mode")
        if mode is None or mode == ZAPPI_MODE_STOPPED:
            return None
        if mode not in ZAPPI_MODE_TO_CLOUD or mode == ZAPPI_MODE_CHARGING:
            return ZAPPI_MODE_RELEASE
        return mode

    @writes
    async def charger_control_force_pause(self, device, saved):
        """Take one step towards stopping a force-held Zappi: record its mode, then set it Stopped.

        The first call only records that, so it is saved before the mode is changed and the hand-back puts back the
        mode the Zappi had. A Zappi this poll did not read is left for the next cycle.
        """
        if not self.charger_control_connected(device):
            raise ChargerControlDeferred()
        if not isinstance(saved, dict) or "mode" not in saved:
            return {"mode": device.mode}
        if device.mode != ZAPPI_MODE_STOPPED:
            self.log("Info: myenergi: setting {} to {} for a hold for an export".format(device.name, ZAPPI_MODE_STOPPED))
            await self.transport.set_mode(device, ZAPPI_MODE_STOPPED)
        return saved

    def charger_control_force_stopped(self, device, saved):
        """Is a force-held Zappi confirmed stopped: read this poll and Stopped."""
        return self.charger_control_connected(device) and device.mode == ZAPPI_MODE_STOPPED

    @writes
    async def charger_control_force_resume(self, device, saved):
        """Take one step towards handing back a force-held Zappi: put back the mode it had (Eco+ for Fast)."""
        mode = self.force_hand_back_mode(saved)
        if mode is None:
            return
        if not self.charger_control_connected(device):
            raise ChargerControlDeferred()
        if device.mode != mode:
            self.log("Info: myenergi: handing {} back in {} after its hold for an export".format(device.name, mode))
            await self.transport.set_mode(device, mode)

    async def charger_control_force_handed_back(self, device, saved):
        """Is the hand-back confirmed: nothing of the hold's to undo, or read this poll and no longer Stopped."""
        if self.force_hand_back_mode(saved) is None:
            return True
        return self.charger_control_connected(device) and device.mode != ZAPPI_MODE_STOPPED

    def boost_amount_for(self, device):
        """Return the currently selected boost amount for a device."""
        default = DEFAULT_ZAPPI_BOOST_KWH if device.kind == DEVICE_KIND_ZAPPI else DEFAULT_EDDI_BOOST_MINUTES
        return self.boost_amounts.get(device.device_id, default)

    def eddi_pause_minutes(self):
        """Read a daily half-open pause, failing closed on malformed settings."""
        values = []
        for name in ("eddi_pause_start", "eddi_pause_end"):
            try:
                value = datetime.strptime(self.get_arg(name), "%H:%M:%S")
            except (TypeError, ValueError):
                return None
            if value.minute % 5 or value.second:
                return None
            values.append(value.hour * 60 + value.minute)
        return tuple(values)

    def automatic_eddi_device(self):
        """Only direct single-diverter accounts have an unambiguous timed target."""
        units = [d for d in self.devices.values() if d.kind == DEVICE_KIND_EDDI]
        if self.automatic and self.automatic_eddi and self.auth_method_config == "direct" and len(units) == 1:
            return units[0]
        return None

    def eddi_ready(self, now):
        """The plan and the writer require the same live device and permission."""
        unit = self.automatic_eddi_device()
        return bool(
            unit
            and unit.online
            and self.enable_controls is True
            and self.charge_window_controlled
            and unit.reported_at
            and -30 <= now.timestamp() - unit.reported_at.timestamp() < 180
            and now.timestamp() >= self.eddi_hold_until
            and not self.get_arg("iboost_smart", False)
        )

    @writes
    async def eddi_tick(self, devices, now):
        """Publish one serial-free reading and consume at most one bounded boost per plan slot."""
        units = [d for d in devices if d.kind == DEVICE_KIND_EDDI]
        if len(units) != 1:
            return
        device = units[0]
        fresh = device.reported_at is not None and -30 <= now.timestamp() - device.reported_at.timestamp() < 180
        # A confirmed boost that disappears early may have been stopped by the owner.
        if fresh and self.eddi_active_until and device.reported_at.timestamp() > self.eddi_started_at:
            if device.boost_active:
                self.eddi_confirmed = True
            elif self.eddi_confirmed and device.reported_at.timestamp() < self.eddi_active_until - 15:
                self.eddi_hold_until = self.eddi_window_end
                self.eddi_active_until = 0
        supported = self.automatic_eddi_device() is device and self.eddi_ready(now)
        attrs = {"friendly_name": "Eddi hot water", "power_w": device.power_w, "probe_1": device.temp_1, "probe_2": device.temp_2, "boost": device.boost_active, "can_boost": supported}
        attrs["reported_at"] = device.reported_at.isoformat() if device.reported_at else None
        self.dashboard_item(self.prefix + ".eddi", state=device.status if fresh else "unavailable", attributes=attrs, app="myenergi")
        request = self.eddi_request
        if not (supported and request and self.get_arg("eddi_charge", False) is True):
            return
        slot, device_id, pause, budget, remaining = request
        if device.device_id != device_id or slot == self.eddi_attempt or self.queued_events or pause != self.eddi_pause_minutes():
            return
        age = now.timestamp() - slot.timestamp()
        start, end = pause
        if slot.minute % 5 or slot.second or slot.microsecond or not 0 <= age < 300 or (now.hour * 60 + now.minute - start) % 1440 < (end - start) % 1440:
            return
        # An existing scheduled or manual boost is never cancelled or extended.
        # Avoid retries on ambiguous transport errors or an owner stopping a boost.
        self.eddi_attempt = slot
        if not device.online or device.status != "Paused" or not device.heater_one_idle or device.boost_active or device.boost_remaining_mins:
            return
        minutes = min(int((min(5, remaining) * 60 - age) // 60), budget)
        if minutes > 0 and request is self.eddi_request:
            self.eddi_confirmed = False
            self.eddi_started_at = now.timestamp()
            self.eddi_active_until = self.eddi_started_at + minutes * 60
            self.eddi_window_end = slot.timestamp() + remaining * 60
            await self.transport.send_boost(device, minutes)

    async def run(self, seconds, first):
        """Process queued control events, then poll and publish."""
        if first:
            self.log("Info: myenergi: starting with the {} transport".format(self.auth_method_config))
        if not self.transport:
            return False

        if self.auth_method == "oauth":
            if not await self.check_and_refresh_oauth_token():
                return False

        refresh = False
        while self.queued_events:
            handler, *event_args = self.queued_events.pop(0)
            try:
                await handler(*event_args)
            except MyEnergiError as exc:
                self.log("Warn: myenergi: control failed: {}".format(exc))
            refresh = True

        if first or refresh or (seconds % self.poll_seconds) == 0:
            try:
                devices = await self.transport.fetch_devices()
            except MyEnergiAuthError as exc:
                # The proactive refresh above only covers a token that has reached its
                # stated expiry. A token revoked before then wedges the component until
                # restart unless the 401 itself triggers a refresh, so retry the poll
                # once behind one, as fox.py, deye.py and solis.py do.
                devices = await self._retry_poll_after_refresh(exc)
                if devices is None:
                    return False
            except MyEnergiError as exc:
                self.log("Warn: myenergi: poll failed: {}".format(exc))
                return False
            if devices:
                now = time.time()
                if not self.zappi_liveness_loaded:
                    # Before the first liveness update, so a Zappi offline at start-up is judged on when it was last online
                    await self.load_zappi_liveness(now)
                self.devices = self.update_device_liveness(devices, now)
                await self.save_zappi_liveness(now)
                self.log_zappi_liveness()
                if first:
                    # Before the first publish: the switch has to carry its restored state
                    # from the start, or a restart with control switched off would show it
                    # on for a cycle and then flip, looking like Predbat taking control back
                    await self.charger_control_load_enabled()
                    self.enable_control()
                    await self.load_control_modes()
                await self.publish_data()
                if not refresh:
                    try:
                        await self.eddi_tick(devices, self.now_utc_exact)
                    except MyEnergiError as exc:
                        self.log("Warn: myenergi: Eddi boost unconfirmed: {}".format(exc))
                if self.automatic and not self._auto_configured:
                    self.automatic_config()
                    self._auto_configured = True
                elif self.automatic and self.wiring_changed():
                    # Configuration otherwise only happens once per process (#4648), so without this a Zappi that dies
                    # mid-session would keep its car, and a Zappi or Eddi brought back or added would get none until a restart
                    eddi = self.wired_eddi()
                    self.log(
                        "Info: myenergi: the live devices changed (Zappis {} to {}, Eddi {} to {}), re-wiring".format(self.wired_zappi_ids, [device.device_id for device in self.controlled_zappis()], self.wired_eddi_id, eddi.device_id if eddi else None)
                    )
                    self.automatic_config()
                # Whether or not control is on: with myenergi_zappi_control since turned off, a Zappi an
                # earlier session stopped is still released (#5788). Not with myenergi_enable_controls off,
                # which means Predbat must not write to the Zappi at all
                if self.enable_controls:
                    try:
                        await self.charger_control_tick(self.now_utc_exact)
                    except MyEnergiError as exc:
                        # myenergi can refuse a mode for reasons Predbat cannot see - nothing
                        # plugged in, a fault on the charger. Monitoring still succeeded, so
                        # this is a warning rather than a failed cycle. Nothing is recorded as
                        # set, so the next cycle tries again.
                        self.log("Warn: myenergi: Zappi charge control failed: {}".format(exc))
            elif first:
                self.log("Warn: myenergi: connected but no Zappi or Eddi devices were found")
            # Stamped only by a cycle that actually polled, so the health check reflects
            # real API contact. poll_seconds is capped at MAX_POLL_SECONDS for exactly
            # this reason - see the comment there.
            self.update_success_timestamp()
        # Every cycle, polled or not, outside the first-only work above: a report that failed to file
        # is retried on the next run() rather than the next poll - see ComponentBase.refresh_discovery()
        self.refresh_discovery()
        return True

    async def _retry_poll_after_refresh(self, exc):
        """Refresh the OAuth token after a 401 and poll once more. Returns devices, or None on failure."""
        if self.auth_method != "oauth" or not await self.handle_oauth_401():
            self.log("Warn: myenergi: poll failed: {}".format(exc))
            return None
        try:
            return await self.transport.fetch_devices()
        except MyEnergiError as retry_exc:
            self.log("Warn: myenergi: poll failed again after refreshing the token: {}".format(retry_exc))
            return None

    def device_for_entity(self, entity_id):
        """Find the device an entity belongs to, or None when it is not known.

        The trailing underscore anchors the match to a whole prefix, so a serial that
        is a prefix of another device's serial cannot claim the other one's entities.
        """
        for device in self.devices.values():
            if "{}_".format(self.entity_prefix(device)) in entity_id:
                return device
        return None

    async def switch_event(self, entity_id, service):
        """Queue a switch service call for the run loop."""
        if not self.enable_controls:
            return
        self.queued_events.append((self.switch_event_handler, entity_id, service))

    async def number_event(self, entity_id, value):
        """Queue a number change for the run loop."""
        if not self.enable_controls:
            return
        self.queued_events.append((self.number_event_handler, entity_id, value))

    async def number_event_handler(self, entity_id, value):
        """Record a new boost amount for the device the entity belongs to.

        Guarded on the entity suffix, symmetrically with switch_event_handler: without
        it any future number.{prefix}_* entity would be read as a boost amount and
        clamped into boost_amounts purely because it belongs to a known device.
        """
        if not entity_id.endswith(("_boost_energy", "_boost_minutes")):
            return
        device = self.device_for_entity(entity_id)
        if not device:
            return
        if device.kind == DEVICE_KIND_ZAPPI:
            amount = int(_to_float(value, DEFAULT_ZAPPI_BOOST_KWH))
            amount = max(BOOST_ENERGY_MIN, min(BOOST_ENERGY_MAX, amount))
        else:
            amount = int(_to_float(value, DEFAULT_EDDI_BOOST_MINUTES))
            amount = max(BOOST_MINUTES_MIN, min(BOOST_MINUTES_MAX, amount))
        self.boost_amounts[device.device_id] = amount

    @writes
    async def switch_event_handler(self, entity_id, service):
        """Send or cancel a boost in response to the boost switch.

        Returns whether the command was actually issued and accepted, so a rejection
        surfaces as the run loop's "control failed" warning instead of being logged as
        a success that the next poll silently contradicts.
        """
        if not self.enable_controls:
            return False
        if entity_id.endswith("_myenergi_zappi_control"):
            await self.charger_control_set_enabled(service == "turn_on")
            return True
        if await self.charger_control_guest_event(entity_id, service):
            return True
        if not entity_id.endswith("_boost"):
            return False
        device = self.device_for_entity(entity_id)
        if not device:
            self.log("Warn: myenergi: no known device for {}".format(entity_id))
            return False

        if service == "turn_on":
            # myenergi rejects a boost unless the Zappi is in one of the green modes
            if device.kind == DEVICE_KIND_ZAPPI and device.mode not in ZAPPI_BOOSTABLE_MODES:
                self.log("Warn: myenergi: cannot boost {} while it is in {} mode - boost needs Eco or Eco+".format(device.name, device.mode))
                return False
            amount = self.boost_amount_for(device)
            self.log("Info: myenergi: boosting {} by {}".format(device.name, amount))
            return await self.transport.send_boost(device, amount)
        if service == "turn_off":
            self.log("Info: myenergi: cancelling boost on {}".format(device.name))
            return await self.transport.cancel_boost(device)
        return False

    async def publish_data(self):
        """Publish every known device as Predbat entities."""
        if self.charger_control_active:
            # Published only when control could actually act on it. Gating on the config
            # key alone would leave a switch reading "on" for a feature that cannot run -
            # monitor-only mode, or automatic configuration off - and making that switch
            # merely respond to a toggle would keep it live without making it honest.
            self.dashboard_item(
                "switch.{}_myenergi_zappi_control".format(self.prefix),
                state="on" if self.charger_control_enabled else "off",
                attributes=myenergi_attribute_table["zappi_control"],
                app="myenergi",
            )
            self.charger_control_publish_guest("myenergi")
        for device in self.devices.values():
            prefix = self.entity_prefix(device)
            self.dashboard_item("sensor.{}_status".format(prefix), state=device.status, attributes=myenergi_attribute_table["status"], app="myenergi")
            self.dashboard_item("sensor.{}_power".format(prefix), state=device.power_w, attributes=myenergi_attribute_table["power"], app="myenergi")
            self.dashboard_item("sensor.{}_session_energy".format(prefix), state=device.session_energy_kwh, attributes=myenergi_attribute_table["session_energy"], app="myenergi")
            self.dashboard_item("switch.{}_boost".format(prefix), state="on" if device.boost_active else "off", attributes=myenergi_attribute_table["boost"], app="myenergi")

            if device.kind == DEVICE_KIND_ZAPPI:
                self.dashboard_item("sensor.{}_mode".format(prefix), state=device.mode, attributes=myenergi_attribute_table["mode"], app="myenergi")
                self.dashboard_item("sensor.{}_plug_status".format(prefix), state=device.plug_status, attributes=myenergi_attribute_table["plug_status"], app="myenergi")
                self.dashboard_item("binary_sensor.{}_plugged".format(prefix), state=self.plugged_state(device), attributes=myenergi_attribute_table["plugged"], app="myenergi")
                self.dashboard_item("binary_sensor.{}_charging".format(prefix), state="on" if device.status == STATUS_CHARGING else "off", attributes=myenergi_attribute_table["charging"], app="myenergi")
                self.dashboard_item("number.{}_boost_energy".format(prefix), state=self.boost_amount_for(device), attributes=myenergi_attribute_table["boost_energy"], app="myenergi")
            else:
                self.dashboard_item("number.{}_boost_minutes".format(prefix), state=self.boost_amount_for(device), attributes=myenergi_attribute_table["boost_minutes"], app="myenergi")
                if device.temp_1 is not None:
                    self.dashboard_item("sensor.{}_temp_1".format(prefix), state=device.temp_1, attributes=myenergi_attribute_table["temp_1"], app="myenergi")
                if device.temp_2 is not None:
                    self.dashboard_item("sensor.{}_temp_2".format(prefix), state=device.temp_2, attributes=myenergi_attribute_table["temp_2"], app="myenergi")


# myenergi accepts a command before the device reports it, so a read-back fired straight
# after one still shows the old state. Long enough for the change to land, short enough
# that a boost/cancel test is not a chore to sit through.
COMMAND_SETTLE_SECONDS = 8


def print_device_table(devices):  # pragma: no cover
    """Print the device summary table, for the poll and for a command read-back alike."""
    print("{:<12} {:<10} {:<16} {:<10} {:>10} {:>12}".format("DEVICE", "KIND", "STATUS", "MODE", "POWER W", "SESSION kWh"))
    for device in devices:
        print("{:<12} {:<10} {:<16} {:<10} {:>10.0f} {:>12.2f}".format(device.device_id, device.kind, device.status, device.mode, device.power_w, device.session_energy_kwh))


async def confirm_command(component, device_id):  # pragma: no cover
    """Re-poll after a command and show the device's new state, so one run proves the effect.

    Reads through the transport rather than run(), which would republish every entity and
    bury the two lines that matter.
    """
    print("\nWaiting {}s for the device to report the change...".format(COMMAND_SETTLE_SECONDS))
    await asyncio.sleep(COMMAND_SETTLE_SECONDS)
    devices = await component.transport.fetch_devices()
    device = next((item for item in devices if item.device_id == device_id), None)
    if not device:
        print("{} is no longer in the poll response".format(device_id))
        return
    print_device_table([device])
    remaining = ", {} minutes remaining".format(device.boost_remaining_mins) if device.boost_remaining_mins else ""
    print("Boost active: {}{}".format(device.boost_active, remaining))


async def run_myenergi_cli(args):  # pragma: no cover
    """Run one myenergi poll, and optionally a boost command, against the live API."""
    mock_base = MockBase()
    arg_dict = {
        "auth_method": "oauth" if (args.token or args.token_hash) else "direct",
        "hub_serial": args.hub_serial,
        "api_key": args.api_key,
        "key": args.token,
        "token_hash": args.token_hash,
        # On by default, as it is in apps.yaml, so a harness run shows the car_charging_energy,
        # car_charging_planned, car_charging_now and iboost_energy_today wiring a real run would set up - that
        # mapping is most of what there is to check before trusting the component with a car.
        "automatic": not args.no_automatic,
        "enable_controls": True,
    }
    # A real discovery coordinator: the chargers are configured only through it
    harness = CoordinatorHarness(mock_base)
    component = MyEnergiAPI(mock_base, **arg_dict)
    component.component_name = "myenergi"
    harness.register("myenergi", component)
    if not component.transport:
        print("No usable credentials - pass --hub-serial and --api-key, or --token/--token-hash")
        return

    print("Connecting with the {} transport...".format(component.auth_method_config))
    await component.transport.connect()

    # One whole component cycle, as the other harnesses do, rather than a bare
    # fetch_devices(): publishing is part of run(), so a raw fetch shows the readings but
    # none of the sensors, switches and numbers a real run creates - which is exactly what
    # this harness is used to check before wiring the component into apps.yaml.
    print("Running one poll cycle...")
    if not await component.run(0, True):
        print("The poll cycle failed - see the messages above")
        return
    devices = sorted(component.devices.values(), key=lambda item: item.serial)
    if not devices:
        print("No Zappi or Eddi devices found")
        return

    print("")

    if args.raw:
        for device in devices:
            print(device)
    else:
        print_device_table(devices)

    # The three supply modes Predbat-led charge control drives a Zappi between, so the
    # same commands the component issues can be exercised by hand against a live charger.
    mode = None
    if args.start_charge:
        mode = ZAPPI_MODE_CHARGING
    elif args.stop_charge:
        mode = ZAPPI_MODE_STOPPED
    elif args.release:
        mode = ZAPPI_MODE_RELEASE
    if mode:
        zappi = next((item for item in devices if item.kind == DEVICE_KIND_ZAPPI), None)
        if not zappi:
            print("No Zappi found to control")
            return
        print("\nSetting {} to {}...".format(zappi.name, mode))
        await component.transport.set_mode(zappi, mode)
        await confirm_command(component, zappi.device_id)
        return

    target_kind = args.boost or args.cancel_boost
    if target_kind:
        device = next((item for item in devices if item.kind == target_kind), None)
        if not device:
            print("No {} device found to control".format(target_kind))
            return
        if args.boost:
            print("\nBoosting {} by {}...".format(device.name, args.amount))
            await component.transport.send_boost(device, args.amount)
        else:
            print("\nCancelling boost on {}...".format(device.name))
            await component.transport.cancel_boost(device)
        await confirm_command(component, device.device_id)


def main():  # pragma: no cover
    """Main function for command line execution."""
    parser = argparse.ArgumentParser(description="Test the myenergi API")
    parser.add_argument("--hub-serial", action="store", default=None, help="myenergi hub serial number (direct transport)")
    parser.add_argument("--api-key", action="store", default=None, help="myenergi API key from myaccount.myenergi.com (direct transport)")
    parser.add_argument("--token", action="store", default=None, help="myenergi OAuth access token (cloud transport)")
    parser.add_argument("--token-hash", action="store", default=None, help="myenergi OAuth token hash for refresh (cloud transport)")
    parser.add_argument("--boost", choices=SUPPORTED_KINDS, default=None, help="Send a boost to the first matching device")
    parser.add_argument("--cancel-boost", choices=SUPPORTED_KINDS, default=None, help="Cancel a boost on the first matching device")
    parser.add_argument("--amount", type=int, default=DEFAULT_ZAPPI_BOOST_KWH, help="Boost amount: kWh for a Zappi, minutes for an Eddi")
    # The mode actions are mutually exclusive, and are the same three commands Predbat-led
    # charge control issues - --release is what a hand-back does, and is how to undo --stop-charge
    charge_group = parser.add_mutually_exclusive_group()
    charge_group.add_argument("--start-charge", action="store_true", help="Put the first Zappi in {} to charge now, as a planned window does".format(ZAPPI_MODE_CHARGING))
    charge_group.add_argument("--stop-charge", action="store_true", help="Put the first Zappi in {}, as being outside a planned window does".format(ZAPPI_MODE_STOPPED))
    charge_group.add_argument("--release", action="store_true", help="Put the first Zappi back in {}, as releasing it does".format(ZAPPI_MODE_RELEASE))
    parser.add_argument("--no-automatic", action="store_true", help="Skip the automatic configuration of car_charging_energy, car_charging_planned, car_charging_now and iboost_energy_today")
    parser.add_argument("--raw", action="store_true", help="Print the full normalised device records")

    args = parser.parse_args()
    asyncio.run(run_myenergi_cli(args))


if __name__ == "__main__":
    main()
