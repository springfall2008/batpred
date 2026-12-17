# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Hypervolt EV charger cloud API library.
# Hypervolt publishes no API: this is the one the Home Assistant custom integration
# gndean/home-assistant-hypervolt-charger uses, reimplemented here over aiohttp.
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""Hypervolt EV charger integration.

Monitors every charger on a Hypervolt account over its websockets, wires them into
Predbat's car charging inputs, exposes charge, current and mode controls, and can stop
and start each charger from Predbat's own car charging plan.
"""

import argparse
import asyncio
import copy
import getpass
import json
import math
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Union

import aiohttp

from car_charger_control import CarChargerControl, ChargerControlDeferred, parse_control_setting
from component_base import ComponentBase, new_http_session, writes
from utils import in_car_plan_window, is_entity_id
from const import PREDBAT_MAX_CARS
from coordinator import charger_with_stub_car
from predbat_metrics import record_api_call

HYPERVOLT_TOKEN_URL = "https://kc.prod.hypervolt.co.uk/realms/retail-customers/protocol/openid-connect/token"
HYPERVOLT_API_URL = "https://api.hypervolt.co.uk/"
HYPERVOLT_WS_URL = "wss://api.hypervolt.co.uk/ws/charger/{}/"
HYPERVOLT_ORIGIN = "https://hypervolt.co.uk"
# The client Hypervolt issued for the Home Assistant integration; see the design's risks section
HYPERVOLT_CLIENT_ID = "home-assistant"
HYPERVOLT_SCOPE = "openid profile email offline_access"
USER_AGENT = "Predbat"

API_TIMEOUT = 30
# Refresh the access token once it has less than this left, or less than half its life for a short-lived token
TOKEN_MARGIN_SECONDS = 600
# Token lifetime assumed when the sign in reply does not say (Keycloak's default)
DEFAULT_TOKEN_LIFE_SECONDS = 300

# Seconds to wait for the reply to a command
COMMAND_TIMEOUT_SECONDS = 10
# Request ids remembered for matching replies; older ones are dropped
MAX_SENT_IDS = 50

MIN_CURRENT_A = 6
MAX_CURRENT_A = 32
# ev_power under this fraction of true_milli_amps x voltage is taken as a stale reading (seen at the start of a charge),
# once current x voltage is at least the minimum - below it a noisy current reading could invent power
EV_POWER_TRUST_FRACTION = 0.5
EV_POWER_MIN_MEASURED_W = 500

# Websocket reconnect back-off, as the Home Assistant integration uses
BACKOFF_MIN_SECONDS = 3
BACKOFF_MAX_START_SECONDS = 12
BACKOFF_GROWTH = 1.7
BACKOFF_CAP_SECONDS = 300
# Messages on one connection before it counts as good and the back-off resets
BACKOFF_RESET_MESSAGES = 4
# aiohttp pings the socket this often so a dead connection is noticed
WS_HEARTBEAT_SECONDS = 30

HYPERVOLT_STORAGE_MODULE = "hypervolt"
HYPERVOLT_CONTROL_STATE = "control_state"

# The charger list is re-read this often, to pick up a charger added to the account
CHARGER_LIST_SECONDS = 30 * 60

# A charger with no message for this long is stale (published, but skipped by control), and at twice this reconnected
STALE_SECONDS = 240
# A quiet charger is probed well before it goes stale, so its answer arrives in time
PROBE_SECONDS = STALE_SECONDS // 2
# Sign in back-off after a refused password, so old credentials cannot lock the account
AUTH_BACKOFF_MIN_SECONDS = 120
AUTH_BACKOFF_MAX_SECONDS = 3600

RELEASE_STATES = ("default", "released")
LOCK_STATES = ("unlocked", "pending_lock", "locked")
PILOT_STATES = ("A", "B", "C")
CHARGE_MODES = ["boost", "eco", "super_eco"]
CHARGE_MODE_BATTERY_SAFE = "super_eco_battery_safe"
# The charger feature that adds the Battery Safe mode
FEATURE_BATTERY_SAFE = "home-battery-drain-prevention"

# Updated V2 firmware reports a short version such as "1" or "1.0" and speaks the V3 API
UPDATED_V2_FIRMWARE_MAX_LEN = 7


class HypervoltError(Exception):
    """Base class for every Hypervolt failure."""


class HypervoltAuthError(HypervoltError):
    """The credentials were rejected."""


class HypervoltApiError(HypervoltError):
    """A call failed for any reason other than the credentials."""


class HypervoltRefusedError(HypervoltApiError):
    """The charger answered a command with an error."""


class HypervoltDisconnectedError(HypervoltApiError):
    """There was no authenticated socket, so the command was never sent."""


class HypervoltTimeoutError(HypervoltApiError):
    """A command had no reply in time."""


def charger_sort_key(charger_id):
    """Sort key putting numeric charger ids in numeric order, ahead of any that are not numbers."""
    text = str(charger_id)
    return (0, int(text), "") if text.isdigit() else (1, 0, text)


def _to_float(value):
    """A finite float, or None when the value is missing or not a number."""
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _session_key(value):
    """
    A session id in one form, so 5, 5.0 and "5" are the same session: an int as it is, digit text as an int, another
    number as an int when whole (a float when not), anything else as its text. None for no session id: None, a bool,
    empty text, "null" or "none".
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text == "" or text.lower() in ("null", "none"):
        return None
    if text.lstrip("+-").isdigit():
        try:
            return int(text)
        except ValueError:
            pass  # e.g. "+-5" or a superscript digit: not a whole number after all
    number = _to_float(value)
    if number is not None:
        return int(number) if number.is_integer() else number
    return text


@dataclass
class HypervoltCharger:
    """One charger's state, built up from the messages its websockets carry."""

    charger_id: str
    model: str = ""
    name: str = ""
    firmware_version: Optional[str] = None
    api_version: int = 2
    release_state: Optional[str] = None
    charging: bool = False
    pilot_status: Optional[str] = None
    power_w: float = 0.0
    session_id: Optional[Union[int, float, str]] = None  # as _session_key() gives it
    # None while unknown: at start-up, and from the first session id seen since start-up until a message carries its watt_hours,
    # so a restart mid-session never publishes 0 (#6285)
    session_energy_kwh: Optional[float] = None
    max_current_a: Optional[int] = None
    charge_mode: Optional[str] = None
    features: list = field(default_factory=list)
    lock_state: Optional[str] = None
    # Epoch seconds of the last message from either socket
    last_message: float = 0.0
    # Session messages renew last_message but cannot confirm a permission change.
    permission_at: Optional[float] = None
    # A session/power update cannot confirm or contradict a manual pause.
    awaiting_pause_snapshot: bool = False


def apply_snapshot(charger, items):
    """Fold a sync.snapshot or sync.apply body - a list of single-key objects - into a charger. Bad items are skipped."""
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("release_state") in RELEASE_STATES:
            charger.release_state = item["release_state"]
            charger.permission_at = time.time()
            charger.awaiting_pause_snapshot = False
        if item.get("lock_state") in LOCK_STATES:
            charger.lock_state = item["lock_state"]
        if "max_current" in item:
            milliamps = _to_float(item["max_current"])
            if milliamps is not None:
                charger.max_current_a = int(round(milliamps / 1000.0))
        if item.get("solar_mode") in CHARGE_MODES + [CHARGE_MODE_BATTERY_SAFE]:
            charger.charge_mode = item["solar_mode"]
        if isinstance(item.get("features"), list):
            charger.features = list(item["features"])


def apply_session(charger, result):
    """Fold a session message into a charger: charging, power and the session's energy."""
    if not isinstance(result, dict):
        return
    if "charging" in result:
        charger.charging = bool(result["charging"])
    if not charger.charging:
        charger.power_w = 0.0
    else:
        metered = _to_float(result.get("ev_power"))
        milliamps = _to_float(result.get("true_milli_amps"))
        voltage = _to_float(result.get("voltage"))
        measured = milliamps * voltage / 1000.0 if milliamps is not None and voltage is not None else None
        if metered is not None and (measured is None or measured < EV_POWER_MIN_MEASURED_W or metered >= measured * EV_POWER_TRUST_FRACTION):
            charger.power_w = metered
        elif measured is not None:
            # A V3 charger reports ev_power as 0 or 3 W for the first few messages of a charge while
            # true_milli_amps and voltage already show ~30 A at 231 V, so current x voltage wins then
            charger.power_w = measured
        # A message with neither leaves the last power alone
    session = _session_key(result.get("session"))
    if session is not None and session != charger.session_id:
        # A new session: its energy starts again from whatever this message says.
        # The first session id seen since start-up may be a session already part-way through, so its energy is unknown until watt_hours arrives,
        # and energy held from earlier messages without a session id can't be carried into it either. A null session id is not a new session,
        # and ids are compared in one form (_session_key), so 5, 5.0 and "5" are the same session
        charger.session_energy_kwh = 0.0 if charger.session_id is not None else None
        charger.session_id = session
    watt_hours = _to_float(result.get("watt_hours"))
    if watt_hours is not None:
        kwh = round(watt_hours / 1000.0, 3)
        if charger.session_energy_kwh is None or (charger.api_version >= 3 and session is None and kwh < charger.session_energy_kwh):
            # Unknown until now, or on V3, which sends no session id, a drop in watt_hours: a session ended and a new one started
            charger.session_energy_kwh = kwh
        else:
            # The session's maximum, so the sensor only ever rises within a session
            charger.session_energy_kwh = max(charger.session_energy_kwh, kwh)


def apply_pilot(charger, result):
    """Fold a get.pilot_status message into a charger: A unplugged, B plugged in, C charging."""
    if isinstance(result, dict) and result.get("pilot_status") in PILOT_STATES:
        charger.pilot_status = result["pilot_status"]


def apply_plugncharge(charger, result):
    """Fold a plugncharge.get reply ({"applied": mode}) or plugncharge.set reply ({"mode": mode, "applied": bool}) into a charger."""
    if not isinstance(result, dict):
        return
    applied = result.get("applied")
    if isinstance(applied, bool):
        if not applied:
            return
        mode = result.get("mode")
    elif isinstance(applied, str):
        mode = applied
    else:
        mode = result.get("mode")
    if mode in CHARGE_MODES + [CHARGE_MODE_BATTERY_SAFE]:
        charger.charge_mode = mode


def connected_state(charger):
    """binary_sensor.<prefix>_connected: the pilot status, or with none yet on while charging and unavailable otherwise."""
    if charger.pilot_status in ("B", "C"):
        return "on"
    if charger.pilot_status == "A":
        return "off"
    return "on" if charger.charging else "unavailable"


def plugged_state(charger):
    """binary_sensor.<prefix>_plugged: the cable alone, from the pilot status and never guessed from charging."""
    if charger.pilot_status in ("B", "C"):
        return "on"
    if charger.pilot_status == "A":
        return "off"
    return "unavailable"


def status_text(charger):
    """The status sensor's state: charging, disconnected, stopped, connected or unknown."""
    if charger.charging:
        return "charging"
    if charger.pilot_status == "A":
        return "disconnected"
    if charger.release_state == "released":
        return "stopped"
    if charger.pilot_status in ("B", "C"):
        return "connected"
    return "unknown"


def charge_mode_options(charger):
    """The charge modes this charger accepts."""
    if FEATURE_BATTERY_SAFE in (charger.features or []):
        return CHARGE_MODES + [CHARGE_MODE_BATTERY_SAFE]
    return list(CHARGE_MODES)


def is_stale(charger, now):
    """Has the charger sent nothing for longer than STALE_SECONDS."""
    return now - charger.last_message > STALE_SECONDS


def release_command(charge):
    """The command that lets a charger charge (True) or stops it (False): Hypervolt calls a stop a release."""
    return "sync.apply", {"release": not charge}


def max_current_command(amps):
    """The command that sets the maximum charging current, clamped to 6-32 A and sent in milliamps."""
    return "sync.apply", {"max_current": int(min(MAX_CURRENT_A, max(MIN_CURRENT_A, amps))) * 1000}


def charge_mode_command(api_version, mode):
    """The command that sets the charge mode: plugncharge.set on the V3 API, sync.apply solar_mode on the V2 API."""
    if api_version >= 3:
        return "plugncharge.set", {"mode": mode}
    return "sync.apply", {"solar_mode": mode}


def charger_major_version(charger_id):
    """The charger generation from its id: 12 hex digits is a V2, 16 a V3, and anything else is taken as a V3."""
    try:
        id_hex = "{:x}".format(int(str(charger_id)))
    except (TypeError, ValueError):
        return 3
    # Rounded up to whole bytes, as the Home Assistant integration does
    num_digits = (len(id_hex) + 1) // 2 * 2
    if num_digits == 12:
        return 2
    return 3


def charger_api_version(charger_id, firmware_version):
    """Which API a charger speaks: 3 for a V3, and for a V2 once its firmware shows it has been updated."""
    if charger_major_version(charger_id) >= 3:
        return 3
    if firmware_version is None:
        return 2
    if len(str(firmware_version).strip()) <= UPDATED_V2_FIRMWARE_MAX_LEN:
        return 3
    return 2


class Backoff:
    """Reconnect delays: a random 3-12 seconds, growing by 1.7 each time to a 300 second cap, until reset."""

    def __init__(self):
        """Start with no delay used."""
        self.delay = None

    def next(self):
        """The next delay in seconds."""
        if self.delay is None:
            self.delay = random.randint(BACKOFF_MIN_SECONDS, BACKOFF_MAX_START_SECONDS)  # nosec B311 - jitter, not security
        else:
            self.delay = min(BACKOFF_CAP_SECONDS, int(self.delay * BACKOFF_GROWTH))
        return self.delay

    def reset(self):
        """Start again from a short delay."""
        self.delay = None


class ChargerLink:
    """One charger's websockets: the open sockets, their reader tasks, and the requests awaiting a reply."""

    def __init__(self, charger_id, api_version):
        """Start with nothing open."""
        self.charger_id = charger_id
        self.api_version = api_version
        self.sync = None
        # The session/in-progress socket, open only while the charger speaks the V2 API
        self.session = None
        self.authenticated = False
        self.backoff = Backoff()
        self.tasks = []
        # Request id -> future, for commands whose caller is waiting on the reply
        self.pending = {}
        # Request id -> method, for every request sent, so a reply can be matched to what it answers
        self.sent = {}


def redact(message):
    """A copy of a message with the access token hidden, for logging."""
    if isinstance(message, dict) and isinstance(message.get("params"), dict) and "token" in message["params"]:
        message = copy.deepcopy(message)
        message["params"]["token"] = "********"
    return message


class HypervoltTransport:
    """Owns the Hypervolt tokens, the REST call, and the websockets to each charger."""

    def __init__(self, log, username, password, session_factory=None):
        """Store the credentials and start with no token or links."""
        self.log = log
        # Called for every HTTP session; the owning component passes its http_session
        self._session_factory = session_factory or new_http_session
        self.username = username
        self.password = password
        self.access_token = None
        self.refresh_token = None
        # Absolute expiry time, in epoch seconds
        self.token_expiry = 0
        self.token_margin = TOKEN_MARGIN_SECONDS
        # Readers reconnecting together share one sign in rather than racing with the same refresh token
        self.auth_lock = asyncio.Lock()
        self.links = {}
        self.chargers = {}
        # Charger id -> its entry from list_chargers(), for the model
        self.charger_info = {}
        self.message_counter = int(time.time() * 1000)
        # Set when a reconnect's sign in is refused: the readers stop until the component signs in again
        self.auth_failed = False
        self.closing = False
        # Replaced by the tests so back-off does not wait in real time
        self.sleep = asyncio.sleep
        # Called with ("<charger id> >>>" or "<charger id> <<<", message) for every message, token hidden
        self.raw_log: Optional[Callable[[str, dict], None]] = None

    def _clear_tokens(self):
        """Forget both tokens so the next call signs in from scratch."""
        self.access_token = None
        self.refresh_token = None
        self.token_expiry = 0

    def token_due(self):
        """Is the access token missing or within TOKEN_MARGIN_SECONDS of expiring."""
        return not self.access_token or self.token_expiry - self.token_margin <= time.time()

    async def _call(self, method, url, headers=None, data=None):
        """Perform one HTTP request and return (status, decoded JSON or None)."""
        try:
            async with self._session_factory() as session:
                async with session.request(method, url, headers=headers or {}, data=data, timeout=aiohttp.ClientTimeout(total=API_TIMEOUT)) as response:
                    status = response.status
                    try:
                        payload = await response.json(content_type=None)
                    except (ValueError, aiohttp.ContentTypeError):
                        payload = None
                    return status, payload
        except asyncio.TimeoutError as exc:
            record_api_call("hypervolt", success=False, reason="connection_error")
            raise HypervoltApiError("timed out calling {}".format(url)) from exc
        except aiohttp.ClientError as exc:
            record_api_call("hypervolt", success=False, reason="connection_error")
            raise HypervoltApiError("request to {} failed: {}".format(url, exc)) from exc

    async def _token_request(self, form):
        """Post one token request; store and return the access token, or raise HypervoltAuthError when refused."""
        status, payload = await self._call("POST", HYPERVOLT_TOKEN_URL, headers={"User-Agent": USER_AGENT}, data=form)
        if status in (400, 401, 403):
            record_api_call("hypervolt", success=False, reason="auth_error")
            raise HypervoltAuthError("Hypervolt refused the {} (HTTP {})".format("sign in" if form.get("grant_type") == "password" else "token refresh", status))
        if status < 200 or status >= 300:
            record_api_call("hypervolt", success=False, reason="server_error" if status >= 500 else "client_error")
            raise HypervoltApiError("HTTP {} from the Hypervolt sign in".format(status))
        try:
            self.access_token = payload["access_token"]
            self.refresh_token = payload.get("refresh_token", self.refresh_token)
            life = _to_float(payload.get("expires_in")) or DEFAULT_TOKEN_LIFE_SECONDS
            self.token_margin = min(TOKEN_MARGIN_SECONDS, life / 2.0)
            self.token_expiry = time.time() + life
        except (KeyError, TypeError, ValueError) as exc:
            self._clear_tokens()
            record_api_call("hypervolt", success=False, reason="decode_error")
            raise HypervoltApiError("unexpected sign in response from Hypervolt") from exc
        record_api_call("hypervolt", success=True)
        self.auth_failed = False
        return self.access_token

    async def authenticate(self, retry_refused=False):
        """Return a usable access token: reuse it, refresh it, or sign in. One sign in at a time.

        Once a password sign in has been refused, only a caller passing retry_refused (the
        component's run loop, which backs off) tries again; the readers get the refusal at once,
        so old credentials cannot be sent once per socket.
        """
        if not self.token_due():
            return self.access_token
        async with self.auth_lock:
            # Another caller may have renewed it while this one waited
            if not self.token_due():
                return self.access_token
            if self.auth_failed and not retry_refused:
                raise HypervoltAuthError("an earlier sign in was refused")
            try:
                return await self._renew_token()
            except HypervoltAuthError:
                self.auth_failed = True
                raise

    async def _renew_token(self):
        """Refresh the token, falling back to a password sign in."""
        if self.refresh_token:
            try:
                return await self._token_request({"client_id": HYPERVOLT_CLIENT_ID, "grant_type": "refresh_token", "refresh_token": self.refresh_token})
            except HypervoltAuthError:
                self.log("Info: hypervolt: the refresh token was rejected, signing in again")
        self._clear_tokens()
        return await self._token_request({"client_id": HYPERVOLT_CLIENT_ID, "grant_type": "password", "scope": HYPERVOLT_SCOPE, "username": self.username, "password": self.password})

    async def _get(self, path):
        """One authenticated GET, signing in again once if the token was revoked early."""
        for attempt in range(2):
            token = await self.authenticate()
            status, payload = await self._call("GET", HYPERVOLT_API_URL + path, headers={"Authorization": "Bearer {}".format(token), "Accept": "application/json", "User-Agent": USER_AGENT})
            if status in (401, 403) and attempt == 0:
                self._clear_tokens()
                continue
            if status in (401, 403):
                record_api_call("hypervolt", success=False, reason="auth_error")
                raise HypervoltAuthError("Hypervolt rejected the credentials for {}".format(path))
            if status < 200 or status >= 300:
                record_api_call("hypervolt", success=False, reason="server_error" if status >= 500 else "client_error")
                raise HypervoltApiError("HTTP {} from {}".format(status, path))
            if not isinstance(payload, dict):
                record_api_call("hypervolt", success=False, reason="decode_error")
                raise HypervoltApiError("unexpected response from {}".format(path))
            record_api_call("hypervolt", success=True)
            return payload
        raise HypervoltApiError("unreachable")  # pragma: no cover

    async def list_chargers(self):
        """Return the account's chargers, each a dict with id, model and adopted_at."""
        payload = await self._get("users/me?includes=chargers")
        chargers = [charger for charger in payload.get("chargers") or [] if isinstance(charger, dict) and charger.get("id") is not None]
        for charger in chargers:
            self.charger_info[str(charger["id"])] = charger
        return chargers

    def next_message_id(self):
        """A request id unique within this transport."""
        self.message_counter += 1
        return str(self.message_counter)

    def charger(self, charger_id):
        """The state record for a charger, made on first use."""
        charger_id = str(charger_id)
        if charger_id not in self.chargers:
            info = self.charger_info.get(charger_id, {})
            self.chargers[charger_id] = HypervoltCharger(charger_id, model=str(info.get("model") or ""), api_version=charger_api_version(charger_id, None))
        return self.chargers[charger_id]

    def on_message(self, charger_id, method, body):
        """Take a state message from a charger - a push, or the reply to a state request - into its record."""
        charger = self.charger(charger_id)
        charger.last_message = time.time()
        if method in ("sync.snapshot", "sync.apply"):
            apply_snapshot(charger, body)
        elif method == "get.session":
            apply_session(charger, body)
        elif method == "get.pilot_status":
            apply_pilot(charger, body)
        elif method in ("plugncharge.get", "plugncharge.set"):
            apply_plugncharge(charger, body)
        elif method == "firmware.version" and body is not None:
            charger.firmware_version = str(body)
            charger.api_version = charger_api_version(charger.charger_id, charger.firmware_version)
        elif method == "get.name" and isinstance(body, str):
            charger.name = body

    async def connect(self, charger_id):
        """Open a charger's sockets in the background. Returns at once; the readers log in and ask for state."""
        charger_id = str(charger_id)
        if charger_id in self.links:
            return
        link = ChargerLink(charger_id, self.charger(charger_id).api_version)
        self.links[charger_id] = link
        self._start_link(link)

    async def disconnect(self, charger_id):
        """Stop tracking a charger removed from the account, so rediscovery starts with fresh state."""
        link = self.links.pop(charger_id, None)
        if link is not None:
            await self._stop_link(link)
        self.chargers.pop(charger_id, None)
        self.charger_info.pop(charger_id, None)

    def _start_link(self, link):
        """Start a link's reader tasks: the sync socket, and the session socket for the V2 API."""
        link.tasks = [asyncio.ensure_future(self._reader(link, "sync"))]
        if link.api_version < 3:
            link.tasks.append(asyncio.ensure_future(self._reader(link, "session")))

    async def _stop_link(self, link):
        """Close a link's sockets and end its reader tasks."""
        for socket in (link.sync, link.session):
            if socket is not None:
                try:
                    await socket.close()
                except Exception:  # pylint: disable=broad-except
                    pass
        for task in link.tasks:
            task.cancel()
        for task in link.tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # pylint: disable=broad-except
                pass
        link.tasks = []
        link.sync = None
        link.session = None
        link.authenticated = False
        self._fail_pending(link)

    def _fail_pending(self, link):
        """Fail every command waiting on a link's reply: the connection it was sent on has gone."""
        for future in link.pending.values():
            if not future.done():
                future.set_exception(HypervoltApiError("the connection to charger {} closed".format(link.charger_id)))
        link.pending = {}

    async def reconnect(self, charger_id):
        """Close and reopen one charger's sockets."""
        link = self.links.get(str(charger_id))
        if link is None:
            return
        await self._stop_link(link)
        self._start_link(link)

    async def reconnect_all(self):
        """Close and reopen every charger's sockets, so each logs in again with the current token."""
        for link in list(self.links.values()):
            await self._stop_link(link)
            self._start_link(link)

    def link_alive(self, charger_id):
        """Is the charger's sync reader running."""
        link = self.links.get(str(charger_id))
        return bool(link and link.tasks and not link.tasks[0].done())

    async def probe(self, charger_id):
        """Ask a quiet charger for a snapshot without waiting for the reply; its answer stamps last_message."""
        link = self.links.get(str(charger_id))
        if link is None or link.sync is None or not link.authenticated:
            return
        try:
            await self._send(link, "sync.snapshot")
        except Exception as exc:  # pylint: disable=broad-except
            self.log("Warn: hypervolt: could not probe charger {}: {}".format(charger_id, exc))

    async def _reader(self, link, kind):
        """Hold one of a charger's sockets open, reconnecting with back-off, until closed or the sign in is refused.

        kind is "sync" (logs in, carries state and commands) or "session" (V2 API session pushes).
        """
        backoff = link.backoff if kind == "sync" else Backoff()
        url = HYPERVOLT_WS_URL.format(link.charger_id) + ("sync" if kind == "sync" else "session/in-progress")
        while not self.closing:
            token = None
            try:
                if kind == "sync":
                    # Only the sync socket logs in; the session socket carries no token
                    token = await self.authenticate()
            except HypervoltAuthError as exc:
                self.auth_failed = True
                self.log("Error: hypervolt: sign in refused, charger {} is disconnected until it succeeds: {}".format(link.charger_id, exc))
                return
            except HypervoltApiError as exc:
                self.log("Warn: hypervolt: sign in failed for charger {}: {}".format(link.charger_id, exc))
                await self.sleep(backoff.next())
                continue
            try:
                async with self._session_factory() as session:
                    async with session.ws_connect(url, headers={"Origin": HYPERVOLT_ORIGIN, "User-Agent": USER_AGENT}, heartbeat=WS_HEARTBEAT_SECONDS) as socket:
                        record_api_call("hypervolt", success=True)
                        await self._read_socket(link, kind, socket, token, backoff)
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                record_api_call("hypervolt", success=False, reason="connection_error")
                self.log("Warn: hypervolt: {} socket for charger {} failed: {}".format(kind, link.charger_id, exc))
            except Exception as exc:  # pylint: disable=broad-except
                # Anything unexpected reconnects with back-off rather than leaving the charger without a reader
                self.log("Warn: hypervolt: {} socket for charger {} stopped unexpectedly: {}".format(kind, link.charger_id, exc))
            if self.closing or (kind == "session" and link.api_version >= 3):
                return
            await self.sleep(backoff.next())

    async def _read_socket(self, link, kind, socket, token, backoff):
        """Read one connection until it closes."""
        if kind == "sync":
            link.sync = socket
        else:
            link.session = socket
        try:
            if kind == "sync":
                await self._send(link, "login", {"token": token, "version": 3})
            count = 0
            while True:
                frame = await socket.receive()
                if frame.type != aiohttp.WSMsgType.TEXT:
                    break
                count += 1
                if count >= BACKOFF_RESET_MESSAGES:
                    backoff.reset()
                try:
                    if kind == "sync":
                        await self._handle_sync_frame(link, frame.data)
                    else:
                        self._handle_session_frame(link, frame.data)
                except (asyncio.CancelledError, aiohttp.ClientError, OSError):
                    raise
                except Exception as exc:  # pylint: disable=broad-except
                    # One bad message must not end the reader: log it and read the next
                    self.log("Warn: hypervolt: could not handle a message from charger {}: {}".format(link.charger_id, exc))
        finally:
            if kind == "sync":
                link.sync = None
                link.authenticated = False
                self._fail_pending(link)
            else:
                link.session = None

    def _handle_session_frame(self, link, text):
        """Route one session socket frame - a bare session object - to on_message as get.session."""
        try:
            message = json.loads(text)
        except ValueError:
            self.log("Warn: hypervolt: unreadable session message from charger {}".format(link.charger_id))
            return
        if self.raw_log:
            self.raw_log("{} <<< session".format(link.charger_id), message)
        if isinstance(message, dict):
            self.on_message(link.charger_id, "get.session", message)

    async def _send(self, link, method, params=None, future=None):
        """Send one request on the sync socket and return its id. A future is registered before the send, so no reply can beat it."""
        message_id = self.next_message_id()
        message = {"jsonrpc": "2.0", "id": message_id, "method": method}
        if params is not None:
            message["params"] = params
        link.sent[message_id] = method
        if future is not None:
            link.pending[message_id] = future
        while len(link.sent) > MAX_SENT_IDS:
            link.sent.pop(next(iter(link.sent)))
        if self.raw_log:
            self.raw_log("{} >>>".format(link.charger_id), redact(message))
        await link.sync.send_str(json.dumps(message))
        return message_id

    async def _request_state(self, link):
        """Ask a freshly logged in charger for everything the component reads."""
        await self._send(link, "sync.snapshot")
        if link.api_version >= 3:
            # The V2 API answers "plugncharge.get not allowed"
            await self._send(link, "plugncharge.get")
        await self._send(link, "firmware.version")
        await self._send(link, "get.name")
        if charger_major_version(link.charger_id) < 3:
            # The integration only ever sees this pushed on a change; asking means a restart need not wait for the cable to move.
            # A V3 charger refuses it ("get.pilot_status not allowed") but pushes the pilot status straight after login anyway.
            # Decided by the hardware, not the API: a V2 promoted to the V3 API keeps asking, as it did before.
            await self._send(link, "get.pilot_status")

    async def _handle_sync_frame(self, link, text):
        """Route one sync socket frame: a reply to its caller and on_message, a push to on_message."""
        try:
            message = json.loads(text)
        except ValueError:
            self.log("Warn: hypervolt: unreadable message from charger {}".format(link.charger_id))
            return
        if not isinstance(message, dict):
            return
        if self.raw_log:
            self.raw_log("{} <<<".format(link.charger_id), message)
        if "id" in message and ("result" in message or "error" in message):
            message_id = str(message["id"])
            method = link.sent.pop(message_id, None)
            future = link.pending.pop(message_id, None)
            if method is None:
                # A reply nobody is waiting for: late, or from an earlier connection
                return
            if "error" in message:
                error = message.get("error")
                if not isinstance(error, dict):
                    # Seen as a bare string, e.g. "plugncharge.get not allowed"
                    error = {"error": error}
                if method == "login":
                    await self._login_refused(link)
                    return
                if future and not future.done():
                    # A V3 charger puts the reason in "message", e.g. {"code": -32601, "data": null, "message": "get.pilot_status not allowed"}
                    reason = error.get("message") or error.get("error") or ""
                    future.set_exception(HypervoltRefusedError("charger {} refused {}: {} {}".format(link.charger_id, method, error.get("code", ""), reason).strip()))
                return
            result = message.get("result")
            if method == "login":
                if isinstance(result, dict) and result.get("authenticated"):
                    link.authenticated = True
                    await self._request_state(link)
                else:
                    await self._login_refused(link)
                return
            if future and not future.done():
                future.set_result(result)
            self.on_message(link.charger_id, method, result)
            if method == "firmware.version":
                await self._check_promotion(link)
        elif "method" in message:
            self.on_message(link.charger_id, message["method"], message.get("params"))

    async def _login_refused(self, link):
        """A charger refused the login: most likely a stale token, so renew it and let the reader reconnect."""
        self.log("Warn: hypervolt: charger {} refused the login".format(link.charger_id))
        self.token_expiry = 0
        if link.sync is not None:
            await link.sync.close()

    async def _check_promotion(self, link):
        """Move a V2 charger whose firmware speaks the V3 API onto it: ask for its mode and close the session socket."""
        charger = self.chargers.get(link.charger_id)
        if charger is None or charger.api_version <= link.api_version:
            return
        self.log("Info: hypervolt: charger {} firmware {} uses the V3 API".format(link.charger_id, charger.firmware_version))
        link.api_version = charger.api_version
        await self._send(link, "plugncharge.get")
        if link.session is not None:
            await link.session.close()

    async def request(self, charger_id, method, params=None):
        """Send a command to a charger and return its reply's result.

        Raises HypervoltRefusedError when the charger answers with an error,
        HypervoltTimeoutError after COMMAND_TIMEOUT_SECONDS, and HypervoltDisconnectedError
        when the charger has no logged in sync socket.
        """
        link = self.links.get(str(charger_id))
        if link is None or link.sync is None or not link.authenticated:
            raise HypervoltDisconnectedError("charger {} is not connected".format(charger_id))
        future = asyncio.get_running_loop().create_future()
        try:
            try:
                await self._send(link, method, params, future=future)
            except (aiohttp.ClientError, OSError, RuntimeError) as exc:
                raise HypervoltApiError("could not send {} to charger {}: {}".format(method, charger_id, exc)) from exc
            return await asyncio.wait_for(future, COMMAND_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as exc:
            raise HypervoltTimeoutError("charger {} did not answer {}".format(charger_id, method)) from exc
        finally:
            link.pending = {key: value for key, value in link.pending.items() if value is not future}

    async def close(self):
        """Close every socket and end every reader task."""
        self.closing = True
        for link in list(self.links.values()):
            await self._stop_link(link)
        self.links = {}


hypervolt_attribute_table = {
    "status": {"friendly_name": "Hypervolt Status", "icon": "mdi:information-outline"},
    "power": {"friendly_name": "Hypervolt Power", "icon": "mdi:lightning-bolt", "unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"},
    "session_energy": {"friendly_name": "Hypervolt Session Energy", "icon": "mdi:lightning-bolt", "unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing"},
    "connected": {"friendly_name": "Hypervolt Car Connected", "icon": "mdi:ev-plug-type2"},
    "plugged": {"friendly_name": "Hypervolt Car Plugged In", "icon": "mdi:ev-plug-type2"},
    "charging": {"friendly_name": "Hypervolt Charging", "icon": "mdi:battery-charging"},
    "charging_switch": {"friendly_name": "Hypervolt Charge", "icon": "mdi:ev-station"},
    "max_charging_current": {"friendly_name": "Hypervolt Maximum Charging Current", "icon": "mdi:current-ac", "unit_of_measurement": "A", "min": MIN_CURRENT_A, "max": MAX_CURRENT_A, "step": 1},
    "charge_mode": {"friendly_name": "Hypervolt Charge Mode", "icon": "mdi:solar-power"},
    "control": {"friendly_name": "Hypervolt Charge Control", "icon": "mdi:ev-station"},
}


class HypervoltAPI(ComponentBase, CarChargerControl):
    """Hypervolt component: monitoring, controls and Predbat-led charging for Hypervolt chargers.

    Predbat-led charging runs on the shared CarChargerControl loop, so a Hypervolt follows Octopus
    Intelligent the way the other chargers do: left to Octopus when Octopus drives it, and driven
    to the dispatches when Octopus drives the car and octopus_intelligent_charger_follows_car is on.
    The component keeps one thing of its own: released_by_predbat, the chargers Predbat stopped and
    still owes a release, which is saved so a restart can never strand a stopped charger.
    """

    def initialize(self, username, password, automatic=True, hypervolt_control=False, hypervolt_car_index=None):
        """Set up component state and the transport."""
        self.automatic = automatic
        self.hypervolt_control = parse_control_setting(hypervolt_control)
        self.hypervolt_car_index = hypervolt_car_index
        self.explicit_car_index = hypervolt_car_index is not None or "hypervolt_car_index" in (getattr(self.base, "args_from_apps_yaml", None) or {})
        self.explicit_car_assignment = None
        self.explicit_car_hand_back = set()
        self.listed_charger_ids = set()
        self.explicit_car_bound_at = None
        self.explicit_car_version = None
        self.explicit_car_error = None
        # The control switch is saved by save_control_state(), alongside the released list
        self.charger_control_setup("hypervolt", "Hypervolt", control=self.hypervolt_control, switch_prefix="hypervolt", control_setting="hypervolt_control")
        # Charger ids in car order: entry N is car N. Append-only, so a car never changes number while Predbat runs
        self.car_order = []
        self.listed = False
        self.queued_events = []
        # Charger id -> when Predbat last reconnected it, so a silent charger is given time to answer
        self.reconnected_at = {}
        # Seconds the first run waits for a charger's first message
        self.first_wait_seconds = 20
        self.auth_backoff_seconds = 0
        self.auth_retry_at = 0
        self._auto_configured_order = None
        self.api_2_noted = set()
        # Chargers Predbat stopped and still owes a release
        self.released_by_predbat = set()
        self.held_cars = {}
        self.pending_stops = set()
        # These pending stops may be on disk, but this session knows they were never sent.
        self.interrupted_stops = set()
        # A permission snapshot cannot identify the sender of an unanswered STOP.
        self.stops_in_flight = set()
        self.uncertain_stops = set()
        self.uncertain_stop_sent = set()
        self.recovering = set()
        self.recovery_unsaved = set()
        self.manual_pauses = set()
        # A received pause can outlive both the queue and an earlier ALLOW in flight.
        self.manual_stop_due = set()
        self.pause_saves = set()
        self.state_lock = asyncio.Lock()
        self.state_writer = None
        self.save_again = False
        self.saved_pause_due = set()
        self.manual_command_errors = {}
        self.control_state_loaded = False
        # The force hold part of the last document saved, so charger_control_save() only writes when it changes
        self.force_state_saved = {}
        self.control_state_dirty = False
        self.release_announced = False
        self.refusal_warned = False
        self.transport = None
        if not username or not password:
            self.log("Error: hypervolt: hypervolt_username and hypervolt_password must both be set")
            return
        self.transport = HypervoltTransport(self.log, username, password, self.http_session)

    def entity_prefix(self, charger):
        """Return the entity name prefix for a charger, e.g. predbat_hypervolt_12345."""
        return "{}_hypervolt_{}".format(self.prefix, charger.charger_id)

    def update_car_order(self, listed_ids):
        """Give every listed charger a car number, keeping the numbers already handed out; new chargers are appended in id order."""
        self.listed_charger_ids = {str(charger_id) for charger_id in listed_ids}
        for charger_id in sorted(self.listed_charger_ids, key=charger_sort_key):
            if charger_id not in self.car_order:
                self.car_order.append(charger_id)

    def ordered_chargers(self):
        """The chargers with a state record, in car order."""
        records = self.transport.chargers
        listed = self.listed_charger_ids if self.explicit_car_index else records
        return [records[charger_id] for charger_id in self.car_order if charger_id in listed and charger_id in records]

    def build_discovery(self):
        """Describe each charger, and the car it charges, for the discovery catalogue.

        One charger record per charger in car order (ordered_chargers()), keyed "hypervolt:{id}". The
        Hypervolt charger id is the device's own hardware id - its length even encodes the generation,
        see charger_major_version() - so it is reported as the serial. Hypervolt knows nothing about the
        vehicle, so each car is a stub. The entities are the four automatic_config() binds, filtered to
        those Home Assistant has seen; car_charging_now is left out because it only re-binds the power
        sensor. Neither the 32A maximum nor the live current setting is a device-reported rating, so no
        ratings are reported.

        Never reported: the charger's name, which the user chooses.

        Returns None when the account has no charger.
        """
        chargers = []
        cars = []
        for charger in self.ordered_chargers():
            prefix = self.entity_prefix(charger)
            descriptors = {
                "car_charging_planned": {"entity_id": "binary_sensor.{}_connected".format(prefix), "domain": "binary_sensor", "access": "r"},
                "car_charging_plugged": {"entity_id": "binary_sensor.{}_plugged".format(prefix), "domain": "binary_sensor", "access": "r"},
                "car_charging_energy": {"entity_id": "sensor.{}_session_energy".format(prefix), "domain": "sensor", "access": "r"},
                "car_charging_power": {"entity_id": "sensor.{}_power".format(prefix), "domain": "sensor", "access": "r"},
            }
            info = {"vendor": "Hypervolt"}
            if charger.model:
                info["model"] = charger.model
            if charger.firmware_version:
                info["firmware"] = charger.firmware_version
            record, car = charger_with_stub_car(
                "hypervolt:{}".format(charger.charger_id),
                hardware_ids={"serial": str(charger.charger_id)},
                info=info,
                entities=self.discovery_entities(descriptors),
            )
            chargers.append(record)
            cars.append(car)
        if not chargers:
            return None
        return {"automatic": self.automatic, "chargers": chargers, "cars": cars}

    def fresh_chargers(self, now):
        """The chargers that have sent something within STALE_SECONDS."""
        return [charger for charger in self.ordered_chargers() if not is_stale(charger, now)]

    async def run(self, seconds, first):
        """Keep the account signed in and the sockets healthy, then handle controls and publish."""
        if not self.transport:
            return False
        # Every cycle until it succeeds: a read that failed at start-up must not lose the released list
        await self.load_control_state()
        if first:
            self.enable_control()
        try:
            if first or self.transport.auth_failed or self.transport.token_due():
                if not first and time.time() < self.auth_retry_at:
                    self.log("Error: hypervolt: sign in was refused, check hypervolt_username and hypervolt_password; next attempt in {} minutes".format(int((self.auth_retry_at - time.time()) / 60) + 1))
                    return False
                # Readers stop when a sign in is refused, so they are restarted once it works again. A plain
                # refresh leaves the sockets alone: the token is only sent at login, and a reader that is
                # dropped reconnects with whatever token is current
                restart = self.transport.auth_failed and not first
                try:
                    await self.transport.authenticate(retry_refused=True)
                except HypervoltAuthError:
                    if not first:
                        self.auth_backoff_seconds = min(AUTH_BACKOFF_MAX_SECONDS, max(AUTH_BACKOFF_MIN_SECONDS, self.auth_backoff_seconds * 2))
                        self.auth_retry_at = time.time() + self.auth_backoff_seconds
                    raise
                self.auth_backoff_seconds = 0
                self.auth_retry_at = 0
                if restart:
                    await self.transport.reconnect_all()
            await self.refresh_charger_list(seconds, first)
            if first:
                await self.wait_for_first_message()
            await self.check_links(time.time())
            await self.process_events()
            await self.publish_data()
            if not self.explicit_car_index and self.automatic and self.car_order and self._auto_configured_order != self.car_order:
                # Once per car order: at start-up, and again only when a charger is added
                self.automatic_config()
                self._auto_configured_order = list(self.car_order)
            await self.control_tick(self.now_utc_exact)
        except HypervoltAuthError as exc:
            self.log("Error: hypervolt: sign in failed, check hypervolt_username and hypervolt_password: {}".format(exc))
            return False
        except HypervoltError as exc:
            self.log("Warn: hypervolt: {}".format(exc))
            return False
        # Every cycle, before the empty-account and stale-charger returns below: a quiet charger is still
        # hardware to describe, and a report that failed to file is retried next run() - see
        # ComponentBase.refresh_discovery()
        self.refresh_discovery()
        if not (self.listed_charger_ids if self.explicit_car_index else self.car_order):
            # Signed in, but no charger on the account: keep polling without stamping success
            return True
        if not self.fresh_chargers(time.time()):
            self.log("Warn: hypervolt: no charger has sent anything for {} seconds".format(STALE_SECONDS))
            return False
        self.update_success_timestamp()
        return True

    def automatic_config(self):
        """Wire the charger entities into Predbat's car charging inputs, as per-car lists in car order.

        car_charging_now takes the power sensors, which count as charging from
        CAR_CHARGING_NOW_POWER_W; a value the user set in apps.yaml is kept. car_charging_soc is
        not set: the charger cannot know the car's state of charge.
        """
        prefixes = ["{}_hypervolt_{}".format(self.prefix, charger_id) for charger_id in self.car_order]
        energy_entities = ["sensor.{}_session_energy".format(prefix) for prefix in prefixes]
        planned_entities = ["binary_sensor.{}_connected".format(prefix) for prefix in prefixes]
        plugged_entities = ["binary_sensor.{}_plugged".format(prefix) for prefix in prefixes]
        power_entities = ["sensor.{}_power".format(prefix) for prefix in prefixes]

        self.log("Info: hypervolt: setting car_charging_energy to {}".format(energy_entities))
        self.set_arg_auto("car_charging_energy", energy_entities)
        self.log("Info: hypervolt: setting car_charging_planned to {}".format(planned_entities))
        self.set_arg_auto("car_charging_planned", planned_entities)
        self.log("Info: hypervolt: setting car_charging_plugged to {}".format(plugged_entities))
        self.set_arg_auto("car_charging_plugged", plugged_entities)
        self.log("Info: hypervolt: setting car_charging_power and car_charging_now to {}".format(power_entities))
        self.set_arg_auto("car_charging_power", power_entities)
        self.set_arg_auto("car_charging_now", power_entities, overwrite=False)
        try:
            num_cars = int(self.get_arg("num_cars", 0) or 0)
        except (TypeError, ValueError):
            num_cars = 0
        if num_cars < len(self.car_order):
            self.log("Info: hypervolt: setting num_cars to {}".format(len(self.car_order)))
            self.set_arg("num_cars", len(self.car_order))
        for charger in self.ordered_chargers():
            if charger.api_version < 3 and charger.charger_id not in self.api_2_noted:
                self.api_2_noted.add(charger.charger_id)
                self.log("Info: hypervolt: charger {} uses the V2 API, which only shows a car as connected while it charges; see the Hypervolt section of docs/ev-chargers.md".format(charger.charger_id))

    def explicit_car_sensors(self, charger_id):
        """The entity bindings owned by automatic configuration for this hardware ID."""
        prefix = "{}_hypervolt_{}".format(self.prefix, charger_id)
        return {
            "car_charging_energy": "sensor.{}_session_energy".format(prefix),
            "car_charging_planned": "binary_sensor.{}_connected".format(prefix),
            "car_charging_plugged": "binary_sensor.{}_plugged".format(prefix),
            "car_charging_power": "sensor.{}_power".format(prefix),
            "car_charging_now": "sensor.{}_power".format(prefix),
        }

    def explicit_car_number(self):
        """Return the configured index only if it is an in-range integer."""
        car = self.hypervolt_car_index
        return car if type(car) is int and 0 <= car < PREDBAT_MAX_CARS else None

    def explicit_car_binding(self):
        """Validate the explicit mapping and prepare all sensor lists before writing any of them."""
        car_n = self.explicit_car_number()
        if not self.automatic:
            return "requires hypervolt_automatic", None, None
        if car_n is None:
            return "must be an integer from 0 to {}".format(PREDBAT_MAX_CARS - 1), None, None
        chargers = self.charger_control_chargers()
        if len(self.listed_charger_ids) != 1 or len(chargers) != 1:
            return "requires exactly one Hypervolt charger", None, None
        conflict = self.charger_control_assignment_conflict(car_n)
        if conflict:
            return "car {} is already assigned to {}".format(car_n, conflict), None, None

        key, charger = chargers[0]
        previous_sensors = self.charger_auto_wiring().get(car_n, {})
        car_count = max(car_n + 1, self.get_arg("num_cars", 0) or 0)
        bindings = {}
        for arg, entity in self.explicit_car_sensors(key).items():
            current = self.get_arg(arg, None, indirect=False)
            values = self.charger_config_entries(current)
            if any(index != car_n and value == entity for index, value in enumerate(values)):
                return "{} already uses this charger at another car index".format(arg), None, None
            values.extend([None] * (min(PREDBAT_MAX_CARS, car_count) - len(values)))
            raw_values = self.charger_config_entries(self.apps_yaml_value(arg))
            user_value = raw_values[car_n] if car_n < len(raw_values) else None
            keep_user_value = arg in ("car_charging_energy", "car_charging_now") and user_value is not None
            if arg == "car_charging_power":
                keep_user_value = is_entity_id(user_value)
            if not keep_user_value:
                # A replacement may take over automatic wiring for the old unit, but never a user's sensor.
                old_binding = user_value is None and arg in previous_sensors and values[car_n] == previous_sensors[arg]
                if values[car_n] not in (None, "", False, entity) and not old_binding:
                    return "car {} already has a different {} binding".format(car_n, arg), None, None
                values[car_n] = entity
            if current != values:
                bindings[arg] = values
        if car_count != self.get_arg("num_cars", 0):
            bindings["num_cars"] = car_count
        return None, (car_n, key, charger), bindings

    def configure_explicit_car(self, now):
        """Bind and recheck the selected car, withholding commands until a fresh plan uses the bindings."""
        error, assignment, bindings = self.explicit_car_binding()
        if error:
            if self.explicit_car_error != error:
                self.log("Warn: hypervolt: hypervolt_car_index {}. Automatic wiring and charger control are suspended".format(error))
            if self.explicit_car_assignment is not None:
                self.charger_control_publish_guest_cars([])
                self.charger_control_windows.clear()
            self.explicit_car_error = error
            self.explicit_car_hand_back.update(self.released_by_predbat, self.charger_control_force_holds)
            self.explicit_car_assignment = None
            return False

        previous = self.explicit_car_assignment
        self.explicit_car_assignment = assignment
        self.explicit_car_error = None
        if previous is None or previous[:2] != assignment[:2] or bindings:
            owned = self.charger_auto_wiring().setdefault(assignment[0], {})
            for arg, value in bindings.items():
                if arg != "num_cars":
                    current = self.charger_config_entries(self.get_arg(arg, None, indirect=False))
                    if assignment[0] >= len(current) or current[assignment[0]] != value[assignment[0]]:
                        owned[arg] = value[assignment[0]]
                self.set_arg(arg, value)
            self.explicit_car_bound_at = now
            if hasattr(self.base, "charger_binding_version"):
                self.base.charger_binding_version += 1
                self.explicit_car_version = self.base.charger_binding_version
            self.charger_control_windows.clear()
            self.request_replan("Hypervolt assigned to car {}".format(assignment[0]))
        updated = getattr(self.base, "plan_last_updated", None)
        if not updated or not self.base.plan_valid or self.prediction_in_progress():
            return False
        # The five-minute timestamp can predate the wiring even for a new calculation.
        # Only a completed calculation that read this binding can authorise it.
        if self.explicit_car_version is not None:
            return self.explicit_car_version == self.base.charger_binding_version == self.base.planned_charger_binding_version
        # Standalone hosts without binding tracking still need a strictly newer stamp.
        return updated > self.explicit_car_bound_at

    async def refresh_charger_list(self, seconds, first):
        """Read the account's chargers on the first run and every CHARGER_LIST_SECONDS, connecting any new one."""
        if not (first or not self.listed or (seconds % CHARGER_LIST_SECONDS) == 0):
            return
        try:
            chargers = await self.transport.list_chargers()
        except HypervoltApiError as exc:
            if first or not self.listed:
                raise
            # The sockets carry on regardless: a failed refresh only delays finding a new charger
            self.log("Warn: hypervolt: could not refresh the charger list: {}".format(exc))
            return
        self.listed = True
        if not chargers and first:
            self.log("Warn: hypervolt: signed in but no chargers were found on the account")
        previous_ids = self.listed_charger_ids
        self.update_car_order(charger["id"] for charger in chargers)
        if self.explicit_car_index:
            owed = self.released_by_predbat | self.charger_control_force_holds.keys()
            self.explicit_car_hand_back.update(owed - self.listed_charger_ids)
            for charger_id in sorted(previous_ids - self.listed_charger_ids, key=charger_sort_key):
                if charger_id in owed:
                    self.log("Warn: hypervolt: cannot hand back charger {} while it is absent from the account. Predbat will retry if it returns".format(charger_id))
                self.reconnected_at.pop(charger_id, None)
                await self.transport.disconnect(charger_id)
        for charger_id in self.car_order:
            if not self.explicit_car_index or charger_id in self.listed_charger_ids:
                await self.transport.connect(charger_id)

    async def wait_for_first_message(self):
        """Give the sockets up to first_wait_seconds to deliver something, so the first run has data to publish."""
        deadline = time.time() + self.first_wait_seconds
        while self.car_order and not self.fresh_chargers(time.time()) and time.time() < deadline:
            await asyncio.sleep(1)

    async def check_links(self, now):
        """Probe a quiet charger, and reconnect a silent one that has not been reconnected recently."""
        for charger in self.ordered_chargers():
            if not self.transport.auth_failed and not self.transport.link_alive(charger.charger_id):
                self.log("Warn: hypervolt: charger {} has no reader running, reconnecting".format(charger.charger_id))
                self.reconnected_at[charger.charger_id] = now
                await self.transport.reconnect(charger.charger_id)
                continue
            silence = now - charger.last_message
            if silence > 2 * STALE_SECONDS:
                if now - self.reconnected_at.get(charger.charger_id, 0) > 2 * STALE_SECONDS:
                    self.log("Warn: hypervolt: charger {} has sent nothing for {} seconds, reconnecting".format(charger.charger_id, int(silence)))
                    self.reconnected_at[charger.charger_id] = now
                    await self.transport.reconnect(charger.charger_id)
            elif silence > PROBE_SECONDS:
                await self.transport.probe(charger.charger_id)

    async def process_events(self):
        """Run every queued control. Returns True when at least one ran."""
        ran = False
        while self.queued_events:
            if id(self.queued_events[0]) in self.pause_saves:
                break
            handler, *event_args = self.queued_events.pop(0)
            try:
                await handler(*event_args)
            except HypervoltAuthError:
                raise
            except HypervoltRefusedError as exc:
                # Something the user asked for, so every refusal is reported, with Hypervolt's reason
                self.log("Warn: hypervolt: control refused: {}".format(exc))
            except ChargerControlDeferred as exc:
                self.log("Warn: hypervolt: control command skipped: {}".format(exc))
            except Exception as exc:  # pylint: disable=broad-except
                # Dropped rather than retried: an event left on the queue would block every later one
                self.log("Warn: hypervolt: control failed: {}".format(exc))
            ran = True
        return ran

    def charger_for_entity(self, entity_id):
        """Find the charger an entity belongs to, or None. The trailing underscore anchors the match to a whole id."""
        for charger in self.ordered_chargers():
            if "{}_".format(self.entity_prefix(charger)) in entity_id:
                return charger
        return None

    def manual_charge_block(self):
        """Give the reason a manual charging request cannot be accepted right now."""
        if self.api_stop or self.fatal_error:
            return "component stopping, check charger status"
        if self.charger_control_read_only_now():
            return "read-only mode, use the charger controls if needed"
        if self.storage is not None and not self.control_state_loaded:
            return "charger ownership has not loaded, check storage"
        return None

    async def switch_event(self, entity_id, service):
        """Admit charging requests on the component loop, which also owns the ledger."""
        if service in ("turn_on", "turn_off") and entity_id.endswith("_charging") and entity_id != self.charger_control_guest_entity():
            await self.on_component_loop(self.queue_charge(entity_id, service), timeout=30, what="Hypervolt charging switch")
        else:
            self.queued_events.append((self.switch_event_handler, entity_id, service))

    def pause_queued(self, entity_id):
        """Only a later pause of this physical switch supersedes an unsent resume."""
        return (self.switch_event_handler, entity_id, "turn_off") in self.queued_events

    async def queue_charge(self, entity_id, service):
        """Never replay a resume. Journal a pause even when the current batch has finished."""
        charger = self.charger_for_entity(entity_id) if self.transport else None
        reason = self.manual_charge_block()
        key = charger.charger_id if charger else None
        if key in self.uncertain_stops and service == "turn_on" and not reason:
            reason = self.recovery_block(charger)
        event = (self.switch_event_handler, entity_id, service)
        if not reason:
            if service == "turn_off" and self.queued_events and self.queued_events[-1] == event:
                return
            self.queued_events.append(event)
            if service == "turn_on" or charger is None or entity_id != f"switch.{self.entity_prefix(charger)}_charging" or key not in self.listed_charger_ids or key in self.manual_stop_due:
                return
            self.pause_saves.add(id(event))
            self.manual_stop_due.add(key)
            try:
                if self.state_writer is asyncio.current_task():
                    # A storage callback cannot await its own writer. The outer
                    # writer flushes again and the consumer checks the receipt.
                    self.save_again = True
                    return
                saved = await self.save_control_state()
                if not saved:
                    reason = "could not save charger ownership, check storage"
                elif self.api_stop or self.fatal_error:
                    # The journal accepted this pause. Keep it queued so an older
                    # ALLOW returning during shutdown cannot erase the receipt.
                    return
                else:
                    reason = self.manual_charge_block()
                    if self.charger_for_entity(entity_id) is not charger or key not in self.listed_charger_ids:
                        reason = "charger changed, check the selected switch"
                if not reason:
                    return
                self.queued_events[:] = [item for item in self.queued_events if item is not event]
                if not self.pause_queued(entity_id):
                    self.manual_stop_due.discard(key)
                    if saved:
                        await self.save_control_state()
            finally:
                self.pause_saves.discard(id(event))
        message = "{} not sent, {}".format(service, reason)
        if charger:
            self.manual_command_errors[key] = message
        self.log("Warn: hypervolt: control command skipped: {}".format(message))

    async def number_event(self, entity_id, value):
        """Queue a number change for the run loop."""
        self.queued_events.append((self.number_event_handler, entity_id, value))

    async def select_event(self, entity_id, value):
        """Queue a select change for the run loop."""
        self.queued_events.append((self.select_event_handler, entity_id, value))

    def queued_for(self, charger):
        """Defer automatic writes for this charger, global changes and any unrecognised target."""
        for handler, entity_id, _ in self.queued_events:
            other = self.charger_for_entity(entity_id)
            if other is None or other.charger_id == charger.charger_id or other.charger_id not in self.listed_charger_ids:
                return True
            prefix = self.entity_prefix(other)
            if (handler, entity_id) not in (
                (self.switch_event_handler, f"switch.{prefix}_charging"),
                (self.number_event_handler, f"number.{prefix}_max_charging_current"),
                (self.select_event_handler, f"select.{prefix}_charge_mode"),
            ):
                return True
        return False

    @writes
    async def send_command(self, charger, command, *, manual=False, recovery=False):
        """Send a (method, params) command to a charger and wait for its reply."""
        if self.api_stop or self.fatal_error:
            raise ChargerControlDeferred("component is stopping")
        if self.explicit_car_index and self.charger_control_read_only_now():
            raise ChargerControlDeferred("Predbat is in read-only mode")
        method, params = command
        if "release" in params and not (manual or recovery) and self.queued_for(charger):
            raise ChargerControlDeferred("manual control queued")
        if charger.charger_id in self.uncertain_stops and method == "sync.apply" and params.get("release") is False and not recovery:
            raise ChargerControlDeferred("manual recovery required")
        return await self.transport.request(charger.charger_id, method, params)

    @writes
    async def switch_event_handler(self, entity_id, service):
        """Let a charger charge or stop it, in response to its charge switch."""
        if await self.charger_control_guest_event(entity_id, service):
            return
        if service not in ("turn_on", "turn_off"):
            return
        if entity_id.endswith("_hypervolt_control"):
            await self.charger_control_set_enabled(service == "turn_on")
            return
        charger = self.charger_for_entity(entity_id)
        if charger and (charger.charger_id not in self.listed_charger_ids or entity_id != f"switch.{self.entity_prefix(charger)}_charging"):
            return
        if not charger or not entity_id.endswith("_charging"):
            return
        key = charger.charger_id
        try:
            error = await self.manual_charge(charger, entity_id, service == "turn_on")
        except ChargerControlDeferred as exc:
            self.manual_command_errors[key] = "{} not sent, {}".format(service, exc)
            raise
        except HypervoltDisconnectedError:
            self.manual_command_errors[key] = "{} not sent, check charger connection".format(service)
            raise
        except HypervoltRefusedError:
            self.manual_command_errors[key] = "{} refused, check charger status".format(service)
            raise
        except HypervoltError:
            self.manual_command_errors[key] = "{} unconfirmed, check charger and actual power".format(service)
            raise
        else:
            if error:
                self.manual_command_errors[key] = error
                self.log("Warn: hypervolt: {}".format(error))
            else:
                self.manual_command_errors.pop(key, None)

    def recovery_block(self, charger):
        """Validate both the stored and current assignment. No dispatch can authorise a manual recovery."""
        key = charger.charger_id
        reason = self.manual_charge_block()
        if reason:
            return reason
        if not self.control_state_loaded or self.storage is None:
            return "ownership storage unavailable"
        car = self.manual_car(charger)
        hold = self.charger_control_force_holds.get(key)
        cars = {car, self.held_cars.get(key, car), hold["car"] if hold else car}
        if car is None or self.charger_control_guest or any(self.charger_control_octopus_drives_charger(index) is not False for index in cars):
            return "check charger assignment, guest charging and supplier control"
        if hold and self.charger_control_force_hold_wanted() and self.now_utc_exact < self.charger_control_force_hold_end(hold):
            return "wait until the export hold has ended"
        if not self.permission_fresh(charger) or charger.pilot_status == "A" or (charger.release_state == "released" and charger.charging):
            return "check connection and wait for fresh charger permission"
        return None

    @staticmethod
    def permission_fresh(charger):
        """An old permission is not refreshed by power telemetry."""
        now = time.time()
        return charger.release_state in RELEASE_STATES and not is_stale(charger, now) and (charger.permission_at is None or now - charger.permission_at <= STALE_SECONDS)

    @writes
    async def recover_stop(self, charger, entity_id):
        """Only a deliberate, acknowledged switch action can release an uncertain stop."""
        key = charger.charger_id
        reason = self.recovery_block(charger)
        if reason:
            raise ChargerControlDeferred(reason)
        self.recovering.add(key)
        try:
            if key in self.recovery_unsaved:
                if charger.release_state != "default":
                    return "Previous resume acknowledged. Check actual permission and storage before retrying."
            else:
                await self.send_command(charger, release_command(True), recovery=True)
            if self.pause_queued(entity_id) or self.recovery_block(charger):
                return "Resume acknowledged but control changed. Check the charger and recovery status."
            # Keep all guards in memory until the replacement document is durable.
            if not await self.save_control_state(recovered=key):
                self.recovery_unsaved.add(key)
                return "Resume acknowledged but ownership save failed. Check power and storage before retrying."
            if self.recovery_block(charger) or self.pause_queued(entity_id):
                # The request was acknowledged, but the state changed during cleanup.
                await self.save_control_state()
                return "Resume acknowledged but control changed. Check the charger and recovery status."
            self.clear_uncertain_stop(key)
            self.forget(charger)
            self.control_state_dirty = False
            hold = self.charger_control_force_holds.get(key)
            if hold:
                hold["saved"] = {"release_state": "released"}
        finally:
            self.recovering.discard(key)
        return None

    def clear_uncertain_stop(self, key):
        """Retire protection only for the physical switch the user operated."""
        self.uncertain_stops.discard(key)
        self.uncertain_stop_sent.discard(key)
        self.recovery_unsaved.discard(key)

    @writes
    async def manual_charge(self, charger, entity_id, charge):
        """Apply a queued charging switch action, rechecking eligibility before the write."""
        key = charger.charger_id
        reason = self.manual_charge_block()
        if reason:
            # Stopping interrupts delivery of an accepted pause. Only a live
            # rejection (for example read-only) should withdraw the request.
            if not (self.api_stop or self.fatal_error) and not charge and key in self.manual_stop_due and not self.pause_queued(entity_id):
                self.manual_stop_due.remove(key)
                await self.save_control_state()
            raise ChargerControlDeferred(reason)
        if self.pause_queued(entity_id):
            # Coalesce pause/resume/pause to one STOP, including across a batch boundary.
            return
        if charge and any(entity.endswith("_hypervolt_control") and action == "turn_off" for _, entity, action in self.queued_events):
            return
        if charge and key in self.uncertain_stops:
            return await self.recover_stop(charger, entity_id)
        new_pause = not charge and key not in self.manual_pauses
        if new_pause:
            self.manual_pauses.add(key)
            # A charger rediscovered after admission needs the same durable
            # receipt before transmission as a charger listed from the start.
            self.manual_stop_due.add(key)
            if key not in self.saved_pause_due and not await self.save_control_state():
                self.manual_pauses.remove(key)
                self.manual_stop_due.discard(key)
                raise ChargerControlDeferred("could not save charger ownership, check storage")
            if self.api_stop or self.fatal_error:
                raise ChargerControlDeferred("component stopping, pause saved")
        waiting = charger.awaiting_pause_snapshot
        settled = False
        try:
            reason = self.manual_charge_block()
            if reason or self.charger_for_entity(entity_id) is not charger or key not in self.listed_charger_ids:
                raise ChargerControlDeferred(reason or "charger changed, check the selected switch")
            self.log("Info: hypervolt: {} charging on {}".format("allowing" if charge else "stopping", charger.name or key))
            if not charge:
                charger.awaiting_pause_snapshot = True
            await self.send_command(charger, release_command(charge), manual=True)
            settled = True
        except (ChargerControlDeferred, HypervoltRefusedError, HypervoltDisconnectedError):
            charger.awaiting_pause_snapshot = waiting
            settled = True
            if new_pause:
                self.manual_pauses.remove(key)
                self.control_state_dirty = True
            raise
        finally:
            # Keep an interrupted pause due until a later observation or a successful STOP.
            if not charge:
                if settled and not self.pause_queued(entity_id) and key in self.manual_stop_due:
                    self.manual_stop_due.remove(key)
                    self.control_state_dirty = True
                if key in self.manual_pauses:
                    self.adopt_manual_pause(key)
                if self.control_state_dirty:
                    await self.save_control_state()
        if charge and not self.pause_queued(entity_id) and (key in self.manual_pauses or key in self.manual_stop_due):
            self.manual_pauses.discard(key)
            self.manual_stop_due.discard(key)
            charger.awaiting_pause_snapshot = False
            await self.save_control_state()

    def adopt_manual_pause(self, key):
        """Supersede both forms of automatic ownership, including an interrupted transfer on disk."""
        if key in self.uncertain_stops:
            self.clear_uncertain_stop(key)
            self.control_state_dirty = True
        if key in self.released_by_predbat:
            self.released_by_predbat.remove(key)
            self.held_cars.pop(key, None)
            self.pending_stops.discard(key)
            self.interrupted_stops.discard(key)
            self.control_state_dirty = True
        hold = self.charger_control_force_holds.get(key)
        if hold and hold.get("saved") != {"release_state": "released"}:
            hold["saved"] = {"release_state": "released"}
            self.control_state_dirty = True

    @writes
    async def number_event_handler(self, entity_id, value):
        """Set the maximum charging current, clamped to 6-32 A."""
        if not entity_id.endswith("_max_charging_current"):
            return
        charger = self.charger_for_entity(entity_id)
        if not charger:
            return
        amps = _to_float(value)
        if amps is None:
            self.log("Warn: hypervolt: ignoring charging current '{}' for {}".format(value, charger.name or charger.charger_id))
            return
        command = max_current_command(amps)
        self.log("Info: hypervolt: setting {} maximum charging current to {}A".format(charger.name or charger.charger_id, command[1]["max_current"] // 1000))
        await self.send_command(charger, command)

    @writes
    async def select_event_handler(self, entity_id, value):
        """Set the charge mode, if the charger offers it."""
        if not entity_id.endswith("_charge_mode"):
            return
        charger = self.charger_for_entity(entity_id)
        if not charger or value not in charge_mode_options(charger):
            return
        self.log("Info: hypervolt: setting {} charge mode to {}".format(charger.name or charger.charger_id, value))
        await self.send_command(charger, charge_mode_command(charger.api_version, value))

    def charger_attributes(self, charger, key):
        """A copy of one entity's attributes with the charger's name in the friendly name."""
        attributes = dict(hypervolt_attribute_table[key])
        name = charger.name.strip()
        label = name if "hypervolt" in name.lower() else ("Hypervolt {}".format(name) if name else "Hypervolt")
        attributes["friendly_name"] = attributes["friendly_name"].replace("Hypervolt", label, 1)
        if key in ("status", "charging_switch"):
            # Permission is telemetry. A remembered pause independently prevents automatic resume.
            if self.storage is None:
                storage = "memory_only"
            elif not self.control_state_loaded:
                storage = "loading"
            else:
                storage = "save_pending" if self.control_state_dirty else "ready"
            paused = charger.charger_id in self.manual_pauses | self.manual_stop_due if storage != "loading" else None
            attributes["release_state"] = charger.release_state
            attributes["ownership_storage"] = storage
            identity = charger.charger_id
            uncertain = identity in self.uncertain_stops
            pending = identity in self.pending_stops
            attributes["ownership_uncertain"] = uncertain if storage != "loading" else None
            attributes["automatic_release_blocked"] = bool(uncertain or paused or pending or storage == "loading")
            attributes["recovery_required"] = bool(uncertain or paused)
            attributes["recovery_in_progress"] = identity in self.recovering
            attributes["automatic_stop_pending"] = pending and not uncertain
            attributes["automatic_stop_confirmed"] = identity in self.released_by_predbat and not pending and not uncertain
            attributes["recovery_instructions"] = f"When safe, call switch.turn_on on switch.{self.entity_prefix(charger)}_charging even if on. Charging may start immediately." if uncertain or paused else None
            attributes["manual_stop_pending"] = charger.charger_id in self.manual_stop_due
            attributes["manual_pause_active"] = paused
            attributes["manual_pause_recovery"] = "Automatic resume blocked. When safe to charge, call switch.turn_on on switch.{}_charging even if already on.".format(self.entity_prefix(charger)) if paused else None
            attributes["manual_command_error"] = self.manual_command_errors.get(charger.charger_id)
        return attributes

    async def publish_data(self):
        """Publish every known charger as Predbat entities."""
        if self.charger_control_active:
            # Published only while control could act on it, so the switch is never a lie
            self.dashboard_item("switch.{}_hypervolt_control".format(self.prefix), state="on" if self.charger_control_enabled else "off", attributes=hypervolt_attribute_table["control"], app="hypervolt")
            self.charger_control_publish_guest("hypervolt")
        now = time.time()
        for charger in self.ordered_chargers():
            prefix = self.entity_prefix(charger)
            status_attributes = self.charger_attributes(charger, "status")
            status_attributes.update(
                {
                    "model": charger.model,
                    "name": charger.name,
                    "firmware_version": charger.firmware_version,
                    "api_version": charger.api_version,
                    "pilot_status": charger.pilot_status,
                    "lock_state": charger.lock_state,
                    "features": charger.features,
                    "stale": is_stale(charger, now),
                }
            )
            mode_attributes = self.charger_attributes(charger, "charge_mode")
            mode_attributes["options"] = charge_mode_options(charger)

            self.dashboard_item("sensor.{}_status".format(prefix), state=status_text(charger), attributes=status_attributes, app="hypervolt")
            self.dashboard_item("sensor.{}_power".format(prefix), state=charger.power_w, attributes=self.charger_attributes(charger, "power"), app="hypervolt")
            # Unavailable rather than 0 until the session's energy is known: a 0 then the real total reads as a counter reset and double-counts
            session_energy = charger.session_energy_kwh if charger.session_energy_kwh is not None else "unavailable"
            self.dashboard_item("sensor.{}_session_energy".format(prefix), state=session_energy, attributes=self.charger_attributes(charger, "session_energy"), app="hypervolt")
            connected = connected_state(charger)
            if connected == "unavailable" and charger.charger_id in self.released_by_predbat and charger.release_state == "released":
                # Fail open: a charger Predbat stopped must keep its car's plan, or it is never started again
                connected = "on"
            self.dashboard_item("binary_sensor.{}_connected".format(prefix), state=connected, attributes=self.charger_attributes(charger, "connected"), app="hypervolt")
            self.dashboard_item("binary_sensor.{}_plugged".format(prefix), state=plugged_state(charger), attributes=self.charger_attributes(charger, "plugged"), app="hypervolt")
            self.dashboard_item("binary_sensor.{}_charging".format(prefix), state="on" if charger.charging else "off", attributes=self.charger_attributes(charger, "charging"), app="hypervolt")
            self.dashboard_item("switch.{}_charging".format(prefix), state="on" if charger.release_state == "default" else "off", attributes=self.charger_attributes(charger, "charging_switch"), app="hypervolt")
            self.dashboard_item("number.{}_max_charging_current".format(prefix), state=charger.max_current_a if charger.max_current_a is not None else "unavailable", attributes=self.charger_attributes(charger, "max_charging_current"), app="hypervolt")
            self.dashboard_item("select.{}_charge_mode".format(prefix), state=charger.charge_mode or "unavailable", attributes=mode_attributes, app="hypervolt")

    def enable_control(self):
        """Decide whether Predbat-led charging can run, and say why when it cannot.

        Control needs automatic configuration, because it is that which makes charger N car N.
        """
        self.charger_control_active = False
        if not self.hypervolt_control:
            return
        if not self.automatic:
            self.log("Warn: hypervolt: hypervolt_control needs hypervolt_automatic to map each charger to a car, charge control is disabled")
            return
        self.charger_control_active = True
        self.log("Info: hypervolt: Predbat-led charge control enabled")

    async def load_control_state(self):
        """Restore the control switch and the chargers Predbat still owes a release.

        A read that raises is tried again next cycle; what is read is merged into what this
        session already knows. Fails soft with no Storage component.
        """
        if self.control_state_loaded or self.storage is None:
            return
        try:
            saved = await self.storage.load(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE)
        except Exception as exc:  # pylint: disable=broad-except
            self.log("Warn: hypervolt: could not read the saved charge control state: {}".format(exc))
            return
        self.control_state_loaded = True
        if not isinstance(saved, dict):
            return
        if "control_enabled" in saved:
            self.charger_control_enabled = bool(saved["control_enabled"])
        if isinstance(saved.get("released"), list):
            self.released_by_predbat.update(str(charger_id) for charger_id in saved["released"])
        if isinstance(saved.get("pending_stops"), list):
            self.pending_stops.update(self.released_by_predbat.intersection(str(key) for key in saved["pending_stops"]))
        held_cars = saved.get("held_cars")
        if isinstance(held_cars, dict):
            for key, car in held_cars.items():
                if key in self.released_by_predbat and type(car) is int and 0 <= car < PREDBAT_MAX_CARS:
                    self.held_cars.setdefault(key, car)
        # Holds for a slot cancelled for an export, so one under way at a restart is still handed back
        self.charger_control_restore_force_holds(saved.get("force_holds"))
        self.charger_control_restore_force_hold_ended(saved.get("force_hold_ended"))
        # Old mapped stops have a car and, until observed, a pending flag. Old
        # positional records have neither. Treat an unproven legacy stop as uncertain.
        previous = saved.get("uncertain_stops")
        remembered = {str(key) for key in previous} if isinstance(previous, list) else set()
        self.uncertain_stops.update(remembered | self.pending_stops)
        self.uncertain_stops.update(self.released_by_predbat.difference(self.held_cars))
        for key, hold in self.charger_control_force_holds.items():
            if (hold.get("saved") or {}).get("release_state") == "default" and not hold["stopped"]:
                self.uncertain_stops.add(key)
        if isinstance(saved.get("manual_stop_due"), list):
            self.manual_stop_due.update(str(key) for key in saved["manual_stop_due"])
            self.saved_pause_due.update(self.manual_stop_due)
        if isinstance(saved.get("manual_pauses"), list):
            self.manual_pauses.update(str(key) for key in saved["manual_pauses"])
            for key in self.manual_pauses:
                self.adopt_manual_pause(key)
        if self.uncertain_stops - remembered:
            self.report_uncertain_stop()
        if self.explicit_car_index:
            # Dropping the last restored hold must save an empty ledger, even if nothing
            # else changed since startup. Otherwise a later restart can undo a user pause.
            self.force_state_saved = self.force_hold_state()

    def report_uncertain_stop(self):
        """Warn once on transition. The control tick persists the marker even on cancellation."""
        self.control_state_dirty = True
        message = "Hypervolt could not verify who paused charging. Automatic resume blocked. Check the affected charging switch and use switch.turn_on only when safe. Charging may start immediately."
        self.log("Warn: hypervolt: " + message)
        if self.get_arg("set_event_notify", False):
            self.call_notify(message)

    async def save_stop_preparation(self, key, *, hold=None):
        """A cancelled save may have reached disk, but it cannot have sent the STOP."""
        try:
            return await self.save_control_state()
        except asyncio.CancelledError:
            # Leave the file intact. Do not wait again on the same blocked writer
            # in this tick's cleanup, even if another change already needs saving.
            self.stop_save_cancelled = True
            self.control_state_dirty = True
            if hold is None:
                self.interrupted_stops.add(key)
            else:
                # A prepared export hold must save again before sending and has
                # no authority to undo a pause the user applies in the meantime.
                hold["saved"] = {"prepared": True}
            raise

    @writes
    async def send_owned_stop(self, charger):
        """A STOP can confer automatic release authority only after a positive reply and observation."""
        key = charger.charger_id
        if key in self.stops_in_flight:
            raise ChargerControlDeferred()
        self.stops_in_flight.add(key)
        try:
            await self.send_command(charger, release_command(False))
        except (ChargerControlDeferred, HypervoltDisconnectedError, HypervoltRefusedError):
            # No submission or an explicit refusal. The caller rolls back only a new claim.
            raise
        except (Exception, asyncio.CancelledError):
            # A send error can follow a partial write. Block settlement before yielding
            # again, even if storage now fails. The provisional record protects a cold boot.
            self.uncertain_stops.add(key)
            self.report_uncertain_stop()
            raise
        finally:
            self.stops_in_flight.discard(key)

    async def save_control_state(self, *, recovered=None):
        """Serialise service and controller saves. Coalesce a callback inside a storage write."""
        async with self.state_lock:
            self.state_writer = asyncio.current_task()
            try:
                self.save_again = False
                saved = await self.write_control_state(recovered)
                if self.save_again:
                    saved = await self.write_control_state(recovered) and saved
                return saved
            finally:
                self.state_writer = None

    async def write_control_state(self, recovered):
        """Persist the control switch and the released list. A failed write leaves control_state_dirty set, so the next cycle tries again."""
        if self.storage is None:
            self.control_state_dirty = False
            return True
        state = {"control_enabled": self.charger_control_enabled, "released": sorted(self.released_by_predbat)}
        if self.manual_pauses or self.manual_stop_due:
            state["manual_pauses"] = sorted(self.manual_pauses | self.manual_stop_due)
        if self.manual_stop_due:
            state["manual_stop_due"] = sorted(self.manual_stop_due)
        if self.held_cars:
            state["held_cars"] = dict(self.held_cars)
        if self.pending_stops:
            state["pending_stops"] = sorted(self.pending_stops)
        # As charger_control_save() writes them, and only while there is one, so the document is unchanged otherwise
        force_state = self.force_hold_state()
        state.update(force_state)
        if self.uncertain_stops:
            state["uncertain_stops"] = sorted(self.uncertain_stops)
        if recovered is not None:
            state["released"] = sorted(self.released_by_predbat - {recovered})
            for field in ("held_cars", "pending_stops", "uncertain_stops"):
                if recovered in state.get(field, ()):
                    if field == "held_cars":
                        state[field].pop(recovered)
                    else:
                        state[field].remove(recovered)
                    if not state[field]:
                        del state[field]
            if recovered in state.get("force_holds", {}):
                state["force_holds"][recovered]["saved"] = {"release_state": "released"}
        try:
            saved = await self.storage.save(HYPERVOLT_STORAGE_MODULE, HYPERVOLT_CONTROL_STATE, state)
        except Exception as exc:  # pylint: disable=broad-except
            saved = False
            self.log("Warn: hypervolt: could not save the charge control state: {}".format(exc))
        self.control_state_dirty = saved is False
        if not self.control_state_dirty:
            self.force_state_saved = force_state
            self.saved_pause_due = set(state.get("manual_stop_due", []))
            # What is on disk is now this session's state, so there is nothing older left to read
            self.control_state_loaded = True
        return not self.control_state_dirty

    async def charger_control_save_enabled(self):
        """Save the control switch together with the released list, which share one stored document."""
        await self.save_control_state()

    def force_hold_state(self):
        """The force holds and the holds the user ended, as charger_control_save() would write them - each only while there is one."""
        state = {}
        if self.charger_control_force_holds:
            state["force_holds"] = {key: dict(hold) for key, hold in self.charger_control_force_holds.items()}
        ended = {key: end.isoformat() for key, end in self.charger_control_force_hold_ended.items() if end is not None}
        if ended:
            state["force_hold_ended"] = ended
        return state

    async def charger_control_save(self):
        """Save the force holds in Hypervolt's own document, as it has no charger_control_storage.

        Only when they have changed since the last save: the rest of the shared loop's state is Hypervolt's own to save
        (released_by_predbat), so its other saves stay no-ops as they were. A failed write leaves control_state_dirty
        set, and run() tries again each cycle.
        """
        if self.force_hold_state() == self.force_state_saved:
            return
        self.control_state_dirty = True
        await self.save_control_state()

    def charger_control_read_only_now(self):
        """Is Predbat in read only mode.

        Read with get_arg: the base's set_read_only attribute is True from reset() until the first
        update_pred(), which comes after this component's first run, so reading it would release
        every charger Predbat had stopped on each restart. Axle's VPP read only sets only the
        attribute, so its own flag is read as well.
        """
        return bool(self.get_arg("set_read_only", False)) or bool(getattr(self.base, "set_read_only_axle", False))

    def charger_control_chargers(self):
        """The chargers in car order, keyed by charger id, so charger N follows car N."""
        return [(charger.charger_id, charger) for charger in self.ordered_chargers()]

    def charger_control_assignments(self):
        """Use the validated hardware binding in explicit mode, or the legacy positional mapping."""
        if not self.explicit_car_index:
            return super().charger_control_assignments()
        return [self.explicit_car_assignment] if self.explicit_car_assignment is not None else []

    def charger_control_plan_indices(self):
        """Only read this charger's assigned plan in explicit mode."""
        if not self.explicit_car_index:
            return super().charger_control_plan_indices()
        return [car_n for car_n, _, _ in self.charger_control_assignments()]

    def charger_control_car_count(self):
        """One car per charger: automatic configuration raises num_cars to match."""
        return len(self.car_order)

    def charger_control_connected(self, charger):
        """Can Predbat act on this charger now: fresh, not unplugged, and with a car known to be there.

        A charger Predbat stopped counts as there even with no pilot status, as a V2 API charger
        never reports a car that is not drawing power - otherwise it would never be let charge again.
        One whose state is not known yet is left alone rather than stopped.
        """
        if is_stale(charger, time.time()) or charger.pilot_status == "A":
            return False
        return connected_state(charger) == "on" or charger.release_state == "released"

    def charger_control_car_plugged(self, charger):
        """Is a car plugged in, for ending guest charging - an unknown pilot status reads as plugged in."""
        return charger.pilot_status != "A"

    def charger_control_drifted(self, charger, charge):
        """Has the charger been stopped or let charge by something else, e.g. the Hypervolt app."""
        if charger.release_state is None:
            return False
        return charger.release_state != ("default" if charge else "released")

    def explicit_stop_allowed(self, charger, car_n):
        """Recheck the binding and hardware after awaiting the stop ledger write."""
        error, assignment, bindings = self.explicit_car_binding()
        return (
            not error
            and not bindings
            and assignment[0] == car_n
            and assignment[2] is charger
            and not self.charger_control_read_only_now()
            and not self.charger_control_guest
            and not is_stale(charger, time.time())
            and charger.pilot_status != "A"
            and charger.release_state != "released"
        )

    @writes
    async def keep_manual_pause(self, charger, car_n):
        """A fresh contrary permission can require another stop, but never an automatic release."""
        if charger.release_state == "default" and not charger.awaiting_pause_snapshot:
            if self.explicit_car_index and not self.explicit_stop_allowed(charger, car_n):
                raise ChargerControlDeferred("manual pause binding changed")
            await self.send_command(charger, release_command(False))

    @writes
    async def protect_uncertain(self, charger, car_n):
        """Stop actual charging outside a permitted window, never police an old pause from an idle snapshot."""
        key = charger.charger_id
        if charger.release_state == "released":
            self.uncertain_stop_sent.discard(key)
        if key in self.uncertain_stop_sent or charger.release_state != "default" or not charger.charging or not self.permission_fresh(charger):
            raise ChargerControlDeferred()
        if self.manual_charge_block() or self.charger_control_guest or self.manual_car(charger) != car_n:
            raise ChargerControlDeferred()
        if any(self.charger_control_octopus_drives_charger(car) is not False for car in {car_n, self.held_cars.get(key, car_n)}):
            raise ChargerControlDeferred()
        await self.send_command(charger, release_command(False))
        self.uncertain_stop_sent.add(key)

    @writes
    async def charger_control_send(self, charger, charge, car_n):
        """Let the charger charge, or stop it. A charger already in that state is sent nothing."""
        key = charger.charger_id
        name = charger.name or key
        if key in self.uncertain_stops:
            if charge:
                raise ChargerControlDeferred("manual recovery required")
            await self.protect_uncertain(charger, car_n)
            return
        if key in self.manual_pauses:
            if charge:
                raise ChargerControlDeferred("paused by the user")
            await self.keep_manual_pause(charger, car_n)
            return
        if charge:
            if self.stop_unconfirmed(charger) or charger.release_state is None or (charger.release_state == "released" and key not in self.released_by_predbat):
                raise ChargerControlDeferred()
            if charger.release_state != "default":
                self.log("Info: hypervolt: allowing {} to charge for car {}".format(name, car_n))
                await self.send_command(charger, release_command(True))
            self.forget(charger)
            return
        if charger.release_state == "released":
            # Already stopped - by Predbat before a restart, or by hand - so nothing to send
            return
        if self.queued_for(charger):
            raise ChargerControlDeferred()
        self.log("Info: hypervolt: stopping {} for car {}".format(name, car_n))
        # Recorded and stored before it is sent: a stop whose reply is lost may still have been applied
        new_stop = key not in self.released_by_predbat
        # Stop-only control can see an app resume before settlement. The old
        # confirmation does not cover another STOP after that resume.
        new_pending = key not in self.pending_stops
        if new_stop:
            self.released_by_predbat.add(key)
            self.held_cars[key] = car_n
        try:
            retry = key in self.interrupted_stops
            if new_stop or new_pending or retry:
                self.pending_stops.add(key)
                saved = await self.save_stop_preparation(key)
                if retry and (self.storage is None or not self.charger_control_active or not self.charger_control_enabled or not self.permission_fresh(charger)):
                    raise ChargerControlDeferred("waiting for storage and fresh charger permission")
                changed = self.explicit_car_index and (not self.charger_control_active or not self.charger_control_enabled or not self.explicit_stop_allowed(charger, car_n))
                if not self.explicit_car_index:
                    changed = self.manual_charge_block() or self.manual_car(charger) != car_n or charger.release_state == "released" or self.charger_control_guest or self.charger_control_octopus_drives_charger(car_n) is True
                if self.api_stop or self.fatal_error or not saved or changed:
                    raise ChargerControlDeferred()
            await self.send_owned_stop(charger)
            self.interrupted_stops.discard(key)
        except (ChargerControlDeferred, HypervoltRefusedError, HypervoltDisconnectedError):
            # Undo only this attempt. An earlier pending STOP may still land.
            if new_stop:
                self.forget(charger)
            elif new_pending:
                self.pending_stops.discard(key)
                self.control_state_dirty = True
            raise

    def stop_unconfirmed(self, charger):
        """Keep the hardware ledger until a release-state observation confirms the stop."""
        key = charger.charger_id
        if key in self.stops_in_flight:
            return True
        if key in self.uncertain_stops:
            return True
        if key not in self.pending_stops:
            return False
        if charger.release_state != "released" or not self.permission_fresh(charger):
            return True
        if key in self.interrupted_stops:
            # An external pause before a successful retry proves nothing about ownership.
            self.interrupted_stops.discard(key)
            self.uncertain_stops.add(key)
            self.report_uncertain_stop()
            return True
        self.pending_stops.remove(key)
        self.control_state_dirty = True
        self.log("Info: hypervolt: stop confirmed for {}".format(charger.name or key))
        return False

    @writes
    async def charger_control_release_one(self, charger, charge):
        """Hand a charger back: let it charge again if Predbat stopped it, and forget it once nothing is owed.

        If the charger has gone quiet, keep the stop record and retry hand-back later. Once a fresh
        charger reports "default", no release is owed. For an explicit assignment, releasing a
        charger that might still be stopped also requires an eligible supplier hand-back.
        """
        if charger.charger_id in self.uncertain_stops or (not self.explicit_car_index and self.stop_unconfirmed(charger)):
            raise ChargerControlDeferred("waiting for stop ownership")
        if charger.charger_id in self.released_by_predbat:
            if is_stale(charger, time.time()):
                # Even one that last read "default": a stop whose reply was lost may still have landed
                if self.explicit_car_index:
                    raise ChargerControlDeferred()
                return
            if self.explicit_car_index:
                # A delayed stop during a supplier conflict still belongs to the original plan
                # if the conflict clears before hand-back is authorised.
                if charger.release_state == "released":
                    self.check_supplier_hand_back(charger.charger_id, self.held_cars.get(charger.charger_id))
                if self.stop_unconfirmed(charger) or charger.release_state is None:
                    raise ChargerControlDeferred()
        if charger.charger_id in self.released_by_predbat and charger.release_state != "default":
            # Even when unplugged: whether a stop survives the cable coming out is not known
            self.log("Info: hypervolt: releasing {}".format(charger.name or charger.charger_id))
            await self.send_command(charger, release_command(True))
        self.forget(charger)

    def check_supplier_hand_back(self, key, car, *, held_until=None):
        """A release can start charging, so wait for an eligible dispatch if the supplier may own the charger."""
        candidate = self.explicit_car_number() if self.listed_charger_ids == {key} else None
        if car is None:
            car = candidate
        elif candidate is not None and candidate != car:
            # The saved stop still belongs to this hardware, but neither car's dispatch can authorise a release for the other.
            if any(self.charger_control_octopus_drives_charger(index) is not False for index in (car, candidate)):
                raise ChargerControlDeferred()
            return
        if car is None:
            slots = self.get_arg("octopus_intelligent_slot", None, indirect=False)
            if any(self.charger_config_entries(slots)) or self.charger_control_slots_claimed() or self.charger_control_octopus_discovering():
                raise ChargerControlDeferred()
            return
        supplier = self.charger_control_octopus_drives_charger(car)
        if supplier is False:
            return
        now = self.now_utc_exact
        if supplier is None or (held_until is not None and now < held_until) or not self.charger_control_dispatch_active(car, now) or in_car_plan_window(self.charger_control_cancelled_windows(car, now), now):
            raise ChargerControlDeferred()

    @writes
    async def charger_control_hand_to_octopus(self, charger, charge):
        """Hand a charger to Octopus, letting it charge again if Predbat had stopped it.

        Hypervolt has no neutral hand-back command. Explicit assignments use the same supplier
        guard as a normal release. Positional control still releases the charger immediately.
        """
        await self.charger_control_release_one(charger, charge)

    def charger_control_can_force_hold(self, charger):
        """Can a Hypervolt be force-held off for a slot cancelled for an export: stopped, with automatic configuration on.

        Automatic configuration is what makes charger N car N, as for Predbat-led control, so without it a slot
        cancelled for one car could hold off a charger another car is on.
        """
        return bool(self.automatic) and bool(self.car_order)

    @writes
    async def charger_control_force_pause(self, charger, saved):
        """Take one step towards stopping a force-held Hypervolt: record its release state, then stop it.

        The first call only records that, so it is saved before the stop goes out and the hand-back lets the charger
        charge again only if the hold stopped it - one the user had stopped stays stopped. The hold keeps that record
        itself, apart from released_by_predbat, which is Predbat-led control's. A charger not heard from recently is
        left for the next cycle.
        """
        if is_stale(charger, time.time()) or charger.release_state not in RELEASE_STATES:
            # Fresh from session messages but no snapshot yet: what the hold would have to undo is not known
            raise ChargerControlDeferred()
        if charger.charger_id in self.uncertain_stops:
            await self.protect_uncertain(charger, self.charger_control_force_holds[charger.charger_id]["car"])
            return saved
        if charger.charger_id in self.manual_pauses:
            await self.keep_manual_pause(charger, self.charger_control_force_holds[charger.charger_id]["car"])
            return {"release_state": "released"}
        prepared = isinstance(saved, dict) and saved.get("prepared")
        if not prepared and (not isinstance(saved, dict) or "release_state" not in saved):
            # The first observation isn't ownership. A user can still pause before the next tick.
            if charger.release_state == "default":
                return {"prepared": True}
            return {"release_state": charger.release_state}
        if charger.release_state == "released":
            return {"release_state": "released"} if prepared else saved
        hold = self.charger_control_force_holds.get(charger.charger_id)
        # A re-plug can require a second STOP. Its unanswered request must not
        # inherit the first confirmation if the process dies or the next save fails.
        reassert = hold is not None and hold["stopped"] and saved.get("release_state") == "default"
        try:
            if prepared or reassert:
                hold["stopped"] = False
                hold["saved"] = {"release_state": "default"}
                if not await self.save_stop_preparation(charger.charger_id, hold=hold) or not self.charger_control_force_hold_wanted() or charger.release_state != "default":
                    raise ChargerControlDeferred()
                if self.transport.chargers.get(charger.charger_id) is not charger or charger.charger_id not in self.listed_charger_ids or (self.explicit_car_index and not self.explicit_stop_allowed(charger, hold["car"])):
                    raise ChargerControlDeferred()
            self.log("Info: hypervolt: stopping {} for a hold for an export".format(charger.name or charger.charger_id))
            await self.send_owned_stop(charger)
        except (ChargerControlDeferred, HypervoltRefusedError, HypervoltDisconnectedError):
            if prepared or reassert:
                hold["stopped"] = reassert
                hold["saved"] = saved
                self.control_state_dirty = True
            raise
        return hold["saved"] if prepared else saved

    def charger_control_force_stopped(self, charger, saved):
        """Is a force-held Hypervolt confirmed stopped: heard from recently and released."""
        return charger.charger_id not in self.stops_in_flight and not is_stale(charger, time.time()) and charger.release_state == "released"

    @writes
    async def charger_control_force_resume(self, charger, saved):
        """Take one step towards handing back a force-held Hypervolt: let it charge again, only if the hold stopped it."""
        if charger.charger_id in self.uncertain_stops or charger.charger_id in self.stops_in_flight:
            raise ChargerControlDeferred("manual recovery required")
        if saved.get("release_state") != "default":
            return
        if is_stale(charger, time.time()):
            raise ChargerControlDeferred()
        if charger.release_state == "released":
            if self.explicit_car_index:
                hold = self.charger_control_force_holds.get(charger.charger_id)
                if hold:
                    self.check_supplier_hand_back(charger.charger_id, hold["car"], held_until=self.charger_control_force_hold_end(hold))
            self.log("Info: hypervolt: letting {} charge again after its hold for an export".format(charger.name or charger.charger_id))
            await self.send_command(charger, release_command(True))

    async def charger_control_force_handed_back(self, charger, saved):
        """Is the hand-back confirmed: nothing of the hold's to undo, or heard from recently and back in default."""
        if charger.charger_id in self.uncertain_stops:
            return False
        if saved.get("release_state") != "default":
            return True
        return not is_stale(charger, time.time()) and charger.release_state == "default"

    def forget(self, charger):
        """Drop a charger from the released list."""
        if charger.charger_id in self.uncertain_stops:
            return
        if charger.charger_id in self.released_by_predbat:
            self.released_by_predbat.discard(charger.charger_id)
            self.held_cars.pop(charger.charger_id, None)
            self.pending_stops.discard(charger.charger_id)
            self.interrupted_stops.discard(charger.charger_id)
            self.control_state_dirty = True

    def sync_held(self):
        """Line the shared loop's record up with released_by_predbat, the record that survives a restart.

        A charger Predbat stopped is held as stopped, so the shared loop knows to release it; one
        held as stopped that is no longer owed a release is dropped.
        """
        for charger_id in self.released_by_predbat:
            if charger_id in self.transport.chargers:
                self.charger_control_state.setdefault(charger_id, False)
        for charger_id, charge in list(self.charger_control_state.items()):
            if charge is False and charger_id not in self.released_by_predbat:
                del self.charger_control_state[charger_id]

    async def settle_released(self):
        """Settle every charger owed a release whose situation has changed, whether or not control runs.

        Back to "default": nothing is owed. Unplugged while stopped, or while its state is not known
        since a restart: released before it is forgotten, as a stop that outlived the unplug would
        hold the next car too. Done here rather than in the shared loop, which leaves an unplugged
        charger alone.
        """
        now = time.time()
        for charger_id in sorted(self.released_by_predbat):
            charger = self.transport.chargers.get(charger_id)
            if charger is None or is_stale(charger, now):
                continue
            if charger_id in self.uncertain_stops and charger.release_state == "released":
                self.uncertain_stop_sent.discard(charger_id)
            if self.stop_unconfirmed(charger):
                continue
            if charger.release_state == "default":
                self.forget(charger)
            elif charger.pilot_status == "A":
                # Stopped, or not yet known to be otherwise since a restart
                self.log("Info: hypervolt: the car was unplugged from {}".format(charger.name or charger.charger_id))
                await self.guarded(self.charger_control_release_one(charger, False), charger)

    async def guarded(self, action, charger=None):
        """Run a control step so that a refused or failed command is reported rather than failing the run.

        A refusal is warned about once, as it repeats every cycle; a sign in failure is not an
        HypervoltApiError, so it still reaches run().
        """
        try:
            await action
        except ChargerControlDeferred:
            return
        except HypervoltRefusedError as exc:
            if not self.refusal_warned:
                self.log("Warn: hypervolt: charge control refused: {}. Monitoring continues".format(exc))
                self.refusal_warned = True
        except HypervoltApiError as exc:
            self.log("Warn: hypervolt: charge control failed{}: {}".format(" for {}".format(charger.name or charger.charger_id) if charger else "", exc))

    def manual_car(self, charger):
        """Resolve the current physical target again, including after a restart or inventory change."""
        key = charger.charger_id
        if key not in self.listed_charger_ids or self.transport.chargers.get(key) is not charger:
            return None
        if self.explicit_car_index:
            car = self.explicit_car_number()
            if not self.automatic or self.listed_charger_ids != {key} or car is None or self.charger_control_assignment_conflict(car):
                return None
            return car
        return self.car_order.index(key) if key in self.car_order else None

    @writes
    async def reconcile_manual_stop(self, charger):
        """Finish an interrupted user pause even in a cheap window. A marker is not proof of a STOP."""
        key = charger.charger_id
        if self.manual_charge_block() or self.charger_control_guest or not self.permission_fresh(charger) or self.queued_for(charger):
            return
        car = self.manual_car(charger)
        if car is None or self.charger_control_octopus_drives_charger(car) is not False:
            return
        if charger.release_state == "default":
            if charger.awaiting_pause_snapshot:
                return
            await self.send_command(charger, release_command(False))
            charger.awaiting_pause_snapshot = True
        elif charger.release_state != "released" or charger.charging:
            return
        if not self.pause_queued(f"switch.{self.entity_prefix(charger)}_charging"):
            self.manual_stop_due.discard(key)
            self.control_state_dirty = True

    async def control_tick(self, now):
        """Run one cycle of charge control on the shared loop.

        With control off, continue trying eligible hand-backs for stops Predbat owns.
        """
        self.stop_save_cancelled = False
        try:
            for key in sorted(self.manual_stop_due & self.manual_pauses):
                charger = self.transport.chargers.get(key)
                if charger:
                    await self.guarded(self.reconcile_manual_stop(charger), charger)
            if self.explicit_car_index:
                ready = self.configure_explicit_car(now)
                if self.charger_control_read_only_now() or (self.storage is not None and not self.control_state_loaded):
                    return
                driving = self.charger_control_active and self.charger_control_enabled and not self.charger_control_guest
                if self.explicit_car_assignment:
                    car, key, handle = self.explicit_car_assignment
                    owner = self.held_cars.get(key)
                    if owner is not None and owner != car and any(self.charger_control_octopus_drives_charger(index) is not False for index in (owner, car)):
                        return
                    # A lost stop reply is not a reason to release the charger or to wait forever
                    # in release-only mode. Let the same binding retry from its fresh plan. Keep
                    # the durable pending stop until the charger actually reports the pause.
                    if driving and key in self.pending_stops and owner == car and key not in self.charger_control_force_holds:
                        if self.charger_control_octopus_drives_charger(car) is not False:
                            return
                        self.explicit_car_hand_back.discard(key)
                if self.explicit_car_error or self.explicit_car_hand_back & self.listed_charger_ids:
                    if self.control_state_loaded or self.storage is None:
                        self.sync_held()
                        await self.guarded(self.charger_control_release())
                        await self.guarded(self.charger_control_force_hold_tick(now, release_only=True))
                        self.explicit_car_hand_back.intersection_update(self.released_by_predbat | self.charger_control_force_holds.keys())
                    return
                if not ready:
                    # An invalid plan can outlast the prediction. Only finish an already
                    # controlled window, never start or refresh from partially published data.
                    if driving and self.charger_control_windows and (not self.base.plan_valid or self.prediction_in_progress()):
                        await self.guarded(self.charger_control_drive_one(car, key, handle, now, stop_only=True), handle)
                    return
            await self.settle_released()
            self.sync_held()
            if not self.charger_control_active:
                if self.charger_control_state:
                    if not self.release_announced:
                        self.log("Info: hypervolt: releasing the chargers because charge control is not enabled")
                        self.release_announced = True
                    await self.guarded(self.charger_control_release())
                # An Octopus-led car's charger: only a hold for a slot cancelled for an export runs
                if self.charger_control_force_tick_wanted():
                    await self.guarded(self.charger_control_force_tick(now))
                return
            await self.guarded(self.charger_control_tick(now))
            if self.charger_control_released is not None and self.released_by_predbat:
                # The shared loop releases once per reason; a charger that could not be sent the release
                # then (not heard from) is still owed, so it is tried again each cycle until it goes through
                self.sync_held()
                await self.guarded(self.charger_control_release())
        finally:
            if self.control_state_dirty and not self.stop_save_cancelled:
                await self.save_control_state()

    async def final(self):
        """Close every socket so a restart leaves no reader task behind."""
        if self.transport:
            await self.transport.close()


def print_charger_table(chargers):  # pragma: no cover
    """Print a summary of each charger's state."""
    print("{:<22} {:<16} {:<13} {:>4} {:>8} {:>9} {:>12} {:>6} {:<10} {:>8}".format("CHARGER", "NAME", "STATUS", "API", "PILOT", "POWER W", "SESSION kWh", "MAX A", "MODE", "RELEASE"))
    for charger in chargers:
        print(
            "{:<22} {:<16} {:<13} {:>4} {:>8} {:>9.0f} {:>12} {:>6} {:<10} {:>8}".format(
                charger.charger_id,
                charger.name[:16],
                status_text(charger),
                charger.api_version,
                charger.pilot_status or "-",
                charger.power_w,
                "-" if charger.session_energy_kwh is None else "{:.3f}".format(charger.session_energy_kwh),
                charger.max_current_a or "-",
                charger.charge_mode or "-",
                charger.release_state or "-",
            )
        )


async def run_hypervolt_cli(args):  # pragma: no cover
    """Sign in, connect to every charger, print what arrives, and optionally send one command."""
    transport = HypervoltTransport(print, args.username, args.password)
    if args.raw:
        transport.raw_log = lambda label, message: print("{} {}".format(label, json.dumps(message, sort_keys=True, default=str)))
    chargers = await transport.list_chargers()
    if not chargers:
        print("No chargers found on this account")
        return
    print("Chargers: {}".format(", ".join("{} ({})".format(charger["id"], charger.get("model", "?")) for charger in chargers)))
    for charger in chargers:
        await transport.connect(charger["id"])
    try:
        print("Listening for {}s...".format(args.wait))
        await asyncio.sleep(args.wait)
        print("")
        print_charger_table(transport.chargers.values())

        target = str(args.charger) if args.charger is not None else str(chargers[0]["id"])
        if target not in transport.chargers:
            print("\nCharger {} is not on this account".format(target))
            return
        command = None
        if args.start:
            command = release_command(True)
        elif args.stop:
            command = release_command(False)
        elif args.max_current is not None:
            command = max_current_command(args.max_current)
        elif args.mode:
            command = charge_mode_command(transport.chargers[target].api_version, args.mode)
        if not command:
            return
        print("\nSending {} {} to {}...".format(command[0], json.dumps(command[1]), target))
        print("Reply: {}".format(json.dumps(await transport.request(target, command[0], command[1]), default=str)))
        print("Listening for {}s for the change...".format(args.wait))
        await asyncio.sleep(args.wait)
        print_charger_table([transport.chargers[target]])
    finally:
        await transport.close()


def main():  # pragma: no cover
    """Main function for command line execution."""
    parser = argparse.ArgumentParser(description="Test the Hypervolt API. Use --raw to capture messages for the test fixtures")
    parser.add_argument("--username", required=True, help="Hypervolt account email address")
    parser.add_argument("--password", default=None, help="Hypervolt account password. Leave it out to be asked for it, which keeps it out of your shell history and the process list")
    parser.add_argument("--raw", action="store_true", help="Print every message sent and received, as JSON, with the token hidden")
    parser.add_argument("--wait", type=int, default=20, help="Seconds to listen for messages before printing, and again after a command (default 20)")
    parser.add_argument("--charger", default=None, help="Charger id to control; defaults to the first one")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--start", action="store_true", help="Let the charger charge (release false)")
    group.add_argument("--stop", action="store_true", help="Stop the charger (release true)")
    group.add_argument("--max-current", type=int, default=None, help="Set the maximum charging current in amps (6-32)")
    group.add_argument("--mode", choices=CHARGE_MODES + [CHARGE_MODE_BATTERY_SAFE], default=None, help="Set the charge mode")
    args = parser.parse_args()
    if args.password is None:
        args.password = getpass.getpass("Hypervolt password: ")
    try:
        asyncio.run(run_hypervolt_cli(args))
    except HypervoltError as exc:
        # A refused command or a failed sign in is an answer, not a crash
        print("\nHypervolt call failed: {}".format(exc))


if __name__ == "__main__":
    main()
