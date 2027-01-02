# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init


"""SolaX Cloud API integration.

Cloud API client for SolaX inverters with OAuth-style authentication.
Supports multi-plant configurations, working mode control, and battery
schedule management via the SolaX OpenAPI.
"""

import aiohttp
import asyncio
import json
import argparse
import traceback
from math import isfinite
from datetime import datetime, timezone, timedelta
from bindings import INVERT_SETTINGS, SITE_SETTINGS, SUMMED_SETTINGS, slot_value
from component_base import ComponentBase, writes
from coordinator import inverter_record
from mock_base import MockBase as SharedMockBase

SOLAX_TIMEOUT = 20
SOLAX_RETRIES = 5
SOLAX_MIN_RESERVE_PERCENT = 10  # SolaX Cloud clamps target_soc/reserve controls to this floor; see control_info()
SOLAX_INVERTER_TYPES = ("sx4", "solax", "solaxcloud")  # inverter_type values of a hand-written SolaX slot: the Modbus template (templates/solax_sx4.yaml) or SolaX Cloud by hand
SOLAX_TEST_MODE_DURATION = 60 * 60  # Default timeOfDuration (seconds) for the standalone CLI raw commands
SOLAX_MIN_MODE_DURATION = 60  # Shortest timeOfDuration (seconds) that can be requested
SOLAX_CONTROL_RETRY_BACKOFF = 5 * 60  # First wait (seconds) before retrying a control mode the inverter rejected
SOLAX_CONTROL_RETRY_MAX = 60 * 60  # Longest wait (seconds) between retries of a rejected control mode
# nextMotion values, the action the inverter takes once a VPP mode ends
SOLAX_NEXT_MOTION_EXIT = 160  # Exit remote control
SOLAX_NEXT_MOTION_SELF_CONSUME = 161  # Back to self-consume charge/discharge mode
# Raw commands that can be issued one at a time from the standalone CLI, see run_test_command()
SOLAX_TEST_COMMANDS = [
    "self_consume",
    "self_consume_charge_only",
    "exit_vpp",
    "soc_target",
    "positive_negative",
    "work_mode_selfuse",
    "work_mode_feedin",
]
SOLAX_PLANT_INFO_MAX_AGE = 8 * 60  # Plant info is static, re-poll it once the data is this many minutes old
SOLAX_DEVICE_INFO_MAX_AGE = 30  # Device info changes rarely, re-poll it once the data is this many minutes old
SOLAX_CACHE_EXPIRY_HOURS = 24  # Cached plant and device info is discarded by the storage layer after this long
SOLAX_INFO_RETRY_MINUTES = 5  # Wait this long before retrying a plant or device info read that failed
SOLAX_COUNTER_DIP_HOLD_HOURS = 24  # A lifetime counter reading below its last published value is held this long before the lower value is taken as a genuine reset
SOLAX_COUNTER_SAVE_MINUTES = 15  # The last counter values are saved to storage this often, a dip starting or ending is saved at once
SOLAX_COUNTER_EXPIRY_DAYS = 30  # Saved counter state is discarded by the storage layer after this long
SOLAX_COMMAND_RETRY_DELAY = 2.0
SOLAX_COMMAND_MAX_RETRIES = 8
SOLAX_REGIONS = {
    "eu": "openapi-eu.solaxcloud.com",  # cspell:disable-line
    "us": "openapi-us.solaxcloud.com",  # cspell:disable-line
    "cn": "openapi.solaxcloud.com",  # cspell:disable-line
}

# Business type constants
BUSINESS_TYPE_RESIDENTIAL = 1
BUSINESS_TYPE_COMMERCIAL = 4

# Device type mapping (for businessType=4 Commercial & Industrial)
SOLAX_DEVICE_TYPE_INVERTER = 1
SOLAX_DEVICE_TYPE_BATTERY = 2
SOLAX_DEVICE_TYPE_METER = 3
SOLAX_DEVICE_TYPE_EV_CHARGER = 4
SOLAX_DEVICE_TYPES = {
    SOLAX_DEVICE_TYPE_INVERTER: "Inverter",
    SOLAX_DEVICE_TYPE_BATTERY: "Battery",
    SOLAX_DEVICE_TYPE_METER: "Meter",
    SOLAX_DEVICE_TYPE_EV_CHARGER: "EV Charger",
}

# Plant state mapping for Residential (businessType=1)
SOLAX_PLANT_STATE_RESIDENTIAL = {
    0: "Connecting",
    1: "Offline",
    2: "Online",
    # >1: Online (handled programmatically)
}

# Plant state mapping for Commercial & Industrial (businessType=4)
SOLAX_PLANT_STATE_COMMERCIAL = {
    0: "Offline",
    1: "Normal",
    2: "Failure",
    3: "Warning",
    4: "Connecting",
}

# Device status mapping for Inverter (deviceType=1)
SOLAX_INVERTER_STATUS = {
    100: "Waiting",
    101: "Self-check",
    102: "Normal",
    103: "Fault",
    104: "Permanent Fault Mode",
    105: "Update Mode",
    106: "EPS Check Mode",
    107: "EPS Mode",
    108: "Self Test",
    109: "Idle Mode",
    110: "Standby Mode",
    111: "Pv Wake Up Bat Mode",
    112: "Gen Check Mode",
    113: "Gen run Mode",
    114: "RSD Standby",
    130: "VPP mode",
    131: "TOU-Self use",
    132: "TOU-Charging",
    133: "TOU-Discharging",
    134: "TOU-Battery off",
    135: "TOU-Peak Shaving",
    136: "Normal Mode(Gen)",
    137: "Normal Mode(BAT-E)",
    138: "Normal Mode(BAT-H)",
    139: "EPS mode(BAT-H)",
    140: "Start Mode",
    141: "Normal Mode(R-1)",
    142: "Normal Mode(R-2)",
    143: "Normal Mode(R-3)",
    144: "Normal Mode(R-4)",
    145: "Normal Mode(R-5)",
    146: "Normal Mode(R-6)",
    147: "Normal Mode(R-7)",
    150: "Self Use",
    151: "Force Time Use",
    152: "Back Up Mode",
    153: "Feedin Priority",
    154: "Demand Mode",
    155: "ConstPowr Mode",
    160: "OpenAdr Mode",
    170: "STOP MODE",
    171: "DEBUG MODE",
    174: "Normal(Smart selfuse)",
    175: "Normal(Smart feedin)",
    176: "Normal(Smart Bat not discharge)",
    177: "Normal(WLV 0%)",
    1301: "Power Control Mode",
    1302: "Electric Quantity Target Control Mode",
    1303: "SOC Target Control Mode",
    1304: "Push Power -Positive/Negative Mode",
    1305: "Push Power - Zero Mode",
    1306: "Self-Consume -Charge/Discharge Mode",
    1307: "Self-Consume - Charge Only Mode",
    1308: "PV&BAT Individual Setting- Duration Mode",
    1309: "PV&BAT Individual Setting-Target SOC Mode",
}

# Battery status mapping for Residential (deviceType=2, businessType=1)
SOLAX_BATTERY_STATUS_RESIDENTIAL = {
    0: "Idle",
    1: "Work",
}

# Battery status mapping for Commercial & Industrial (deviceType=2, businessType=4)
SOLAX_BATTERY_STATUS_COMMERCIAL = {
    0: "Idle",
    1: "Standby",
    2: "Discharge Pre-Charge",
    3: "Charge-to-discharge pre-charge",
    4: "Discharging",
    5: "Discharging Fault",
    6: "Charge switching current limit",
    7: "Charge Self-Test",
    8: "Charge Pre-Charge",
    9: "Charging",
    10: "Charging Fault",
    11: "Power Off Status",
}

# EV Charger status mapping (deviceType=4)
SOLAX_EV_CHARGER_STATUS = {
    0: "Available",
    1: "Preparing",
    2: "Charging",
    3: "Finish",
    4: "Faulted",
    5: "Unavailable",
    6: "Reserved",
    7: "SuspendedEV",
    8: "SuspendedEVSE",
    9: "Update",
    10: "CardActivation",
    11: "StartDelay",
    12: "ChargPause",  # cspell:disable-line
    13: "Stopping",
}

# EV Charger working mode mapping (deviceType=4, deviceWorkingMode field)
SOLAX_EV_CHARGER_WORKING_MODE = {
    0: "STOP",
    1: "FAST",
    2: "ECO",
    3: "GREEN",
}

# Device command delivery result status mapping
SOLAX_COMMAND_STATUS_OFFLINE = 1
SOLAX_COMMAND_STATUS_FAILED = 2
SOLAX_COMMAND_STATUS_ISSUE_SUCCESS = 3
SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS = 4
SOLAX_COMMAND_STATUS_EXECUTION_FAILED = 5
SOLAX_COMMAND_STATUS_TIMEOUT = 6

SOLAX_COMMAND_STATUS = {
    1: "Device Offline",
    2: "Command issuance failed",
    3: "Command issuance succeeded",
    4: "Device execution succeeded",
    5: "Device execution failed",
    6: "Execution timed out",
}

# API response code mapping
SOLAX_API_CODES = {
    10000: "Operation successful",
    10001: "Operation failed",
    11500: "System busy, please try again later",
    10200: "Operation abnormality, please see the specific message content for details",
    10400: "Request not authenticated",
    10401: "Username or password incorrect",
    10402: "Request access_token authentication failed",
    10403: "Interface has no access rights",
    10404: "Callback function not configured",
    10405: "The number of API calls has been used up",
    10406: "The API call rate has reached the upper limit, please try again later",
    10500: "User has no device data permission",
}

# Device model mapping for Residential (businessType=1)
# The SolaxCloud INVERTER_DEF row's behaviour, stated in every discovery record so the record alone
# rebuilds the row (coordinator.inverter_definition()).
SOLAX_CAPABILITIES = {
    "support_charge_freeze": True,
    "support_discharge_freeze": True,
    "support_feedin_first": True,
    "can_span_midnight": True,
    "charge_discharge_with_rate": False,
    "charge_control_immediate": False,
    "target_soc_used_for_discharge": True,
}

SOLAX_DEVICE_MODEL_RESIDENTIAL = {
    1: {  # Inverter
        1: "X1-LX", 2: "X-Hybrid", 3: "X1-Hybrid-G3", 4: "X1-Boost/Air/Mini", 5: "X3-Hybrid-G1/G2",  # cspell:disable-line
        6: "X3-20K/30K", 7: "X3-MIC/PRO", 8: "X1-Smart", 9: "X1-AC", 10: "A1-Hybrid",  # cspell:disable-line
        11: "A1-FIT", 12: "A1", 13: "J1-ESS", 14: "X3-Hybrid-G4", 15: "X1-Hybrid-G4",  # cspell:disable-line
        16: "X3-MIC/PRO-G2", 17: "X1-SPT", 18: "X1-Boost-G4", 19: "A1-HYB-G2", 20: "A1-AC-G2",  # cspell:disable-line
        21: "A1-SMT-G2", 22: "X1-Mini-G4", 23: "X1-IES", 24: "X3-IES", 25: "X3-ULT",  # cspell:disable-line
        26: "X1-SMART-G2", 27: "A1-Micro 1 in 1", 28: "X1-Micro 2 in 1", 29: "X1-Micro 4 in 1",  # cspell:disable-line
        31: "X3-AELIO", 32: "X3-HYB-G4 PRO", 33: "X3-NEO-LV", 34: "X1-VAST", 35: "X3-IES-P",  # cspell:disable-line
        36: "J3-ULT-LV-16.5K", 37: "J3-ULT-30K", 38: "J1-ESS-HB-2", 39: "C3-IES", 40: "X3-IES-A",  # cspell:disable-line
        41: "X1-IES-A", 43: "X3-ULT-GLV", 44: "X1-MINI-G4 PLUS", 46: "X1-Reno-LV", 47: "A1-HYB-G3",  # cspell:disable-line
        100: "X3-FTH", 101: "X3-MGA-G2", 102: "X1-Hybrid-LV", 103: "X1-Lite-LV", 104: "X3-GRAND-HV",  # cspell:disable-line
        105: "X3-FORTH-PLUS",  # cspell:disable-line
    },
    3: {  # Meter
        50: "Meter X", 176: "M1-40", 178: "M3-40", 179: "M3-40-Dual", 181: "M3-40-Wide",  # cspell:disable-line
    },
    4: {  # EV Charger
        1: "X1/X3-EVC", 2: "X1/X3-EVC G1.1", 3: "X1/X3-HAC", 4: "J1-EVC", 5: "A1-HAC", 6: "C1/C3-HAC",  # cspell:disable-line
    },
}

# Verified residential string-inverter model codes, using the same API enum as above. These have
# no battery port: X1-Boost/Air/Mini, X1-Boost-G4, X1-Mini-G4 and X1-SMART-G2 respectively.
# https://www.solaxpower.com/our-products/x1-boost-g3.html
# https://kb.solaxpower.com/solution/detail/ff80808188eb4b920188f6abcad1006b
# Also X3-MIC/PRO-G2 (16), A1-Micro 1 in 1 (27), X1-Micro 2 in 1 (28), X1-Micro 4 in 1 (29) and
# X1-MINI-G4 PLUS (44): their data sheets list only PV input and AC output, with no battery section.
# https://www.solaxpower.com/uploads/file/solax-x3-mic-g2-datasheet-en.pdf
# https://www.solaxpower.com/uploads/file/solax-x3-pro-g2-datasheet-en.pdf
# https://www.solaxpower.com/uploads/file/solax-a1-micro-1-in-1-datasheet-en.pdf
# https://www.solaxpower.com/uploads/file/x1-microinverter-2-in-1-datasheet-en.pdf
# https://www.solaxpower.com/uploads/file/solax-x1-micro-4-in-1-datasheet-en.pdf
# https://www.solaxpower.com/uploads/file/solax-x1-mini-g4-plus-series-datasheet-en.pdf
SOLAX_PV_ONLY_MODELS_RESIDENTIAL = {4, 16, 18, 22, 26, 27, 28, 29, 44}

# Residential inverter model codes whose name in SOLAX_DEVICE_MODEL_RESIDENTIAL states how the battery is coupled,
# for the discovery record's hybrid value. AC-coupled battery inverters: X1-AC (9) and A1-AC-G2 (20). Hybrids: every
# name carrying Hybrid or HYB - X-Hybrid (2), X1-Hybrid-G3 (3), X3-Hybrid-G1/G2 (5), A1-Hybrid (10), X3-Hybrid-G4 (14),
# X1-Hybrid-G4 (15), A1-HYB-G2 (19), X3-HYB-G4 PRO (32), A1-HYB-G3 (47) and X1-Hybrid-LV (102). Any other code names
# no coupling (X1-IES, X3-ULT, ...), so it says nothing.
SOLAX_AC_COUPLED_MODELS_RESIDENTIAL = {9, 20}
SOLAX_HYBRID_MODELS_RESIDENTIAL = {2, 3, 5, 10, 14, 15, 19, 32, 47, 102}

# Device model mapping for Commercial & Industrial (businessType=4)
SOLAX_DEVICE_MODEL_COMMERCIAL = {
    1: {  # Inverter
        1: "X3-AELIO", 2: "X3-TRENE-100KI", 3: "X3-TRENE-100K", 4: "X3-TRENE", 16: "X3-PRO G2",  # cspell:disable-line
        31: "X3-AELIO", 42: "X3-AELIO", 100: "X3-FORTH", 101: "X3-MEGA G2", 104: "X3-GRAND",  # cspell:disable-line
        105: "X3-FORTH PLUS",  # cspell:disable-line
    },
    2: {  # Battery
        1: "TB-HR140", 2: "TB-HR522", 145: "TSYS-HS51", 163: "TR-HR140",  # cspell:disable-line
    },
    3: {  # Meter
        0: "DTSU666-CT", 1: "DTSU666-CT", 2: "DTSU666-CT", 3: "DTSU666-CT",  # cspell:disable-line
        4: "Wi-BR DTSU666-CT", 5: "Wi-BR DTSU666-CT", 6: "CT", 7: "DTSU666-CT",  # cspell:disable-line
        8: "UMG 103-CBM", 9: "M3-40-Dual", 10: "M3-40", 11: "PRISMA-310A",  # cspell:disable-line
    },
    4: {  # EV Charger
        8: "UMG 103-CBM", 9: "M3-40-Dual", 10: "M3-40", 11: "PRISMA-310A",  # cspell:disable-line
        1: "X1/X3-EVC", 2: "X1/X3-EVC G1.1", 3: "X1/X3-HAC", 4: "J1-EVC", 5: "A1-HAC", 6: "C1/C3-HAC",  # cspell:disable-line
    },
}

# Flag field mapping for Commercial & Industrial (businessType=4)
SOLAX_FLAG_COMMERCIAL = {
    None: "Not in parallel",
    0: "Master",
    1: "Slave",
}

BASE_TIME = datetime.strptime("00:00", "%H:%M")
OPTIONS_TIME = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M")) for minute in range(0, 24 * 60, 1)]
OPTIONS_TIME_FULL = [((BASE_TIME + timedelta(seconds=minute * 60)).strftime("%H:%M") + ":00") for minute in range(0, 24 * 60, 1)]

"""
SolaX management strategy


On startup set workmode to selfuse with no charging and allow discharge from 00:00 to 23:59

Inside a Predbat charge window use SOC target control mode (soc_target_control_mode) to reach target SOC by end of window
Inside a Predbat export window use SOC target control mode (soc_target_control_mode) to reach minimum SOC by end of window
Outside a Predbat window use self_consume_mode to avoid charging from grid and only discharge to support self consumption
For freeze charge use self_consume_charge_only_mode to avoid discharging to support self consumption
For freeze export - Use feedin_priority_mode to export to the grid and avoid discharging

HA Entity controls

On startup read the current HA control values and store them as the local schedule
Events will be used to trigger updates to the controls

Charge start time
Charge end time
Timed charge enable
Charge target SOC

- If charge target SOC == Current SOC then assume freeze charge

Export start time
Export end time
Timed export enable
Export target SOC

- If export target SOC == 99% then assume freeze export
"""


def as_int(value, default=0):
    """
    Safely convert a value to int, with a default fallback
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class SolaxAuthError(aiohttp.ClientError):
    """
    Raised when the SolaX Cloud API rejects a request due to an invalid/expired access token.
    Subclasses aiohttp.ClientError so request_wrapper() retries it exactly like a network error,
    re-entering _request_get_impl() which refreshes the token before the retried attempt.
    """


class SolaxAPI(ComponentBase):
    """
    SolaX Cloud API component for Predbat
    Handles authentication and plant information retrieval
    """

    # Discovery opt-in state, as class defaults so a test double that skips initialize() still has them
    automatic_config_done = False  # Opted in to the discovery coordinator, so run() does not ask again
    automatic_unavailable_warned = False  # Warned that there is no coordinator to configure the plants
    no_plant_warned = False  # Warned that no plant has both an inverter and a battery
    automatic_check_logged = frozenset()  # The checker's lines already logged, replaced (never mutated) as lines are added

    def initialize(self, client_id, client_secret, region="eu", plant_id=None, automatic=False, enable_controls=True, plant_sn=None):
        """
        Initialise the SolaX API component

        Args:
            client_id: SolaX Cloud client ID
            client_secret: SolaX Cloud client secret
            region: API region (eu, us, cn), defaults to eu
            plant_id: Optional specific plant ID to filter
            automatic: Enable automatic control
        """
        self.client_id = client_id
        self.client_secret = client_secret
        self.region = region
        self.plant_id = plant_id
        self.automatic = automatic
        self.current_mode_hash = None
        self.current_mode_hash_timestamp = None
        self.enable_controls = enable_controls
        self.freeze_charge_min_soc = None
        self.failed_mode_hash = None
        self.failed_mode_retry_time = None
        self.failed_mode_count = 0

        # Build base URL from region
        self.base_url = f"https://{SOLAX_REGIONS.get(region, SOLAX_REGIONS['eu'])}"

        # Token storage (memory only)
        self.access_token = None
        self.token_expiry = None

        # Data storage
        self.plant_list = []
        self.plant_info = []
        self.plant_inverters = {}
        self.plant_batteries = {}
        self.device_info = {}
        self.realtime_data = {}
        self.realtime_device_data = {}
        self.controls = {}

        # Which plants and devices failed their most recent realtime poll, stale data is not republished
        self.realtime_plant_failed = set()
        self.realtime_device_failed = set()

        # Plants whose PV energy has been built from their inverters, these never drop back to the plant total
        self.plant_pv_from_devices = {}  # Last measured sum, including a confirmed zero

        # Last value published for each lifetime counter and when it first read lower than that, so that a
        # counter which dips and recovers is held rather than the recovery being read as energy (GH#5388)
        self.counter_last = {}
        self.counter_dip_since = {}

        # The same state as restored from storage. The sensors do not survive a Home Assistant restart and the
        # dip start time is nowhere else, so both are saved (see save_counter_state)
        self.counter_stored = {}
        self.counter_save_due = False
        self.counter_saved = None

        # Plants already warned for having no inverter with PV inputs or a yield counter
        self.plant_no_pv_warned = set()

        # When the plant and device info was last read successfully, seeded from the storage cache on
        # startup so that a restart does not re-read data that is still current, plus when it was last
        # attempted so that a failing read is retried at a sensible rate rather than every cycle
        self.plant_info_updated = None
        self.plant_info_attempted = None
        self.device_info_updated = None
        self.device_info_attempted = None

        # Error tracking
        self.error_count = 0

        # Convert plant_sn to list
        if plant_sn is None:
            self.plant_sn_filter = []
        elif isinstance(plant_sn, str):
            self.plant_sn_filter = [plant_sn]
        else:
            self.plant_sn_filter = plant_sn

        self.log(f"SolaX API: Initialised with region={region}, base_url={self.base_url}")

    def _discovery_plants(self):
        """The plants automatic_config() configures, in its order: those with an inverter and a battery device."""
        plants = []
        for plant_id, inverter_sns in self.plant_inverters.items():
            if inverter_sns and any(device.get("plantId") == plant_id and device.get("deviceType") == 2 for device in self.device_info.values()):
                plants.append(plant_id)
        return plants

    def _discovery_hybrid(self, plant):
        """The plant record's hybrid value from its inverters' residential model codes, or None when none states it.

        Each inverter states only what its own model code names (SOLAX_AC_COUPLED_MODELS_RESIDENTIAL False,
        SOLAX_HYBRID_MODELS_RESIDENTIAL True, any other code nothing). SolaX gives one record per plant, so the
        plant's verdicts combine as the coordinator combines records: any AC-coupled unit -> False, else any
        hybrid -> True, else None. A device on the commercial table (businessType 4) says nothing, as its codes
        mean other models. The model code is static device info, so the value does not move between polls.
        """
        verdicts = set()
        for device_sn in self.plant_inverters.get(plant, []):
            device = self.device_info.get(device_sn, {})
            # Older cached records omit businessType; the normal discovery path is residential.
            if as_int(device.get("businessType", BUSINESS_TYPE_RESIDENTIAL)) != BUSINESS_TYPE_RESIDENTIAL:
                continue
            code = as_int(device.get("deviceModel"), None)
            if code in SOLAX_AC_COUPLED_MODELS_RESIDENTIAL:
                verdicts.add(False)
            elif code in SOLAX_HYBRID_MODELS_RESIDENTIAL:
                verdicts.add(True)
        if False in verdicts:
            return False
        if True in verdicts:
            return True
        return None

    def _discovery_entities(self, plant, first):
        """Every setting automatic_config() binds for one plant, as discovery entity descriptors.

        Entity ids use the raw plantId and the same f-strings automatic_config() uses, so the two cannot
        drift; tests/test_solax.py checks they agree both ways. battery_power is published with the
        opposite sign to Predbat's convention (battery_power_invert), hence invert. battery_min_soc has no
        entity: automatic_config() sets the constant floor SolaX Cloud clamps to, so it is a value
        stand-in. battery_temperature_history is site-wide and bound from the first plant only (D15).
        """
        stem = f"{self.prefix}_solax_{plant}"
        load_stem = f"{stem}_{self.plant_inverters[plant][0]}"

        def sensor(leaf, unit=None, prefix=stem, **fields):
            """A read-only binding to one of the plant's published sensors."""
            descriptor = {"entity_id": f"sensor.{prefix}_{leaf}", "access": "r", **fields}
            if unit:
                descriptor["unit"] = unit
            return descriptor

        def control(domain, leaf, **fields):
            """A binding to one of the control entities Predbat writes."""
            return {"entity_id": f"{domain}.{stem}_{leaf}", "access": "rw", "domain": domain, **fields}

        entities = {
            "load_today": sensor("total_load", "kWh"),
            "import_today": sensor("total_imported", "kWh"),
            "export_today": sensor("total_exported", "kWh"),
            "pv_today": sensor("pv_yield", "kWh"),
            "battery_power": sensor("battery_charge_discharge_power", "W", invert=True),
            "grid_power": sensor("grid_power", "W"),
            "pv_power": sensor("pv_power", "W"),
            "load_power": sensor("load_power", "W", prefix=load_stem),
            "battery_scaling": sensor("battery_soh", prefix=load_stem),
            "battery_temperature": sensor("battery_temperature", "°C"),
            "soc_max": sensor("battery_capacity", "kWh"),
            "soc_kw": sensor("battery_soc", "kWh"),
            "battery_rate_max": sensor("battery_max_power", "W"),
            "inverter_limit": sensor("inverter_max_power", "W"),
            "reserve": control("number", "setting_reserve", unit="%"),
            "battery_min_soc": {"value": SOLAX_MIN_RESERVE_PERCENT, "access": "r"},
            "charge_start_time": control("select", "battery_schedule_charge_start_time", format="HH:MM:SS"),
            "charge_end_time": control("select", "battery_schedule_charge_end_time", format="HH:MM:SS"),
            "charge_limit": control("number", "battery_schedule_charge_target_soc", unit="%"),
            "scheduled_charge_enable": control("switch", "battery_schedule_charge_enable"),
            "charge_rate": control("number", "battery_schedule_charge_rate", unit="W"),
            "scheduled_discharge_enable": control("switch", "battery_schedule_export_enable"),
            "discharge_target_soc": control("number", "battery_schedule_export_target_soc", unit="%"),
            "discharge_start_time": control("select", "battery_schedule_export_start_time", format="HH:MM:SS"),
            "discharge_end_time": control("select", "battery_schedule_export_end_time", format="HH:MM:SS"),
            "discharge_rate": control("number", "battery_schedule_export_rate", unit="W"),
        }
        if first:
            entities["battery_temperature_history"] = sensor("battery_temperature", "°C")
        return entities

    def _discovery_ratings(self, plant):
        """The figures the plant's devices report, under Predbat's setting names (spec D14).

        inverter_limit sums the inverters' rated power. battery_rate_max is the battery devices' own
        rated power only - get_max_power_battery() falls back to the inverters' rating when a battery
        reports none, which is an estimate, not a rating. soc_max is the plant's reported capacity, never
        the fallback derived from the state of charge.
        """
        ratings = {}
        inverter_w = sum(float(self.device_info.get(sn, {}).get("ratedPower") or 0) for sn in self.plant_inverters.get(plant, [])) * 1000
        if inverter_w > 0:
            ratings["inverter_limit"] = inverter_w
        capacity = sum(float(info.get("batteryCapacity") or 0) for info in self.plant_info or [] if info.get("plantId") == plant)
        if capacity > 0:
            ratings["soc_max"] = capacity
        battery_w = sum(float(device.get("ratedPower") or 0) for device in self.device_info.values() if device.get("plantId") == plant and device.get("deviceType") == 2) * 1000
        if battery_w > 0:
            ratings["battery_rate_max"] = battery_w
        return ratings

    def build_discovery(self):
        """
        Describe the SolaX plants for the discovery catalogue.

        One record per plant automatic_config() configures - a plant with an inverter and a battery - in
        the same order, keyed by the plant's first inverter serial, with every inverter's serial in serials
        when there is more than one. SolaX ties batteries to the plant, not to an inverter, so the record
        stays "direct". The plantId is a cloud identifier and goes in account_ids, published readable like
        every identifier, as are the entity ids that embed it.

        Never reported: the plant name, the dongle (registerNo) serial and the API credentials.

        hybrid comes from the plant's inverter model codes (_discovery_hybrid()): False for an AC-coupled model,
        True for a Hybrid model, left out otherwise. The discovery coordinator sets inverter_hybrid from it.

        Returns None when no plant has both an inverter and a battery.
        """
        plants = self._discovery_plants()
        if not plants:
            return None
        models = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(1, {})
        inverters = []
        for index, plant in enumerate(plants):
            serials = list(self.plant_inverters[plant])
            device = self.device_info.get(serials[0], {})
            info = {"vendor": "SolaX"}
            if models.get(device.get("deviceModel")):
                info["model"] = models[device["deviceModel"]]
            if device.get("armVersion") or device.get("dspVersion"):
                info["firmware"] = "ARM {} DSP {}".format(device.get("armVersion", "?"), device.get("dspVersion", "?"))
            inverters.append(
                inverter_record(
                    "solax:{}".format(serials[0]),
                    connection="cloud",
                    inverter_type="SolaxCloud",
                    composition="direct",
                    serials=serials if len(serials) > 1 else None,
                    hybrid=self._discovery_hybrid(plant),
                    functions=["solar", "battery"],
                    capabilities=dict(SOLAX_CAPABILITIES),
                    hardware_ids={"serial": serials[0]},
                    account_ids={"plant_id": str(plant)},
                    info=info,
                    ratings=self._discovery_ratings(plant),
                    entities=self._discovery_entities(plant, index == 0),
                )
            )
        return {"automatic": self.automatic, "inverters": inverters}

    async def automatic_config(self):
        """Hand the SolaX plants to the discovery coordinator, which configures them from build_discovery()'s records.

        SolaX writes no inverter binding itself: it opts in with the coordinator's defaults - no setting skipped or kept,
        and no PV-only record, as a plant without a battery gets no record - and the coordinator binds what each plant's
        record names. Inverter slots configured by hand in apps.yaml keep their place.

        Returns True once opted in, so run() asks only once; a plant that appears later is configured from that later
        report. Returns False, logging one Warn, when no plant has both an inverter and a battery (run() then reports the
        component as failing, as it did when this raised) or when there is no coordinator (a bare base). Never raises.
        """
        if not self.automatic:
            return False
        if not self._discovery_plants():
            if not self.no_plant_warned:
                self.no_plant_warned = True
                self.log("Warn: SolaX API: No plants with inverters and batteries found, cannot configure")
            return False
        # SolaX's entities are named by the plant id (predbat_solax_<plant>_...): a hand-written slot naming it is that plant
        if self.allow_automatic_config(match_account_ids=True):
            self.log("SolaX API: discovery configures the plants from this component's report")
            # The coordinator configures args when it has this component's report; file it now rather than at the next cycle
            self.refresh_discovery()
            return True
        if not self.automatic_unavailable_warned:
            self.automatic_unavailable_warned = True
            self.log("Warn: SolaX API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured")
        return False

    def _legacy_bindings(self):
        """The previous automatic configuration as {setting: value}: what automatic_config() bound with set_arg, one entry per plant in _discovery_plants() order.

        Pure: it writes nothing. {} when no plant has both an inverter and a battery (the previous automatic_config()
        raised then). battery_power_invert keeps the string "True" the previous configuration wrote.
        """
        plants = self._discovery_plants()
        if not plants:
            return {}
        stems = ["{}_solax_{}".format(self.prefix, plant) for plant in plants]
        bindings = {"inverter_type": ["SolaxCloud" for _ in plants], "num_inverters": len(plants)}
        entities = {
            "load_today": "sensor.{}_total_load",
            "import_today": "sensor.{}_total_imported",
            "export_today": "sensor.{}_total_exported",
            "pv_today": "sensor.{}_pv_yield",
            "battery_power": "sensor.{}_battery_charge_discharge_power",
            # PV and grid power are plant sensors summed over every inverter
            "grid_power": "sensor.{}_grid_power",
            "pv_power": "sensor.{}_pv_power",
            "battery_temperature": "sensor.{}_battery_temperature",
            "soc_max": "sensor.{}_battery_capacity",
            "soc_kw": "sensor.{}_battery_soc",
            "battery_rate_max": "sensor.{}_battery_max_power",
            "inverter_limit": "sensor.{}_inverter_max_power",
            "reserve": "number.{}_setting_reserve",
            "charge_start_time": "select.{}_battery_schedule_charge_start_time",
            "charge_end_time": "select.{}_battery_schedule_charge_end_time",
            "charge_limit": "number.{}_battery_schedule_charge_target_soc",
            "scheduled_charge_enable": "switch.{}_battery_schedule_charge_enable",
            "charge_rate": "number.{}_battery_schedule_charge_rate",
            "scheduled_discharge_enable": "switch.{}_battery_schedule_export_enable",
            "discharge_target_soc": "number.{}_battery_schedule_export_target_soc",
            "discharge_start_time": "select.{}_battery_schedule_export_start_time",
            "discharge_end_time": "select.{}_battery_schedule_export_end_time",
            "discharge_rate": "number.{}_battery_schedule_export_rate",
        }
        for setting, pattern in entities.items():
            bindings[setting] = [pattern.format(stem) for stem in stems]
        bindings["battery_power_invert"] = ["True" for _ in plants]
        # Load power and battery health are plant values too, published under the plant's first inverter
        bindings["load_power"] = ["sensor.{}_{}_load_power".format(stem, self.plant_inverters[plant][0]) for stem, plant in zip(stems, plants)]
        bindings["battery_scaling"] = ["sensor.{}_{}_battery_soh".format(stem, self.plant_inverters[plant][0]) for stem, plant in zip(stems, plants)]
        bindings["battery_min_soc"] = [SOLAX_MIN_RESERVE_PERCENT for _ in plants]
        # Historical data from the first plant's battery
        bindings["battery_temperature_history"] = "sensor.{}_battery_temperature".format(stems[0])
        return bindings

    def check_automatic_config(self, slots):
        """Compare _legacy_bindings() with live args for the slots discovery gave SolaX's plants; log and return one line per difference.

        Called by the coordinator after a configure pass that wrote one of this component's slots. Legacy entry i is the
        i-th plant, found in discovery_slot_map() by its device_id (slots, the coordinator's per-record list, is accepted
        for the interface and not needed). A plant with no slot that is not on standby is one Warn line. Per-plant
        settings are compared at that slot, battery_power_invert as a bool (the previous "True" is now the record's
        invert); num_inverters not at all, as hand-configured slots now keep their place. A summed setting is compared
        by content: each entity the legacy list counts must be in the live list, once. battery_temperature_history is
        compared only when SolaX holds the lowest discovered slot, as the coordinator takes a site setting from the
        lowest slot whose record carries it. A slot configured by hand as a SolaX inverter is a Warn
        (_check_manual_solax_slots()), including one written by hand as SolaxCloud. With no Warn it logs once that the two match.

        Threading contract, as Solis's: synchronous, no I/O, takes no lock of its own, never calls refresh_discovery()
        or allow_automatic_config(), changes no configuration and no health, and never raises - a failure is one Info
        line and gives []. Each distinct line is logged once per process.
        """
        try:
            return self._check_automatic_config()
        except Exception as e:
            self._log_check_once("Info: SolaX API: could not compare the discovery configuration with the previous automatic configuration: {}".format(e))
            return []

    def _log_check_once(self, line):
        """Log one check_automatic_config() line the first time it is seen in this process."""
        if line not in self.automatic_check_logged:
            self.automatic_check_logged = self.automatic_check_logged | {line}
            self.log(line)

    def _warn_check(self, warnings, line):
        """Keep and log (once) one check_automatic_config() Warn line."""
        warnings.append(line)
        self._log_check_once(line)

    def _check_manual_solax_slots(self, warnings, discovered, args):
        """Warn about each slot configured by hand as a SolaX inverter beside the SolaX Cloud plants discovery configures.

        A hand-written slot whose entities name the plant's inverter serial, or its plant id as a whole word (a SolaxCloud
        slot written as docs/apps-yaml-inverter.md describes), is taken over by discovery (bindings._matches()), so a slot still here
        names neither: typically one left over from the SolaX Modbus template (templates/solax_sx4.yaml), whose entities
        name neither. It may still be the same inverter, and if it is, it is counted twice and driven twice and needs
        removing from apps.yaml; the previous automatic configuration overwrote it. Keep this warning when the rest of the
        checker is retired.
        """
        types = args.get("inverter_type")
        for slot, inverter_type in enumerate(types if isinstance(types, (list, tuple)) else [types]):
            if slot not in discovered and isinstance(inverter_type, str) and inverter_type.strip().lower() in SOLAX_INVERTER_TYPES:
                self._warn_check(
                    warnings,
                    "Warn: SolaX API: inverter slot {} is configured by hand as {} beside the SolaX Cloud plant(s) discovery configures - if it is the same inverter, remove that slot from apps.yaml, or it is counted and driven twice".format(
                        slot, inverter_type
                    ),
                )

    def _check_automatic_config(self):
        """The body of check_automatic_config(), which catches anything it raises."""
        legacy = self._legacy_bindings()
        if not legacy:
            return []
        slot_of = self.discovery_slot_map()
        standby = {entry.get("device_id") for entry in self.discovery_standby()}
        args = self.base.args
        warnings = []
        slots = {}
        for index, plant in enumerate(self._discovery_plants()):
            device_id = "solax:{}".format(self.plant_inverters[plant][0])
            if device_id in slot_of:
                slots[index] = slot_of[device_id]
            elif device_id not in standby:
                self._warn_check(warnings, "Warn: SolaX API: discovery gave plant {} no slot, the previous automatic configuration would configure it".format(plant))

        if slots:
            self._check_manual_solax_slots(warnings, set(slot_of.values()), args)
        # The coordinator takes a site setting from the lowest discovered slot whose record carries it, which is another
        # source's when one holds a slot below SolaX's first plant
        first_slot = slots.get(0)
        site_elsewhere = first_slot is None or any(slot < first_slot for device_id, slot in slot_of.items() if not str(device_id).startswith("solax:"))

        for setting, value in legacy.items():
            if setting == "num_inverters" or (setting in SITE_SETTINGS and site_elsewhere):
                continue
            live = args.get(setting)
            if setting in SUMMED_SETTINGS:
                live_list = list(live) if isinstance(live, (list, tuple)) else ([] if live is None else [live])
                counted = [entry for entry in value if isinstance(entry, str)]
                missing = [entry for entry in counted if entry not in live_list]
                if missing:
                    self._warn_check(warnings, "Warn: SolaX API: discovery set {} to {}, the previous automatic configuration would also count {}".format(setting, live_list, missing))
                for entry in sorted({entry for entry in counted if live_list.count(entry) > 1}):
                    self._warn_check(warnings, "Warn: SolaX API: discovery lists {} {} times in {} - counted twice".format(entry, live_list.count(entry), setting))
            elif not isinstance(value, list):
                if live != value:
                    self._warn_check(warnings, "Warn: SolaX API: discovery set {} to {}, the previous automatic configuration would set {}".format(setting, live, value))
            else:
                for index, slot in sorted(slots.items()):
                    expected = slot_value(value, index)
                    actual = slot_value(live, slot)
                    if setting in INVERT_SETTINGS:
                        expected, actual = str(expected).lower() == "true", str(actual).lower() == "true"
                    if actual != expected:
                        self._warn_check(warnings, "Warn: SolaX API: discovery set {}[{}] to {}, the previous automatic configuration would set {}".format(setting, slot, actual, expected))

        if not warnings:
            self._log_check_once("SolaX API: discovery configuration matches the previous automatic configuration")
        return warnings

    async def select_event(self, entity_id, value):
        """
        Handle select events
        """
        if "_setting_" in entity_id:
            await self.write_setting_from_event(entity_id, value)
        elif "_battery_schedule_" in entity_id:
            await self.write_battery_schedule_event(entity_id, value)

    async def number_event(self, entity_id, value):
        if "_setting_" in entity_id:
            await self.write_setting_from_event(entity_id, value)
        elif "_battery_schedule_" in entity_id:
            await self.write_battery_schedule_event(entity_id, value)

    async def switch_event(self, entity_id, service):
        if "_battery_schedule_" in entity_id:
            await self.write_battery_schedule_event(entity_id, service)

    async def write_battery_schedule_event(self, entity_id, value):
        """
        Write a battery schedule based on an event

        Args:
            entity_id: Home Assistant entity ID
            value: New value
        """
        # Extract plant ID, direction, and field from entity_id
        # Entity format: {domain}.{prefix}_solax_{plant_id}_battery_schedule_{direction}_{field}
        parts = entity_id.split("_")
        try:
            solax_index = parts.index("solax")
            plant_id = parts[solax_index + 1]

            # Find direction and field
            if "charge" in parts:
                direction = "charge"
                charge_index = parts.index("charge")
                field = "_".join(parts[charge_index + 1:])
            elif "export" in parts:
                direction = "export"
                export_index = parts.index("export")
                field = "_".join(parts[export_index + 1:])
            else:
                self.log(f"SolaX API: Unable to parse direction from entity_id {entity_id}")
                return
        except (ValueError, IndexError):
            self.log(f"SolaX API: Unable to parse entity_id {entity_id}")
            return

        # Update controls dictionary
        if plant_id not in self.controls:
            self.log(f"Warn: SolaX API: No controls found for plant {plant_id}")
            return False
        if direction not in self.controls[plant_id]:
            self.log(f"Warn: SolaX API: No controls found for plant {plant_id} direction {direction}")
            return False

        if field == "enable":
            value = self.apply_service_to_toggle(self.controls[plant_id][direction].get(field, False), value)
        elif '_time' in field:
            # Ensure time is in HH:MM:SS format
            if len(value) == 5:
                value = value + ":00"
            if value not in OPTIONS_TIME_FULL:
                self.log(f"SolaX API: Invalid time value {value} for {entity_id}")
                return
        elif field in ['rate', 'target_soc']:
            try:
                value = int(value)
            except ValueError:
                self.log(f"SolaX API: Invalid number value {value} for {entity_id}")
                return
            item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self.control_info(plant_id, direction, field)
            value = max(min_value, min(max_value, value))

        self.controls[plant_id][direction][field] = value
        self.log(f"SolaX API: Updated battery schedule for plant {plant_id}, direction {direction}, field {field} to {value}")
        await self.publish_controls()

    async def write_setting_from_event(self, entity_id, value):
        """
        Write a control setting based on an event

        Example: number.predbat_solax_1618699116555534337_battery_schedule_charge_rate

        Args:
            entity_id: Home Assistant entity ID
            value: New value


        """
        # Extract plant ID, direction, and field from entity_id
        # Entity format: {domain}.{prefix}_solax_{plant_id}_setting_{field}
        parts = entity_id.split("_")
        try:
            solax_index = parts.index("solax")
            plant_id = parts[solax_index + 1]
            field = "_".join(parts[solax_index + 3:])
        except (ValueError, IndexError):
            self.log(f"SolaX API: Unable to parse entity_id {entity_id}")
            return

        # Update controls dictionary
        if plant_id not in self.controls:
            self.log(f"Warn: SolaX API: No controls found for plant {plant_id}")
            return False

        item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self.control_info(plant_id, None, field)

        if field_type == 'number':
            try:
                value = int(value)
            except ValueError:
                self.log(f"SolaX API: Invalid number value {value} for {entity_id}")
                return
            # Clamp to the range the entity advertises, a service call can set a value outside it and
            # the entity would then disagree with what is sent to the inverter
            if min_value is not None and max_value is not None:
                value = max(min_value, min(max_value, value))
        self.controls[plant_id][field] = value
        self.log(f"SolaX API: Updated control for plant {plant_id}, field {field} to {value}")
        await self.publish_controls()
        return True

    def inverter_expected(self, device_sn):
        """
        True unless the device info says the inverter is offline, an offline inverter is not expected to answer
        """
        return self.device_info.get(device_sn, {}).get("onlineStatus", 1) != 0

    def hold_counter_dip(self, entity_id, value):
        """
        Value to publish for a lifetime counter in kWh, held at the last published value while it reads lower

        SolaX can return a lower value for a lifetime counter for a while and then the right one again, and
        published as received the recovery is counted as energy for that day (GH#5388). The last published
        value is seeded from the sensor itself so that a dip straight after a restart is held too. A lower
        value that lasts SOLAX_COUNTER_DIP_HOLD_HOURS is taken as a genuine reset. Returns the last published
        value when there is no reading, or None if there has never been one

        The sensor is the first choice for the last published value as it is exact, the value restored from
        storage can be a few minutes old and is for when the sensor is gone
        """
        try:
            value = float(value)
        except (ValueError, TypeError):
            value = None
        last = self.counter_last.get(entity_id)
        if last is None:
            try:
                last = float(self.get_state_wrapper(entity_id, default=None))
            except (ValueError, TypeError):
                last = self.counter_stored.get(entity_id)
        if value is None:
            return last
        if last is not None and value < last:
            now = datetime.now(timezone.utc)
            if entity_id not in self.counter_dip_since:
                self.counter_dip_since[entity_id] = now
                self.counter_save_due = True
                self.log(f"Warn: SolaX API: {entity_id} read {value} which is lower than the last value {last}, keeping the last value")
            if now - self.counter_dip_since[entity_id] < timedelta(hours=SOLAX_COUNTER_DIP_HOLD_HOURS):
                self.counter_last[entity_id] = last
                return last
            self.log(f"Warn: SolaX API: {entity_id} has read lower than {last} for {SOLAX_COUNTER_DIP_HOLD_HOURS} hours, taking {value} as a reset")
        if self.counter_dip_since.pop(entity_id, None) is not None:
            self.counter_save_due = True
        self.counter_last[entity_id] = value
        return value

    async def load_counter_state(self):
        """
        Restore the lifetime counter state from storage: the last values, and when any dip in progress started

        Without the start time a restart would begin the hold period again, and a system restarted every day
        would hold the old total for ever after a genuine reset
        """
        if not self.storage:
            return
        cached = await self.storage.load("solax", "counters")
        if not isinstance(cached, dict):
            return
        measured = cached.get("plant_pv_from_devices")
        if isinstance(measured, dict):
            self.plant_pv_from_devices.update({key: value for key, value in measured.items() if isinstance(value, (int, float)) and value >= 0})
        for entity_id, value in (cached.get("last") or {}).items():
            try:
                self.counter_stored[entity_id] = float(value)
            except (ValueError, TypeError):
                pass
        for entity_id, since in (cached.get("dip_since") or {}).items():
            try:
                self.counter_dip_since.setdefault(entity_id, datetime.fromisoformat(since))
            except (ValueError, TypeError):
                pass
        self.log(f"SolaX API: Restored {len(self.counter_stored)} lifetime counter(s) from storage, {len(self.counter_dip_since)} held on a dip")

    async def save_counter_state(self):
        """
        Save the lifetime counter state to storage, at once when a dip started or ended and otherwise every
        SOLAX_COUNTER_SAVE_MINUTES

        Returns:
            True if the state was saved
        """
        if not self.storage or not self.counter_last:
            return False
        now = datetime.now(timezone.utc)
        if not self.counter_save_due and self.counter_saved and now - self.counter_saved < timedelta(minutes=SOLAX_COUNTER_SAVE_MINUTES):
            return False
        data = {"last": dict(self.counter_last), "dip_since": {entity_id: since.isoformat() for entity_id, since in self.counter_dip_since.items()}}
        data["plant_pv_from_devices"] = dict(self.plant_pv_from_devices)
        if not await self.storage.save("solax", "counters", data, format="json", expiry=now + timedelta(days=SOLAX_COUNTER_EXPIRY_DAYS)):
            return False
        self.counter_save_due = False
        self.counter_saved = now
        return True

    def get_inverter_last_yield(self, entity_plant_id, device_sn):
        """
        Last known lifetime yield of an inverter in kWh, or None if it has never given one

        The inverter's own total yield sensor is the record of it, which survives a restart, so an inverter
        which no longer answers stays in the plant sum rather than stepping it down. A read that comes back
        lower, 0.0 included, does not replace a known figure
        """
        device_yield = None
        if device_sn not in self.realtime_device_failed:
            device_yield = self.realtime_device_data.get(device_sn, {}).get("totalYield")
        return self.hold_counter_dip(f"sensor.{self.prefix}_solax_{entity_plant_id}_{device_sn}_total_yield", device_yield)

    def plant_has_pv_source(self, plant_id):
        """
        True if any inverter in the plant has PV inputs or a yield counter, a counter reading 0.0 included. An
        inverter that has not been read counts as having them
        """
        for device_sn in self.plant_inverters.get(plant_id, []):
            realtime = self.realtime_device_data.get(device_sn)
            if realtime is None or device_sn in self.realtime_device_failed or realtime.get("mpptMap") or realtime.get("pvMap") or realtime.get("totalYield") is not None:
                return True
        return False

    def use_zero_inverter_yield(self, plant_id, device_sn):
        """Keep a storage plant on its own lifetime counter, including across restart or panel installation.

        A hybrid without panels still reports tracker channels. Its plant yield includes battery AC output.
        Do not switch counters with daylight, or infer a measured zero from the old sensor or storage alone:
        earlier versions filled in a missing totalYield with zero.
        """
        if not self.plant_batteries.get(plant_id) or device_sn in self.realtime_device_failed:
            return False
        reading = self.realtime_device_data.get(device_sn) or {}
        if reading.get("totalYield") not in (0, "0", "0.0"):
            return False
        plant = next((item for item in self.plant_info if item.get("plantId") == plant_id), None)
        if not plant or plant.get("pvCapacity") not in (None, 0, "0", "0.0"):
            return False
        return True

    def get_plant_pv_yield(self, plant_id, plant_yield):
        """
        Lifetime PV energy for a plant in kWh, summed from its inverters rather than taken from the plant total

        The plant level totalYield includes the AC output of an AC-coupled battery inverter, so battery
        discharge reads as generation (GH#5356). Each inverter contributes its last known yield, a lifetime
        counter does not go backwards so a failed read cannot make the sum dip. An inverter with no yield of
        its own counts as 0, and a plant where no inverter has PV inputs either gives 0 rather than the plant
        total. Returns None when the value should be held, which is only when an inverter that should be
        answering failed its read and has never given a yield

        plant_id is the ID as SolaX gives it, which is what the inverters are stored under. The entity names
        use a tidied form of it
        """
        entity_plant_id = plant_id.lower().replace(" ", "_")
        pv_yield = 0.0
        inverters = self.plant_inverters.get(plant_id, [])
        for device_sn in inverters:
            device_yield = self.get_inverter_last_yield(entity_plant_id, device_sn)
            # Plant output also includes battery discharge. Without a generation counter we
            # cannot split it, and instantaneous panel power is not a lifetime energy reading.
            reading = self.realtime_device_data.get(device_sn) or {}
            missing_counter = device_yield in (None, 0) and reading.get("totalYield") is None and device_sn not in self.realtime_device_failed
            if missing_counter and plant_id in self.plant_pv_from_devices and plant_id not in self.plant_no_pv_warned:
                inputs = (reading.get("mpptMap") or {}, reading.get("pvMap") or {})
                if any(as_int(value) > 0 for channels in inputs for key, value in channels.items() if "Power" in key):
                    self.plant_no_pv_warned.add(plant_id)
                    self.log(f"Warn: SolaX API: Plant {plant_id} has a producing inverter without a yield counter. Its generation is missing from PV and household energy totals")
            if device_yield is None:
                read_ok = device_sn in self.realtime_device_data and device_sn not in self.realtime_device_failed
                if not read_ok and self.inverter_expected(device_sn):
                    return None
                device_yield = 0.0
            pv_yield += device_yield
        previous = self.plant_pv_from_devices.get(plant_id)
        if previous is not None and pv_yield == 0:
            # Partial discovery can hide a producer even after a restart. Hold just the PV
            # counter, so fresh import, export and battery readings still update the load.
            return previous
        if pv_yield > 0 or (len(inverters) == 1 and self.use_zero_inverter_yield(plant_id, inverters[0])):
            if previous is None or previous == 0 < pv_yield:
                self.counter_save_due = True
            self.plant_pv_from_devices[plant_id] = pv_yield
            return pv_yield
        # A plant with no PV inputs at all has no PV figure. Its plant total is the inverter AC output, which is
        # battery discharge, so 0 is published rather than that. Any PV on the site is on an inverter SolaX
        # does not measure, and the load then excludes whatever that PV supplies (GH#5388)
        if not self.plant_has_pv_source(plant_id):
            if plant_id not in self.plant_no_pv_warned:
                self.plant_no_pv_warned.add(plant_id)
                self.log(f"Warn: SolaX API: Plant {plant_id} has no inverter with PV inputs or a yield counter, PV today is published as 0. If the site has PV on another inverter it is not measured, and load today will be low by whatever that PV supplies")
            return 0.0
        # The inverters have PV inputs but report no yield of their own, so the plant total is the only PV figure there is
        return plant_yield

    def get_max_power_inverter(self, plant_id):
        rated_power = 0
        for device_id in self.plant_inverters.get(plant_id, []):
            try:
                rated_power += float(self.device_info.get(device_id, {}).get("ratedPower", 0))  # in kW
            except (TypeError, ValueError):
                pass
        return rated_power * 1000  # Convert to Watts

    def get_max_power_battery(self, plant_id):
        """
        Battery capability in Watts, using explicit battery ratings before inverter ratings.

        The inverter fallback excludes known residential PV-only models. Unknown models retain the
        existing fallback, as missing metadata is not evidence that an inverter has no battery port.
        This remains a rated-power estimate, not a measurement of the battery's DC charge limit.
        """
        rated_power = 0
        for device_id in self.plant_batteries.get(plant_id, []):
            try:
                power = float(self.device_info.get(device_id, {}).get("ratedPower", 0))  # in kW
                if isfinite(power) and power > 0:
                    rated_power += power
            except (TypeError, ValueError):
                pass
        if rated_power == 0:
            for device_id in self.plant_inverters.get(plant_id, []):
                device = self.device_info.get(device_id, {})
                # Older cached records omit businessType; the normal discovery path is residential.
                residential = as_int(device.get("businessType", BUSINESS_TYPE_RESIDENTIAL)) == BUSINESS_TYPE_RESIDENTIAL
                if residential and as_int(device.get("deviceModel")) in SOLAX_PV_ONLY_MODELS_RESIDENTIAL:
                    continue
                try:
                    power = float(device.get("ratedPower", 0))  # in kW
                    if isfinite(power) and power > 0:
                        rated_power += power
                except (TypeError, ValueError):
                    pass
        return rated_power * 1000  # Convert to Watts

    def get_max_soc_battery(self, plant_id):
        max_soc = 0
        for plant_info in self.plant_info:
            if plant_info.get("plantId") == plant_id:
                try:
                    max_soc += plant_info.get("batteryCapacity", 0)
                except (TypeError, ValueError):
                    pass
        ## Fallback to calculating from current SOC if not available
        if max_soc == 0:
            battery_soc, max_soc = self.get_current_soc_battery_kwh(plant_id)
        return max_soc  # in kWh

    def get_charge_discharge_power_battery(self, plant_id):
        total_power = 0
        for device_id in self.plant_batteries.get(plant_id, []):
            total_power += self.realtime_device_data.get(device_id, {}).get("chargeDischargePower") or 0
        return total_power  # in Watts

    def get_current_soc_battery_kwh(self, plant_id):
        current_soc = 0
        count_devices = 0
        battery_remainings = 0
        battery_size_max = 0
        for device_id in self.plant_batteries.get(plant_id, []):
            current_soc += self.realtime_device_data.get(device_id, {}).get("batterySOC") or 0
            battery_remainings += self.realtime_device_data.get(device_id, {}).get("batteryRemainings") or 0
            count_devices += 1
        if count_devices > 0:
            current_soc = current_soc / count_devices
            battery_size_max = round(battery_remainings * 100 / current_soc if current_soc > 0 else 0, 2)
        return battery_remainings, battery_size_max  # in kWh

    def get_battery_temperature(self, plant_id):
        temperature = 100.0
        for device_id in self.plant_batteries.get(plant_id, []):
            battery_temperature = self.realtime_device_data.get(device_id, {}).get("batteryTemperature")
            if battery_temperature is not None:
                temperature = min(battery_temperature, temperature)
        if temperature == 100.0:
            temperature = None
        return temperature

    def apply_service_to_toggle(self, current_value, service):
        """
        Apply a toggle service to the current value.
        """
        if service == "turn_on":
            current_value = True
        elif service == "turn_off":
            current_value = False
        elif service == "toggle":
            current_value = not current_value
        return current_value

    @writes
    async def apply_controls(self, plant_id):
        """
        Apply control settings to the plant

        Args:
            plant_id: Plant ID
        """
        if plant_id not in self.controls:
            self.log(f"Warn: SolaX API: No controls found for plant {plant_id}")
            return False

        # 1. Work out if the current time is inside a charge or export window
        now = datetime.now(self.local_tz)
        rated_power = self.get_max_power_battery(plant_id)
        sn_list = self.plant_inverters.get(plant_id, [])
        if not sn_list:
            self.log(f"Warn: SolaX API: No inverters found for plant {plant_id}")
            return False

        charge_window = False
        export_window = False

        current_soc_kwh, max_soc_kwh = self.get_current_soc_battery_kwh(plant_id)
        current_soc = int((current_soc_kwh / max_soc_kwh) * 100) if max_soc_kwh > 0 else 0
        reserve_soc = as_int(self.controls.get(plant_id, {}).get("reserve"), 10)
        charge_start_str = self.controls.get(plant_id, {}).get("charge", {}).get("start_time", "00:00:00")
        charge_end_str = self.controls.get(plant_id, {}).get("charge", {}).get("end_time", "00:00:00")
        charge_enable = self.controls.get(plant_id, {}).get("charge", {}).get("enable", False)
        charge_target_soc = as_int(self.controls.get(plant_id, {}).get("charge", {}).get("target_soc"), 100)
        charge_power = as_int(self.controls.get(plant_id, {}).get("charge", {}).get("rate"), rated_power)
        export_start_str = self.controls.get(plant_id, {}).get("export", {}).get("start_time", "00:00:00")
        export_end_str = self.controls.get(plant_id, {}).get("export", {}).get("end_time", "00:00:00")
        export_enable = self.controls.get(plant_id, {}).get("export", {}).get("enable", False)
        export_target_soc = as_int(self.controls.get(plant_id, {}).get("export", {}).get("target_soc"), 10)
        export_power = as_int(self.controls.get(plant_id, {}).get("export", {}).get("rate"), rated_power)

        if charge_enable:
            charge_start = now.replace(hour=int(charge_start_str.split(":")[0]), minute=int(charge_start_str.split(":")[1]), second=0, microsecond=0)
            charge_end = now.replace(hour=int(charge_end_str.split(":")[0]), minute=int(charge_end_str.split(":")[1]), second=0, microsecond=0)
            charge_end_minutes = charge_end.hour * 60 + charge_end.minute
            if charge_end <= charge_start:
                # Window spans midnight: slide the appropriate end so comparisons work.
                # If now is before the end time (we're in the after-midnight portion), pull start
                # back to yesterday so start < now < end.  Otherwise push end to tomorrow so the
                # window is treated as fully in the future (or already passed today).
                if now <= charge_end:
                    charge_start -= timedelta(days=1)
                else:
                    charge_end += timedelta(days=1)
            if charge_start <= now <= charge_end:
                charge_window = True
        if export_enable:
            export_start = now.replace(hour=int(export_start_str.split(":")[0]), minute=int(export_start_str.split(":")[1]), second=0, microsecond=0)
            export_end = now.replace(hour=int(export_end_str.split(":")[0]), minute=int(export_end_str.split(":")[1]), second=0, microsecond=0)
            export_end_minutes = export_end.hour * 60 + export_end.minute
            if export_end <= export_start:
                # Window spans midnight: same logic as charge window above.
                if now <= export_end:
                    export_start -= timedelta(days=1)
                else:
                    export_end += timedelta(days=1)
            if export_start <= now <= export_end:
                export_window = True

        # Export takes priority over charge (although overlapping windows should not be possible)
        if export_window:
            new_target_soc = max(export_target_soc, reserve_soc)
            new_end = export_end_minutes
            if new_target_soc >= current_soc:
                # Freeze export
                new_mode = "freeze_export"
                new_power = 0
                new_target_soc = current_soc
            else:
                new_mode = "export"
                new_power = -export_power
        elif charge_window:
            new_end = charge_end_minutes
            new_target_soc = max(charge_target_soc, reserve_soc)
            if (new_target_soc == reserve_soc) or (new_target_soc == current_soc):
                # Freeze charge
                new_mode = "freeze_charge"
                new_power = 0
                new_target_soc = current_soc
            elif new_target_soc < current_soc:
                # Target SOC is lower than current, go to ECO mode
                new_mode = "eco"
                new_power = 0
            else:
                new_mode = "charge"
                new_power = charge_power
        else:
            new_mode = "eco"
            new_target_soc = reserve_soc
            new_power = 0
            new_end = 0

        # Freeze charge holds the battery where it was when the window opened, the floor is not chased
        # upwards as PV charges the battery so that a long freeze does not rewrite the inverter repeatedly
        if new_mode == "freeze_charge":
            if self.freeze_charge_min_soc is None:
                self.freeze_charge_min_soc = max(reserve_soc, min(100, current_soc))
            new_min_soc = self.freeze_charge_min_soc
        else:
            self.freeze_charge_min_soc = None
            new_min_soc = reserve_soc

        # Clamp here rather than only inside set_default_work_mode, so that the mode hash, the backoff
        # state and the log all describe the payload that is actually sent
        new_min_soc = max(SOLAX_MIN_RESERVE_PERCENT, min(100, new_min_soc))

        # Only hash what is actually sent for this mode.  The freeze modes hold the battery with min_soc
        # and send no SOC target, so tracking new_target_soc there would rewrite the inverter every time
        # the battery SOC moved by 1%
        if new_mode in ("eco", "freeze_charge", "freeze_export"):
            new_mode_hash = hash((new_mode, new_end, new_min_soc))
        else:
            new_mode_hash = hash((new_mode, new_power, new_target_soc, new_end, new_min_soc))
        old_mode_hash = self.current_mode_hash
        old_mode_hash_timestamp = self.current_mode_hash_timestamp
        # Check age of current mode hash
        if old_mode_hash_timestamp:
            age = (now - old_mode_hash_timestamp).total_seconds()
            if age > 15 * 60:
                old_mode_hash = None  # Force update if older than 15 minutes
        if old_mode_hash is not None and new_mode_hash == old_mode_hash:
            self.log(f"SolaX API: No control changes for plant {plant_id}, skipping")
        elif new_mode_hash == self.failed_mode_hash and self.failed_mode_retry_time and now < self.failed_mode_retry_time:
            # This exact mode was rejected by the inverter, back off rather than retrying every cycle.
            # A different mode is always tried immediately as it may well be one the inverter accepts.
            wait = int((self.failed_mode_retry_time - now).total_seconds())
            self.log(f"Warn: SolaX API: Mode {new_mode} failed {self.failed_mode_count} time(s) for plant {plant_id}, waiting {wait} seconds before retrying")
        else:
            success = True
            if new_mode == "eco":
                # Hand control back to the inverter, its own self use logic is what idle means.  The VPP
                # self consume mode is not used as some inverters reject it (device execution failed)
                self.log(f"SolaX API: Plant {plant_id} : {sn_list} Applying self use work mode with min_soc {new_min_soc}")
                success1 = await self.set_default_work_mode(sn_list, mode="selfuse", min_soc=new_min_soc)
                success2 = await self.exit_vpp_mode(sn_list)
                success = success1 and success2
            elif new_mode == "freeze_charge":
                # Freeze charge is self use held at the current SOC, the battery can charge from PV but
                # will not discharge below min_soc
                self.log(f"SolaX API: Plant {plant_id} : {sn_list} Applying self use work mode frozen at min_soc {new_min_soc}")
                success1 = await self.set_default_work_mode(sn_list, mode="selfuse", min_soc=new_min_soc)
                success2 = await self.exit_vpp_mode(sn_list)
                success = success1 and success2
            elif new_mode == "freeze_export":
                success1 = await self.set_default_work_mode(sn_list, mode="feedin", min_soc=new_min_soc)
                success2 = await self.exit_vpp_mode(sn_list)
                success = success1 and success2
            elif new_mode == "charge":
                self.log(f"SolaX API: Plant {plant_id} : {sn_list} Applying SOC target control mode")
                success1 = await self.set_default_work_mode(sn_list, mode="selfuse", min_soc=new_min_soc)
                success2 = await self.soc_target_control_mode(sn_list, new_target_soc, charge_discharge_power=new_power)
                success = success1 and success2
            elif new_mode == "export":
                self.log(f"SolaX API: Plant {plant_id} : {sn_list} Applying SOC target control mode for export")
                success1 = await self.set_default_work_mode(sn_list, mode="feedin", min_soc=new_min_soc)
                success2 = await self.soc_target_control_mode(sn_list, new_target_soc, charge_discharge_power=new_power)
                success = success1 and success2
            else:
                self.log(f"SolaX API: Unknown mode {new_mode} for plant {plant_id}")
                success = False

            if success:
                self.current_mode_hash = new_mode_hash
                self.current_mode_hash_timestamp = now
                self.failed_mode_hash = None
                self.failed_mode_retry_time = None
                self.failed_mode_count = 0
                self.log(f"SolaX API: Applied new mode {new_mode} target_soc {new_target_soc} new_power {new_power} min_soc {new_min_soc} for plant {plant_id}")
            else:
                # Back off exponentially so a mode the inverter always rejects cannot hammer the cloud API
                self.failed_mode_count = self.failed_mode_count + 1 if new_mode_hash == self.failed_mode_hash else 1
                backoff = min(SOLAX_CONTROL_RETRY_BACKOFF * (2 ** (self.failed_mode_count - 1)), SOLAX_CONTROL_RETRY_MAX)
                self.failed_mode_hash = new_mode_hash
                self.failed_mode_retry_time = now + timedelta(seconds=backoff)
                self.log(f"Warn: SolaX API: Failed to apply mode {new_mode} for plant {plant_id}, retry in {backoff} seconds")

        self.log(f"SolaX API: Applied controls for plant {plant_id}")
        return True

    def control_info(self, plant_id, direction, field):
        """
        Get control settings for a specific plant

        Args:
            plant_id: Plant ID
            direction: "charge" or "export" or None
            field: Control field (start_time, end_time, enable, target_soc)
        Returns:
            item_name, ha_name, friendly_name, field_type, default
        """
        field_type = 'select'
        if direction is None:
            item_name = f"solax_{plant_id}_setting_{field}"
            friendly_name = f"SolaX {plant_id} {field.replace('_', ' ').capitalize()}"
        else:
            item_name = f"solax_{plant_id}_battery_schedule_{direction}_{field}"
            friendly_name = f"SolaX {plant_id} {direction.capitalize()} {field.replace('_', ' ').capitalize()}"
        default = None
        field_units = None
        min_value = None
        max_value = None
        if '_time' in field:
            default = "00:00"
            field_type = 'select'
            field_units = "time"
        elif field == "enable":
            default = False
            field_type = 'switch'
        elif field == "target_soc":
            field_type = 'number'
            field_units = "%"
            min_value = SOLAX_MIN_RESERVE_PERCENT
            max_value = 100
            if direction == "charge":
                default = max_value
            else:
                default = min_value
        elif field == "rate":
            # SOC target control takes AC power, so retain the inverter ceiling as well.
            max_value = min(self.get_max_power_inverter(plant_id), self.get_max_power_battery(plant_id))
            min_value = 0
            default = max_value
            field_type = 'number'
            field_units = "W"
        elif field == "reserve":
            min_value = SOLAX_MIN_RESERVE_PERCENT
            max_value = 100
            default = min_value
            field_type = 'number'
            field_units = "%"
        ha_name = field_type + '.' + self.prefix + "_" + item_name
        return item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value

    async def fetch_controls(self, plant_id):
        """
        Fetch control settings using get_state_wrapper
        """
        for direction in ["charge", "export"]:
            for field in ["start_time", "end_time", "enable", "target_soc", "rate"]:
                item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self.control_info(plant_id, direction, field)
                state = self.get_state_wrapper(ha_name, default=default)
                if plant_id not in self.controls:
                    self.controls[plant_id] = {}
                if direction not in self.controls[plant_id]:
                    self.controls[plant_id][direction] = {}
                if field_type == 'number':
                    state = as_int(state, default=default)
                    state = max(min_value, min(max_value, state))
                elif field_type == 'switch':
                    # Normalise to bool: HA entities return "on"/"off" strings
                    if isinstance(state, str):
                        state = state.lower() == "on"
                self.controls[plant_id][direction][field] = state
        for field in ["reserve"]:
            item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self.control_info(plant_id, None, field)
            state = self.get_state_wrapper(ha_name, default=default)
            if field_type == 'number':
                state = as_int(state, default=default)
                state = max(min_value, min(max_value, state))
            if plant_id not in self.controls:
                self.controls[plant_id] = {}
            self.controls[plant_id][field] = state

        return True

    async def publish_controls(self):
        """
        Publish controls to dashboard items
        """

        for plant_id in self.controls:
            for direction in ["charge", "export"]:
                for field in ["start_time", "end_time", "enable", "target_soc", "rate"]:
                    item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self.control_info(plant_id, direction, field)
                    value = self.controls.get(plant_id, {}).get(direction, {}).get(field, default)
                    ha_name = field_type + '.' + self.prefix + "_" + item_name
                    attributes = {
                        "friendly_name": friendly_name
                    }
                    if field_units is not None:
                        attributes["unit_of_measurement"] = field_units
                    if min_value is not None:
                        attributes["min"] = min_value
                    if max_value is not None:
                        attributes["max"] = max_value
                        attributes["step"] = 1
                    if '_time' in field:
                        attributes["options"] = OPTIONS_TIME_FULL
                    # Switch entities must publish "on"/"off" strings so that inverter.py
                    # normalization (which checks for the string "off") works correctly
                    if field_type == 'switch':
                        value = "on" if value else "off"
                    self.dashboard_item(
                        ha_name,
                        state=value,
                        attributes=attributes,
                        app="solax",
                    )
            for field in ["reserve"]:
                item_name, ha_name, friendly_name, field_type, field_units, default, min_value, max_value = self.control_info(plant_id, None, field)
                value = self.controls.get(plant_id, {}).get(field, default)
                ha_name = field_type + '.' + self.prefix + "_" + item_name
                self.dashboard_item(
                    ha_name,
                    state=value,
                    attributes={
                        "friendly_name": friendly_name,
                        "unit_of_measurement": field_units,
                        "min": min_value,
                        "max": max_value,
                        "step": 1,
                    },
                    app="solax",
                )

    def decode_api_code(self, code):
        """
        Decode API response code

        Args:
            code: API response code

        Returns:
            tuple: (is_error, description)
        """
        description = SOLAX_API_CODES.get(code, f"Unknown error code: {code}")
        is_error = code != 10000
        return is_error, description

    async def get_access_token(self):
        """
        Obtain access token from SolaX Cloud API

        Returns:
            Token string on success, None on failure
        """
        url = f"{self.base_url}/openapi/auth/get_token"
        payload = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "CICS",  # cspell:disable-line
        }

        try:
            timeout = aiohttp.ClientTimeout(total=SOLAX_TIMEOUT)
            async with self.http_session(timeout=timeout) as session:
                async with session.post(url, json=payload) as response:
                    status = response.status
                    try:
                        data = await response.json()
                    except (aiohttp.ContentTypeError, json.JSONDecodeError) as e:
                        self.log(f"Warn: SolaX API: Failed to decode auth response: {e}")
                        self.error_count += 1
                        return None

                    if status != 200:
                        self.log(f"Warn: SolaX API: Auth request failed with status {status}")
                        self.error_count += 1
                        return None

                    code = data.get("code")
                    if code == 10402:
                        self.log("Warn: SolaX API: Auth failed - Invalid client ID or secret")
                        self.token_expiry = None
                        self.access_token = None
                        # Don't count error here as its counted when the exception is raised caught
                        raise aiohttp.ClientError("Invalid client ID or secret")
                    elif code != 0:
                        error_msg = data.get("message", "Unknown error")
                        self.log(f"Warn: SolaX API: Auth failed with code {data.get('code')}: {error_msg}")
                        self.error_count += 1
                        return None

                    result = data.get("result", {})
                    access_token = result.get("access_token")
                    expires_in = result.get("expires_in", 2591999)  # Default ~30 days

                    if not access_token:
                        self.log("Warn: SolaX API: No access token in response")
                        self.error_count += 1
                        return None

                    self.access_token = access_token
                    self.token_expiry = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
                    self.log(f"SolaX API: Successfully obtained access token, expires at {self.token_expiry.isoformat()}")
                    return access_token

        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            self.log(f"Warn: SolaX API: Exception during authentication: {e}")
            self.error_count += 1
            return None

    async def request_wrapper(self, func):
        """
        Wrapper to retry requests up to SOLAX_RETRIES times

        Args:
            func: Async function to call

        Returns:
            Result from func on success, None on failure
        """
        for retry in range(SOLAX_RETRIES):
            try:
                result = await func()
                return result
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                if retry < SOLAX_RETRIES - 1:
                    self.log(f"Warn: SolaX API: Request failed (attempt {retry + 1}/{SOLAX_RETRIES}): {e}")
                    await asyncio.sleep(retry * 0.5)
                else:
                    self.log(f"Warn: SolaX API: Request failed after {SOLAX_RETRIES} attempts: {e}")
                    # SolaxAuthError already incremented error_count where it was raised (once per
                    # attempt); avoid counting the final attempt a second time here.
                    if not isinstance(e, SolaxAuthError):
                        self.error_count += 1
            except Exception as e:
                self.log(f"Warn: SolaX API: Unexpected exception during request: {e}\n{traceback.format_exc()}")
                self.error_count += 1
                break
        return None

    async def _request_get_impl(self, path, params=None, post=False, json_data=None):
        """
        Internal implementation of GET/POST request

        Args:
            path: API path (e.g., /openapi/v2/plant/page_plant_info)
            params: URL parameters dict
            post: If True, use POST method
            json_data: JSON data for POST requests

        Returns:
            Parsed JSON response or None on failure
        """
        # Check if token needs refresh
        if self.access_token is None or self.token_expiry is None or self.token_expiry < datetime.now(timezone.utc):
            self.log("SolaX API: Token expired or missing, refreshing...")
            token = await self.get_access_token()
            if not token:
                return None

        # Build full URL
        url = f"{self.base_url}{path}"

        # Construct headers
        headers = {
            "Authorization": f"bearer {self.access_token}",
            "Content-Type": "application/json",
        }

        # Make request
        timeout = aiohttp.ClientTimeout(total=SOLAX_TIMEOUT)
        async with self.http_session(timeout=timeout) as session:
            if post:
                async with session.post(url, headers=headers, json=json_data) as response:
                    status = response.status
                    try:
                        data = await response.json()
                    except (aiohttp.ContentTypeError, json.JSONDecodeError) as e:
                        self.log(f"Warn: SolaX API: Failed to decode response from {path}: {e}")
                        self.error_count += 1
                        return None
            else:
                async with session.get(url, headers=headers, params=params) as response:
                    status = response.status
                    try:
                        data = await response.json()
                    except (aiohttp.ContentTypeError, json.JSONDecodeError) as e:
                        self.log(f"Warn: SolaX API: Failed to decode response from {path}: {e}")
                        self.error_count += 1
                        return None

            if status != 200:
                self.log(f"Warn: SolaX API: Request to {path} failed with status {status}")
                self.error_count += 1
                return None

            # Check for authentication errors in response
            code = data.get("code")
            if code in [10400, 10401, 10402]:  # Auth-related error codes
                error_desc = SOLAX_API_CODES.get(code, f"Unknown error code: {code}")
                self.log(f"Warn: SolaX API: Authentication error {code} ({error_desc}), marking token as expired")
                self.access_token = None
                self.token_expiry = None
                self.error_count += 1
                # Raise (rather than return None) so request_wrapper() retries immediately with a
                # freshly refreshed token instead of leaving this poll cycle's fetch to fail outright.
                raise SolaxAuthError(error_desc)

            return data

    async def request_get(self, path, params=None, post=False, json_data=None):
        """
        Make GET/POST request with retry logic

        Args:
            path: API path
            params: URL parameters
            post: Use POST method
            json_data: JSON payload for POST

        Returns:
            Parsed JSON response or None
        """
        self.log("Solax: Request get path {} params {} json {}".format(path, params, json_data))
        result = await self.request_wrapper(lambda: self._request_get_impl(path, params, post, json_data))
        return result

    async def fetch_paginated_data(self, path, base_params, page_size=100):
        """
        Fetch paginated data from SolaX API

        Args:
            path: API endpoint path
            base_params: Base parameters dict (businessType, plantId, etc.)
            page_size: Records per page (default: 100)

        Returns:
            List of all records across pages, or None on failure
        """
        all_records = []
        page = 1

        while True:
            # Build request parameters with pagination
            params = base_params.copy()
            params["size"] = page_size
            params["pageNo"] = page

            # Make request
            response = await self.request_get(path, params=params)

            if response is None:
                self.log(f"Warn: SolaX API: Failed to fetch {path} page {page}")
                return None

            # Check response code
            code = response.get("code")
            is_error, code_desc = self.decode_api_code(code)
            if is_error:
                error_msg = response.get("message", "")
                self.log(f"Warn: SolaX API: Request to {path} failed with code {code}: {code_desc}")
                if error_msg:
                    self.log(f"  Details: {error_msg}")
                self.error_count += 1
                return None

            # Extract result
            result = response.get("result", {})
            records = result.get("records", [])
            pages = result.get("pages", 1)
            current = result.get("current", 1)
            total = result.get("total", 0)

            # Add records to list
            all_records.extend(records)

            self.log(f"SolaX API: Fetched {path} page {current}/{pages} ({len(records)} records, {total} total)")

            # Check if we have more pages
            if page >= pages:
                break

            page += 1

        return all_records

    async def fetch_single_result(self, path, params=None, post=False, json_data=None):
        """
        Fetch single (non-paginated) result from SolaX API

        Args:
            path: API endpoint path
            params: Request parameters dict (for GET)
            post: If True, use POST method
            json_data: JSON payload for POST requests

        Returns:
            Result dictionary or None on failure
        """
        # Make request
        if post:
            response = await self.request_get(path, post=True, json_data=json_data)
        else:
            response = await self.request_get(path, params=params)

        if response is None:
            self.log(f"Warn: SolaX API: Failed to fetch {path}")
            return None, None

        # Check response code
        code = response.get("code")
        is_error, code_desc = self.decode_api_code(code)
        if is_error:
            error_msg = response.get("message", "")
            self.log(f"Warn: SolaX API: Request to {path} failed with code {code}: {code_desc}")
            if error_msg:
                self.log(f"  Details: {error_msg}")
            self.error_count += 1
            return None, None

        # Extract and return result
        result = response.get("result", {})
        requestId = response.get("requestId", "")
        self.log(f"SolaX API: Fetched {path} successfully")
        return result, requestId

    async def query_plant_info(self):
        """
        Query plant information with pagination support

        Returns:
            List of plant records or None on failure
        """
        # Build base parameters
        params = {
            "businessType": BUSINESS_TYPE_RESIDENTIAL,
        }

        # Add plant ID filter if configured
        if self.plant_id:
            params["plantId"] = self.plant_id

        # Fetch paginated data
        result = await self.fetch_paginated_data("/openapi/v2/plant/page_plant_info", params)
        if result is not None:
            self.plant_info = result
        return result

    def data_is_due(self, updated, attempted, max_age_minutes):
        """
        Work out whether data needs re-reading based on how old it is

        Args:
            updated: When the data was last read successfully, or None if it never has been
            attempted: When the data was last attempted, or None if it never has been
            max_age_minutes: How old the data may be before it is re-read

        Returns:
            True if the data should be read now
        """
        now = datetime.now(timezone.utc)
        if updated is not None and (now - updated).total_seconds() < max_age_minutes * 60:
            return False
        # Run is called every few seconds, so a read that keeps failing must not be retried every cycle
        if attempted is not None and (now - attempted).total_seconds() < SOLAX_INFO_RETRY_MINUTES * 60:
            return False
        return True

    async def load_cached_info(self, name, max_age_minutes):
        """
        Load one static info cache entry if it is still within its maximum age

        Args:
            name: Cache entry name
            max_age_minutes: How old the cached data may be before it is treated as missing

        Returns:
            tuple: (data, updated) where data is None when there is nothing usable to restore
        """
        if not self.storage:
            return None, None

        cached = await self.storage.load("solax", name)
        if not isinstance(cached, dict) or not cached:
            self.log(f"SolaX API: No {name} in the storage cache, will poll")
            return None, None

        age = await self.storage.age("solax", name)
        if age is None or age >= max_age_minutes:
            self.log("SolaX API: Cached {} is stale (age {}), will poll".format(name, "{:.1f} minutes".format(age) if age is not None else "unknown"))
            return None, None

        self.log(f"SolaX API: Restored {name} from the storage cache (age {age:.1f} minutes)")
        return cached, datetime.now(timezone.utc) - timedelta(minutes=age)

    async def load_static_info(self):
        """
        Restore the plant and device info from the storage cache

        Plant and device info describe the hardware and barely change, so a restart can reuse whatever is
        still within its maximum age rather than re-reading it all from the cloud.  The recorded read time
        comes from the cache age, so data that is already close to expiry is re-polled promptly.
        """
        plant_cached, plant_updated = await self.load_cached_info("plant_info", SOLAX_PLANT_INFO_MAX_AGE)
        if plant_cached and plant_cached.get("plant_info"):
            self.plant_info = plant_cached["plant_info"]
            self.plant_info_updated = plant_updated

        device_cached, device_updated = await self.load_cached_info("device_info", SOLAX_DEVICE_INFO_MAX_AGE)
        if device_cached and device_cached.get("device_info"):
            self.device_info = device_cached["device_info"]
            self.plant_inverters = device_cached.get("plant_inverters", {})
            self.plant_batteries = device_cached.get("plant_batteries", {})
            self.device_info_updated = device_updated

    async def save_plant_info(self):
        """
        Save the plant info to the storage cache

        Returns:
            True on success, False if there is no storage or the save failed
        """
        if not self.storage:
            return False
        expiry = datetime.now(timezone.utc) + timedelta(hours=SOLAX_CACHE_EXPIRY_HOURS)
        return await self.storage.save("solax", "plant_info", {"plant_info": self.plant_info}, format="json", expiry=expiry)

    async def save_device_info(self):
        """
        Save the device info and its plant mappings to the storage cache

        Returns:
            True on success, False if there is no storage or the save failed
        """
        if not self.storage:
            return False
        return await self.storage.save(
            "solax",
            "device_info",
            {
                "device_info": self.device_info,
                "plant_inverters": self.plant_inverters,
                "plant_batteries": self.plant_batteries,
            },
            format="json",
            expiry=datetime.now(timezone.utc) + timedelta(hours=SOLAX_CACHE_EXPIRY_HOURS),
        )

    async def query_device_info(self, plant_id, device_type, device_sn=None, business_type=None):
        """
        Query device information with pagination support

        Args:
            plant_id: Optional plant ID to filter devices
            device_type: Optional device type (1=Inverter, 2=Battery, 3=Meter, 4=EV Charger)
            device_sn: Optional device serial number to filter
            business_type: Business type (1=Residential, 4=Commercial), defaults to initialised value

        Returns:
            List of device records or None on failure

        Example:

        INVERTER:
        {
            'deviceModel': 14,
            'armVersion': '1.51',
            'dspVersion': '1.55',
            'ratedPower': 10.0,
            'registerNo': 'SY1231321312',
            'deviceSn': 'H1231231932123',
            'plantId': '1618699116555534337',
            'onlineStatus': 1,
            'flag': 0
        }

        BATTERY:
        {
            'deviceModel': 1,
            'hardwareVersion': None,
            'registerNo': 'SY1231321312',
            'deviceSn': 'TP123456123123',
            'plantId': '1618699116555534337',
            'softwareVersion': '3.16',
            'ratedCapacity': 0.0,
            'onlineStatus': 1
        }

        """
        # Build base parameters
        params = {
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        # Add optional filters
        params["plantId"] = plant_id
        params["deviceType"] = device_type
        if device_sn:
            params["deviceSn"] = device_sn

        # Fetch paginated data
        result = await self.fetch_paginated_data("/openapi/v2/device/page_device_info", params)
        if result is not None:
            for device in result:
                deviceSn = device.get("deviceSn")
                if deviceSn:
                    device['deviceType'] = device_type
                    device['businessType'] = params["businessType"]
                    self.device_info[deviceSn] = device
                    # Store inverter SNs by plant
                    if plant_id not in self.plant_inverters:
                        self.plant_inverters[plant_id] = []
                    if plant_id not in self.plant_batteries:
                        self.plant_batteries[plant_id] = []
                    if device_type == 1 and deviceSn not in self.plant_inverters[plant_id]:
                        self.plant_inverters[plant_id].append(deviceSn)
                    elif device_type == 2 and deviceSn not in self.plant_batteries[plant_id]:
                        self.plant_batteries[plant_id].append(deviceSn)
                    self.log(f"Solax: Stored device info for SN: {deviceSn} info {device}")

        # Workaround, if for some reason there is no device info for the battery, but there is a battery capacity then add
        # a battery device with the plant ID and a fake SN so that the battery sensors can still be created and show the battery SOC and other info.
        # This is because some SolaX users have reported that their battery device info is not showing up in the API, but they can see the battery capacity in the plant info.
        if device_type == 2 and not self.plant_batteries.get(plant_id) and self.plant_info:
            for plant in self.plant_info:
                if plant.get("plantId") == plant_id and plant.get("batteryCapacity", 0) > 0:
                    # Find the deviceSN of the inverter instead
                    realSN = None
                    for device in self.device_info.values():
                        if device.get("plantId") == plant_id and device.get("deviceType") == 1:
                            realSN = device.get("deviceSn")
                            break
                    if realSN:
                        self.log("Info: SolaX API: No battery device info found for plant {}, but battery capacity is {} kWh in plant info. Adding fake battery device.".format(plant_id, plant.get("batteryCapacity", 0)))
                        fake_sn = f"{realSN}_battery"
                        self.device_info[fake_sn] = {
                            "deviceModel": 2,
                            "hardwareVersion": None,
                            "registerNo": None,
                            "deviceSn": fake_sn,
                            "plantId": plant_id,
                            "softwareVersion": None,
                            "ratedCapacity": plant.get("batteryCapacity", 0),
                            "onlineStatus": 1,
                            "deviceType": 2,
                        }
                        if plant_id not in self.plant_batteries:
                            self.plant_batteries[plant_id] = []
                        self.plant_batteries[plant_id].append(fake_sn)
                        self.log(f"Solax: Added fake battery device for plant {plant_id} with SN {fake_sn} based on battery capacity in plant info")

        return result

    async def query_plant_realtime_data(self, plant_id, business_type=None):
        """
        Query real-time data from a specific plant

        Args:
            plant_id: Plant ID to query
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            Dictionary with real-time data or None on failure

        Example:
            {
                'plantLocalTime': '2025-12-28 18:38:24',
                'plantId': '1618699116555534337',
                'dailyYield': 0.0,
                'totalYield': 31927.82,
                'dailyCharged': 0.0,
                'totalCharged': 7498.5,
                'dailyDischarged': 0.0,
                'totalDischarged': 6504.7,
                'dailyImported': 0.0,
                'totalImported': 17567.67,
                'dailyExported': 0.0,
                'totalExported': 15014.4,
                'dailyEarnings': 0.0,
                'totalEarnings': 2797.23
            }
        """
        # Build request parameters
        params = {
            "plantId": plant_id,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        # Fetch single result
        result, requestId = await self.fetch_single_result("/openapi/v2/plant/realtime_data", params)
        if result is not None:
            self.log(f"SolaX API: Retrieved real-time data for plant ID {plant_id} {result}")
            self.realtime_data[plant_id] = result
        return result

    async def query_device_realtime_data_all(self, plant_id, business_type=None):
        results = []
        for device_sn in self.device_info:
            device_type = self.device_info[device_sn].get("deviceType")
            real_sn = device_sn
            if device_sn.endswith("_battery"):
                real_sn = device_sn.replace("_battery", "")
            result = await self.query_device_realtime_data(device_sn, device_type, business_type, real_sn=real_sn)
            if result is not None:
                results.extend(result)
        return results

    async def query_plant_statistics_daily(self, plant_id, business_type=None):

        """
        Query daily statistical data for a specific plant for the current month

        Args:
            plant_id: Plant ID to query
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential
        Returns:
            Dictionary with daily statistical data or None on failure
        """
        # Get current year and month
        now = datetime.now(timezone.utc)
        year_month = now.strftime("%Y-%m")

        # Call the general statistics query for monthly data
        result = await self.query_plant_statistics(
            plant_id=plant_id,
            date_type="2",  # Monthly data
            date=year_month,
            business_type=business_type
        )
        if result:
            self.log(f"SolaX API: Retrieved daily statistics for plant ID {plant_id} for {year_month}")
        return result

    async def query_plant_statistics(self, plant_id, date_type, date, business_type=None):
        """
        Query statistical data for a specific plant

        Args:
            plant_id: Plant ID to query
            date_type: Statistical dimension ("1"=Annual, "2"=Monthly)
            date: Statistical query date
                  - When date_type="1", format is year (e.g., "2025")
                  - When date_type="2", format is year-month (e.g., "2025-09")
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            Dictionary with statistical data or None on failure

        Example response:
            {
                'plantId': '339663******618',
                'date': '2025',
                'currencyCode': 'SEK',
                'plantEnergyStatDataList': [
                    {
                        'date': '2025-05',
                        'pvGeneration': 190.60,
                        'inverterACOutputEnergy': 1183.10,
                        'exportEnergy': 9.80,
                        'importEnergy': 22.09,
                        'loadConsumption': 16861.63,
                        'batteryCharged': -58.40,
                        'batteryDischarged': 9.90,
                        'earnings': 11.11
                    },
                    ...
                ]
            }

        Notes:
            - Annual data (date_type="1"): Returns statistics for each month of the year
            - Monthly data (date_type="2"): Returns statistics for each day of that month
            - All energy values are in kWh
            - Date format in results:
              - Annual: "2025-09" (year-month)
              - Monthly: "2025-09-03" (year-month-day)
        """
        # Build POST body
        payload = {
            "plantId": plant_id,
            "dateType": date_type,
            "date": date,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        # Fetch single result
        result, requestId = await self.fetch_single_result(
            "/openapi/v2/plant/energy/get_stat_data",
            post=True,
            json_data=payload
        )

        if result is not None:
            self.log(f"SolaX API: Retrieved statistics for plant ID {plant_id}, date {date}, type {date_type}")

        return result

    async def query_device_realtime_data(self, sn, device_type, business_type=None, real_sn=None):
        # cSpell:disable
        """
        Query real-time data for specific devices

        Args:
            sn: Device serial number
            device_type: Device type (1=Inverter, 2=Battery, 3=Meter, 4=EV Charger)
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential
            real_sn: Optional real device SN to use for battery queries when device info is missing (workaround for some SolaX users with missing battery device info)

        Returns:
            List of device realtime data dictionaries or None on failure

        Example Inverter response:
        [
            {
                'deviceStatus': 130,
                'gridPower': -4254.0,
                'todayImportEnergy': 16.8,
                'totalImportEnergy': 17679.3,
                'todayExportEnergy': 2.6,
                'totalExportEnergy': 15098.6,
                'gridPowerM2': 0.0,
                'todayImportEnergyM2': 0.0,
                'totalImportEnergyM2': 0.0,
                'todayExportEnergyM2': 0.0,
                'totalExportEnergyM2': 0.0,
                'dataTime': '2025-12-28T18:45:54.000+00:00',
                'plantLocalTime': '2025-12-28 19:45:54',
                'deviceSn': 'H1231231932123',
                'registerNo': 'SY1231321312',
                'acCurrent1': 1.0,
                'acVoltage1': 231.4,
                'acCurrent2': 1.1,
                'acCurrent3': 0.9,
                'acVoltage2': 229.8,
                'acVoltage3': 224.8,
                'acPower1': 15,
                'acPower2': 18,
                'acPower3': 9,
                'gridFrequency': None,
                'totalPowerFactor': 1.0,
                'inverterTemperature': 45.0,
                'dailyACOutput': 12.2,
                'totalACOutput': 32080.9,
                'dailyYield': 13.6,
                'totalYield': 33025.8,
                'mpptMap': {
                    'MPPT2Voltage': 0.0,
                    'MPPT1Current': 0.0,
                    'MPPT2Current': 0.0,
                    'MPPT1Voltage': 0.0,
                    'MPPT1Power': 0.0,
                    'MPPT2Power': 0.0,
                },
                'pvMap': {},
                'EPSL1Voltage': 0.0,
                'EPSL1Current': 0.0,
                'EPSL1ActivePower': 0,
                'EPSL2Voltage': 0.0,
                'EPSL2Current': 0.0,
                'EPSL2ActivePower': 0,
                'EPSL3Voltage': 0.0,
                'EPSL3Current': 0.0,
                'EPSL3ActivePower': 0,
                'EPSL1ApparentPower': 0,
                'EPSL2ApparentPower': 0,
                'EPSL3ApparentPower': 0,
                'l2l3Voltage': None,
                'l1l2Voltage': None,
                'l1l3Voltage': None,
                'totalReactivePower': 0,
                'totalActivePower': 0,
                'MPPTTotalInputPower': None
            }
        ]

        Example Battery response:
        [
            {
                'dataTime':
                '2025-12-28T18:45:54.000+00:00',
                'plantLocalTime': '2025-12-28 19:45:54',
                'deviceSn': 'TP123456123123',
                'registerNo': 'SY1231321312',
                'deviceStatus': 1,
                'batterySOC': 99,
                'batterySOH': 0,
                'chargeDischargePower': 0,
                'batteryVoltage': 426.9,
                'batteryCurrent': 0.0,
                'batteryTemperature': 22.0,
                'batteryCycleTimes': 652,
                'totalDeviceDischarge': 6537.8,
                'totalDeviceCharge': 7534.0,
                'batteryRemainings': 12.2
            }
        ]
        """
        if not real_sn:
            real_sn = sn
        # cSpell:enable
        # Build POST body
        params = {
            "snList": [real_sn],
            "deviceType": device_type,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        # Force fetch of all batteries under device
        if real_sn != sn:
            params["requestSnType"] = 1  # 1=Device SN, 2=Register No

        # Fetch single result (returns array in this case)
        result, requestId = await self.fetch_single_result("/openapi/v2/device/realtime_data", params=params)
        if result is not None and len(result) > 0:
            # One result per device SN
            self.realtime_device_data[sn] = result[0]
            self.realtime_device_failed.discard(sn)
            self.log(f"SolaX API: Retrieved real-time data for device SN {sn} {result[0]}")
            return result
        self.realtime_device_failed.add(sn)
        return None

    def is_a1_hybrid_g2(self, device_sn):
        """
        Check if device is A1-HYB-G2 inverter
        as these have different controls
        """
        device = self.device_info.get(device_sn, {})
        device_type = device.get("deviceType")
        device_model_code = device.get("deviceModel", 0)
        if device_type == 1:  # Inverter
            return device_model_code == 19  # A1-HYB-G2
        return False

    async def query_request_result(self, request_id):
        """
        Query the execution result of a control instruction

        Args:
            request_id: The requestId returned by a control instruction

        Returns:
            List of result dictionaries with 'sn' and 'status' fields, or None on failure

        Example response:
            [
                {'sn': 'X3******01', 'status': 'Command execution succeeded'},
                {'sn': 'X3******02', 'status': 'Device offline'}
            ]
        """
        # Build POST body
        payload = {
            "requestId": request_id,
        }

        # Make POST request
        response = await self.request_get("/openapi/apiRequestLog/listByCondition", post=True, json_data=payload)

        if response is None:
            self.log(f"Warn: SolaX API: Failed to query request result for requestId {request_id}")
            return None
        self.log("Solax: query_request_result response {}".format(response))

        code = response.get("code")
        error, error_description = self.decode_api_code(code)
        if error:
            error_msg = response.get("message", "")
            self.log(f"Warn: SolaX API: Request result query failed with code {code}: {error_msg}")
            self.error_count += 1
            return None

        # Extract and return result array
        result = response.get("result", [])
        self.log(f"SolaX API: Retrieved request result for requestId {request_id}: {len(result)} device(s)")
        status = SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS
        for device_result in result:
            sn = device_result.get("sn")
            this_status = device_result.get("status")
            if this_status != status:
                self.log(f"  {sn}: {this_status} : {SOLAX_COMMAND_STATUS.get(this_status, 'Unknown status')}")
                status = this_status
                break

        return status

    @writes
    async def send_command_and_wait(self, endpoint, payload, command_name, sn_list):
        """
        Send a control command and wait for execution result

        Args:
            endpoint: API endpoint path
            payload: Request payload dict
            command_name: Command name for logging (e.g., "selfuse", "backup")
            sn_list: List of device serial numbers for logging

        Returns:
            True if command executed successfully, False otherwise
        """
        # Fetch single result
        result, request_id = await self.fetch_single_result(
            endpoint,
            post=True,
            json_data=payload
        )
        self.log("Solax: send_command_and_wait result {}, request_id {}".format(result, request_id))

        if result is None:
            return False

        # Log results for each device
        status = SOLAX_COMMAND_STATUS_ISSUE_SUCCESS
        for sn in sn_list:
            this_status = result.get(sn, {}).get("status", SOLAX_COMMAND_STATUS_OFFLINE)
            if this_status != status:
                status = this_status
                break
        status_desc = SOLAX_COMMAND_STATUS.get(status, f"Unknown status {status}")
        self.log(f"SolaX API: Set {command_name} mode for {sn_list}: {status_desc} (requestId: {request_id})")

        # If command was issued successfully, wait for execution result
        if request_id and status == SOLAX_COMMAND_STATUS_ISSUE_SUCCESS:
            self.log(f"SolaX API: Waiting for execution result (requestId: {request_id})...")

            # Retry logic to wait for result
            for attempt in range(SOLAX_COMMAND_MAX_RETRIES):
                await asyncio.sleep(SOLAX_COMMAND_RETRY_DELAY + attempt)
                status = await self.query_request_result(request_id)

                if status is not None and (status > SOLAX_COMMAND_STATUS_ISSUE_SUCCESS):
                    if status == SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS:
                        self.log(f"SolaX API: Command execution succeeded for requestId {request_id}")
                        return True
                    else:
                        result_desc = SOLAX_COMMAND_STATUS.get(status, f"Unknown status {status}")
                        self.log(f"Warn: SolaX API: Command {command_name} execution failed with status {status} : {result_desc} for requestId {request_id} payload {payload}")
                        return False

                if attempt < SOLAX_COMMAND_MAX_RETRIES - 1:
                    self.log(f"SolaX API: Result not available yet, retrying ({attempt + 1}/{SOLAX_COMMAND_MAX_RETRIES})...")
                else:
                    self.log(f"Warn: SolaX API: Failed to retrieve execution result after {SOLAX_COMMAND_MAX_RETRIES} attempts")
                    return False

        if status == SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS:
            self.log(f"SolaX API: Command execution succeeded for {sn}")
            return True

        # Command issuance failed or device offline
        self.log(f"Warn: SolaX API: Command issuance failed or device offline {sn} status {status} : {status_desc}")
        return False

    @writes
    async def positive_or_negative_mode(self, sn, battery_power, time_of_duration, next_motion=SOLAX_NEXT_MOTION_SELF_CONSUME,
                                        business_type=None):
        """
        Set inverter working mode to Positive or Negative mode
        This mode directly controls the battery charging/discharging power

        AKA: Charge or Export Mode

        Args:
            sn: Device serial number
            battery_power: Battery charge/discharge power target (positive for discharge, negative for charge) in Watts
            time_of_duration: Mode duration time in seconds
            next_motion: Action after execution mode ends (160=Exit Remote Control, 161=Back to Self-Consume Mode)
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            True if command executed successfully, False otherwise

        Notes:
            - Positive battery_power = discharge
            - Negative battery_power = charge
            - PV power is maximized
            - System can feed/take power to/from grid
        """
        # Build POST body
        payload = {
            "snList": [sn],
            "batteryPower": battery_power,
            "timeOfDuration": time_of_duration,
            "nextMotion": next_motion,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        endpoint = "/openapi/v2/device/inverter_vpp_mode/push_power/positive_or_negative_mode"

        # Send command and wait for result
        return await self.send_command_and_wait(endpoint, payload, "positive/negative", sn)

    @writes
    async def self_consume_mode(self, sn_list, time_of_duration, next_motion=SOLAX_NEXT_MOTION_SELF_CONSUME,
                                business_type=None):
        """
        Set inverter working mode to Self-Consume Charge/Discharge Mode
        Default remote control mode with PV-only charging

        AKA: ECO Mode

        Args:
            sn_list: List of device serial numbers
            time_of_duration: Mode duration time in seconds
            next_motion: Action after execution mode ends (160=Exit Remote Control, 161=Back to Self-Consume Mode)
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            True if command executed successfully, False otherwise

        Notes:
            - Battery charged from PV only (no grid charging)
            - Battery discharge depends on load and PV availability
            - If PV cannot cover load, battery discharges
            - If battery full, excess PV feeds to grid
            - Priority: load > battery > grid (like Self-Use mode)
        """
        # Build POST body
        payload = {
            "snList": sn_list,
            "timeOfDuration": time_of_duration,
            "nextMotion": next_motion,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        endpoint = "/openapi/v2/device/inverter_vpp_mode/self_consume/charge_or_discharge_mode"

        # Send command and wait for result
        return await self.send_command_and_wait(endpoint, payload, "self-consume", sn_list)

    @writes
    async def self_consume_charge_only_mode(self, sn_list, time_of_duration, next_motion=SOLAX_NEXT_MOTION_SELF_CONSUME,
                                            business_type=None):
        """
        Set inverter working mode to Self-Consume Charge Only Mode
        Battery charges from PV only, discharge not allowed

        AKA: Freeze Charge

        Args:
            sn_list: List of device serial numbers
            time_of_duration: Mode duration time in seconds
            next_motion: Action after execution mode ends (160=Exit Remote Control, 161=Back to Self-Consume Mode)
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            True if command executed successfully, False otherwise

        Notes:
            - Battery charged from PV only (no grid charging)
            - Battery discharge NOT allowed
            - Import from grid if necessary to cover load
            - Export to grid if battery is full
            - Priority: load > battery > grid
            - Useful for building battery reserve during sunny periods
        """
        # Build POST body
        payload = {
            "snList": sn_list,
            "timeOfDuration": time_of_duration,
            "nextMotion": next_motion,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        endpoint = "/openapi/v2/device/inverter_vpp_mode/self_consume/charge_only_mode"

        # Send command and wait for result
        return await self.send_command_and_wait(endpoint, payload, "self-consume-charge-only", sn_list)

    @writes
    async def exit_vpp_mode(self, sn_list, business_type=None):
        """
        Exit remote control mode

        Batch set inverter to exit remote control (VPP mode).

        Args:
            sn_list: List of device serial numbers (minimum 1, maximum 10 devices)
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            True if command executed successfully, False otherwise

        Notes:
            - Exits remote control mode for all specified inverters
            - Inverters return to their default operation mode
            - Can control 1-10 devices in a single request
        """
        # Build POST body
        payload = {
            "snList": sn_list,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        endpoint = "/openapi/v2/device/inverter_vpp_mode/exit_vpp_mode"

        # Send command and wait for result
        return await self.send_command_and_wait(endpoint, payload, "exit-vpp-mode", sn_list)

    @writes
    async def set_default_work_mode(self, sn_list, business_type=None, mode="selfuse", min_soc=SOLAX_MIN_RESERVE_PERCENT):
        """
        Set the inverter default work mode, the battery holds at min_soc and charges from PV only

        Args:
            sn_list: List of device serial numbers
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential
            mode: Work mode, 'selfuse', 'backup' or 'feedin'
            min_soc: Minimum SOC percentage the battery will discharge to

        Returns:
            True if command executed successfully, False otherwise
        """
        min_soc = max(SOLAX_MIN_RESERVE_PERCENT, min(100, as_int(min_soc, SOLAX_MIN_RESERVE_PERCENT)))
        success = await self.set_work_mode(mode, sn_list, min_soc, 100, 0, "00:00", "00:00", "00:00", "23:59", business_type=business_type)
        if success:
            self.log(f"SolaX API: Set default work mode to {mode} min_soc {min_soc} for device {sn_list}")
        else:
            self.log(f"Warn: SolaX API: Failed to set default work mode to {mode} min_soc {min_soc} for device {sn_list}")
        return success

    @writes
    async def set_work_mode(self, mode, sn_list, min_soc, charge_upper_soc, charge_from_grid_enable,
                            charge_start_time, charge_end_time,
                            discharge_start_time, discharge_end_time,
                            business_type=None):
        """
        Set inverter working mode to Self Use Mode (time period 1 only)

        Args:
            mode: Must be 'selfuse', 'backup' or 'feedin'
            sn: Device serial number
            min_soc: Minimum SOC (0-100)
            charge_upper_soc: Charging limit SOC (0-100)
            charge_from_grid_enable: Whether to allow import from grid (0=Not allowed, 1=Allowed)
            charge_start_time: Start time of charge period 1 (format: "HH:MM")
            charge_end_time: End time of charge period 1 (format: "HH:MM")
            discharge_start_time: Start time of discharge period 1 (format: "HH:MM")
            discharge_end_time: End time of discharge period 1 (format: "HH:MM")
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential
            wait_for_result: If True, wait for execution result (default: False)

        Returns:
            Dictionary with command results and optionally execution results, or None on failure

        Example response (wait_for_result=False):
            {
                'X3******01': {'status': 3},
                'requestId': '66******66'
            }

        Example response (wait_for_result=True):
            {
                'X3******01': {'status': 3},
                'requestId': '66******66',
                'execution_result': [
                    {'sn': 'X3******01', 'status': 'Command execution succeeded'}
                ]
            }

        Status codes (from SOLAX_COMMAND_STATUS):
            1: Device Offline
            2: Command issuance failed
            3: Command issuance succeeded
            4: Device execution succeeded
            5: Device execution failed
            6: Execution timed out
        """

        # Build POST body
        payload = {
            "snList": sn_list,
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
            "minSoc": min_soc,
            "chargeUpperSoc": charge_upper_soc,
            "chargeFromGridEnable": charge_from_grid_enable,
            "chargeStartTimePeriod1": charge_start_time,
            "chargeEndTimePeriod1": charge_end_time,
            "dischargeStartTimePeriod1": discharge_start_time,
            "dischargeEndTimePeriod1": discharge_end_time,
            "enableTimePeriod2": 0,  # Only use time period 1
            "chargeStartTimePeriod2": "00:00",
            "chargeEndTimePeriod2": "00:00",
            "dischargeStartTimePeriod2": "00:00",
            "dischargeEndTimePeriod2": "00:00",
        }
        if mode == "selfuse":
            endpoint = "/openapi/v2/device/inverter_work_mode/batch_set_spontaneity_self_use"
        elif mode == "backup":
            endpoint = "/openapi/v2/device/inverter_work_mode/batch_set_peace_mode"
        elif mode == "feedin":
            endpoint = "/openapi/v2/device/inverter_work_mode/batch_set_on_grid_first"
        else:
            self.log(f"Warn: SolaX API: Unknown mode '{mode}'")
            return False

        # Send command and wait for result
        return await self.send_command_and_wait(endpoint, payload, mode, sn_list)

    @writes
    async def soc_target_control_mode(self, sn_list, target_soc, charge_discharge_power,
                                      business_type=None):
        """
        Set inverter working mode to SOC Target Control Mode
        Controls AC port power with battery SOC as target

        Args:
            sn_list: List of device serial numbers
            target_soc: Target SOC percentage (0-100)
            charge_discharge_power: AC active power target in Watts
                                   (positive for absorbing/charging, negative for outputting/discharging)
            business_type: Business type (1=Residential, 4=Commercial), defaults to residential

        Returns:
            True if command executed successfully, False otherwise

        Notes:
            - PV runs at highest possible power
            - System can feed/take power to/from grid
            - Positive charge_discharge_power = absorbing power (charging)
            - Negative charge_discharge_power = outputting power (discharging)
            - Mode exits automatically if target contradicts current state
              (e.g., current SOC 50%, target 40%, but command requires charging)
        """
        # Build POST body
        payload = {
            "snList": sn_list,
            "targetSoc": target_soc,
            "chargeDischargPower": charge_discharge_power,  # cSpell:disable-line
            "businessType": business_type if business_type is not None else BUSINESS_TYPE_RESIDENTIAL,
        }

        endpoint = "/openapi/v2/device/inverter_vpp_mode/soc_target_control_mode"

        # Send command and wait for result
        return await self.send_command_and_wait(endpoint, payload, "soc-target", sn_list)

    async def publish_device_info(self):
        # Publish per-device sensors
        for device_sn, device in self.device_info.items():
            device_type = device.get("deviceType")
            plant_id = device.get("plantId", "unknown").lower().replace(" ", "_")
            device_model_code = device.get("deviceModel", 0)
            online_status = device.get("onlineStatus", 0)
            ratedPower = device.get("ratedPower", 0)

            if device_type == 1:  # Inverter
                device_model = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(1, {}).get(device_model_code, "Inverter")
            elif device_type == 2:  # Battery
                device_model = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(2, {}).get(device_model_code, "Battery")
            elif device_type == 3:  # Meter
                device_model = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(3, {}).get(device_model_code, "Meter")
            elif device_type == 4:  # EV Charger
                device_model = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(4, {}).get(device_model_code, "EV Charger")
            else:
                device_model = "Unknown Device"

            friendly_name = f"SolaX {device_model} {device_sn}"

            # Online status sensor
            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_online_status",
                state=online_status,
                attributes={
                    "friendly_name": f"{friendly_name} Online Status",
                    "device_class": "connectivity",
                    "plant_id": device.get("plantId"),
                    "device_sn": device_sn,
                    "device_type": device_type,
                    "device_model": device_model,
                    "rated_power": ratedPower * 1000,
                },
                app="solax",
            )

    async def publish_device_realtime_data(self):
        """
        Publish data on INVERTER and BATTERY device extracted with query_device_realtime_data_all()
        """
        # Per-plant accumulators for the load-power calculation (second pass below)
        plant_save = {}  # plant_id -> {"grid": W, "pv": W, "battery": W, "inverter_sn": sn, "friendly_name": name}

        # Publish per-device realtime data, skipping any device that was not read on this cycle so that
        # its sensors keep their previous values rather than being republished from stale data
        for device_sn, realtime in self.realtime_device_data.items():
            if device_sn in self.realtime_device_failed:
                self.log(f"Warn: SolaX API: No realtime data read for device {device_sn}, keeping the previous sensor values")
                continue
            device = self.device_info.get(device_sn, {})
            device_type = device.get("deviceType")
            plant_id = device.get("plantId", "unknown").lower().replace(" ", "_")
            device_model_code = device.get("deviceModel", 0)

            if device_type == 1:  # Inverter
                device_model = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(1, {}).get(device_model_code, "Unknown Inverter")
            elif device_type == 2:  # Battery
                device_model = SOLAX_DEVICE_MODEL_RESIDENTIAL.get(2, {}).get(device_model_code, "Unknown Battery")
            else:
                device_model = "Unknown Device"

            friendly_name = f"SolaX {device_model} {device_sn}"

            if device_type == 1:  # Inverter
                ac_power1 = realtime.get("acPower1", 0)
                ac_power2 = realtime.get("acPower2", 0)
                ac_power3 = realtime.get("acPower3", 0)
                ac_power = (ac_power1 if ac_power1 else 0) + (ac_power2 if ac_power2 else 0) + (ac_power3 if ac_power3 else 0)
                gridPower = realtime.get("gridPower", 0)
                pvMap = realtime.get("pvMap", {})
                mpptMap = realtime.get("mpptMap", {})  # cSpell:disable-line
                totalActivePower = realtime.get("totalActivePower", 0)
                totalReactivePower = realtime.get("totalReactivePower", 0)
                # Held on a dip, this sensor is what the inverter's last known yield is seeded from after a restart
                totalYield = self.hold_counter_dip(f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_total_yield", realtime.get("totalYield", 0))
                deviceStatus = realtime.get("deviceStatus", 0)
                deviceStatusText = SOLAX_INVERTER_STATUS.get(deviceStatus, "Unknown Status")

                # Calculate total PV power from pvMap
                pvPower = 0
                if pvMap:
                    for key in pvMap:
                        if "Power" in key:
                            pvPower += pvMap.get(key, 0)
                elif mpptMap:  # cSpell:disable-line
                    for key in mpptMap:  # cSpell:disable-line
                        if "Power" in key:
                            pvPower += mpptMap.get(key, 0)  # cSpell:disable-line

                # Store per-plant values for load-power calculation (second pass).
                # Aggregate PV and grid across all inverters in the plant.
                # The entity SN is pinned to plant_inverters[plant_id][0] for stability; it is
                # only set once (first inverter processed) so it never gets overwritten.
                if plant_id not in plant_save:
                    stable_sn = self.plant_inverters.get(device.get("plantId"), [device_sn])[0]
                    plant_save[plant_id] = {"grid": 0, "pv": 0, "battery": 0, "inverter_sn": stable_sn, "friendly_name": friendly_name, "total_soh": 0, "count_soh": 0, "raw_plant_id": device.get("plantId")}
                plant_save[plant_id]["pv"] = (plant_save[plant_id]["pv"] or 0) + (pvPower or 0)
                plant_save[plant_id]["grid"] = (plant_save[plant_id]["grid"] or 0) + (gridPower or 0)

                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_device_status",
                    state=deviceStatusText,
                    attributes={
                        "friendly_name": f"{friendly_name} Device Status",
                        "device_class": "status",
                        "state_class": "measurement",
                        "status_value": deviceStatus,
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_ac_power",
                    state=ac_power,
                    attributes={
                        "friendly_name": f"{friendly_name} AC Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_grid_power",
                    state=gridPower,
                    attributes={
                        "friendly_name": f"{friendly_name} Grid Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_pv_power",
                    state=pvPower,
                    attributes={
                        "friendly_name": f"{friendly_name} PV Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                # This is inverter power, positive indicates export to grid, negative indicates import from grid.
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_total_active_power",
                    state=totalActivePower,
                    attributes={
                        "friendly_name": f"{friendly_name} Total Active Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_total_reactive_power",
                    state=totalReactivePower,
                    attributes={
                        "friendly_name": f"{friendly_name} Total Reactive Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_total_yield",
                    state=totalYield,
                    attributes={
                        "friendly_name": f"{friendly_name} Total Yield",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
            elif device_type == 2:  # Battery
                battery_soc = realtime.get("batterySOC", 0)
                battery_soh = realtime.get("batterySOH", 100.0)
                battery_voltage = realtime.get("batteryVoltage", 0)
                charge_discharge_power = realtime.get("chargeDischargePower", 0)
                battery_current = realtime.get("batteryCurrent", 0)
                battery_temperature = realtime.get("batteryTemperature", 0)
                deviceStatus = realtime.get("deviceStatus", 0)
                deviceStatusText = SOLAX_BATTERY_STATUS_RESIDENTIAL.get(deviceStatus, "Unknown Status")

                # Store per-plant battery value for load-power calculation (second pass)
                if plant_id not in plant_save:
                    plant_save[plant_id] = {"grid": 0, "pv": 0, "battery": 0, "inverter_sn": device_sn, "friendly_name": friendly_name, "total_soh": 0, "count_soh": 0, "raw_plant_id": device.get("plantId")}

                plant_save[plant_id]["battery"] += charge_discharge_power if charge_discharge_power is not None else 0

                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_device_status",
                    state=deviceStatusText,
                    attributes={
                        "friendly_name": f"{friendly_name} Device Status",
                        "device_class": "status",
                        "state_class": "measurement",
                        "status_value": deviceStatus,
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_battery_soc",
                    state=battery_soc,
                    attributes={
                        "friendly_name": f"{friendly_name} Battery SOC",
                        "unit_of_measurement": "%",
                        "device_class": "battery",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                # Convert to float range 0-1
                try:
                    battery_soh = float(battery_soh) / 100.0
                except (ValueError, TypeError):
                    battery_soh = 1.0
                if battery_soh == 0:
                    battery_soh = 1.0

                plant_save[plant_id]["total_soh"] += battery_soh
                plant_save[plant_id]["count_soh"] += 1

                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_battery_soh",
                    state=battery_soh,
                    attributes={
                        "friendly_name": f"{friendly_name} Battery State of Health",
                        "unit_of_measurement": "*",
                        "device_class": "battery",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_battery_voltage",
                    state=battery_voltage,
                    attributes={
                        "friendly_name": f"{friendly_name} Battery Voltage",
                        "unit_of_measurement": "V",
                        "device_class": "voltage",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_charge_discharge_power",
                    state=charge_discharge_power,
                    attributes={
                        "friendly_name": f"{friendly_name} Charge/Discharge Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_battery_current",
                    state=battery_current,
                    attributes={
                        "friendly_name": f"{friendly_name} Battery Current",
                        "unit_of_measurement": "A",
                        "device_class": "current",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_battery_temperature",
                    state=battery_temperature,
                    attributes={
                        "friendly_name": f"{friendly_name} Battery Temperature",
                        "unit_of_measurement": "°C",
                        "device_class": "temperature",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

        # Second pass: publish load_power per plant using the accumulated per-plant values.
        # Load = PV - battery_charge_discharge - grid  (grid negative = import, battery positive = charging)
        for plant_id, saved in plant_save.items():
            device_sn = saved.get("inverter_sn")
            if device_sn is None:
                continue
            friendly_name = saved["friendly_name"]
            grid = saved["grid"] if saved["grid"] is not None else 0
            pv = saved["pv"] if saved["pv"] is not None else 0
            battery = saved["battery"] if saved["battery"] is not None else 0
            load_power = pv - battery - grid

            # Plant PV and grid power, held when an inverter that should be answering was not read on this
            # cycle as a sum with it missing would under-read. An offline inverter counts as 0W
            if not any((inverter_sn in self.realtime_device_failed or inverter_sn not in self.realtime_device_data) and self.inverter_expected(inverter_sn) for inverter_sn in self.plant_inverters.get(saved.get("raw_plant_id"), [])):
                plant_name = next((plant.get("plantName", plant_id) for plant in self.plant_info if plant.get("plantId", "unknown").lower().replace(" ", "_") == plant_id), plant_id)
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_pv_power",
                    state=pv,
                    attributes={
                        "friendly_name": f"SolaX {plant_name} PV Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_grid_power",
                    state=grid,
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Grid Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_load_power",
                state=load_power,
                attributes={
                    "friendly_name": f"{friendly_name} Load Power",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                    "state_class": "measurement",
                },
                app="solax",
            )
            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_{device_sn}_battery_soh",
                state=plant_save[plant_id]["total_soh"] / plant_save[plant_id]["count_soh"] if plant_save[plant_id]["count_soh"] > 0 else 1.0,
                attributes={
                    "friendly_name": f"{friendly_name} Battery State of Health",
                    "unit_of_measurement": "*",
                    "device_class": "battery",
                    "state_class": "measurement",
                },
                app="solax",
            )


    async def publish_plant_info(self):
        # Publish per-plant sensors
        for plant in self.plant_info:
            plant_id = plant.get("plantId", "unknown").lower().replace(" ", "_")
            plant_name = plant.get("plantName", "Unknown")

            inverter_max_power = self.get_max_power_inverter(plant_id)
            battery_max_power = self.get_max_power_battery(plant_id)
            battery_soc, battery_size_max_approx = self.get_current_soc_battery_kwh(plant_id)
            # The plant capacity is a nominal figure from the portal and can read below the measured energy
            # remaining when the battery is near full, so never publish a capacity below the current SOC
            battery_soc_max = max(self.get_max_soc_battery(plant_id), battery_soc)
            battery_temp = self.get_battery_temperature(plant_id)
            charge_discharge_power = self.get_charge_discharge_power_battery(plant_id)

            # The battery sensors come from the device realtime data, so hold them back when a battery
            # failed its last read rather than republishing stale values
            battery_ok = not any(device_sn in self.realtime_device_failed for device_sn in self.plant_batteries.get(plant_id, []))

            if battery_ok:
                # Battery SOC
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_battery_soc",
                    state=battery_soc,
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Battery SOC",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                        "soc_max": battery_soc_max,
                    },
                    app="solax",
                )
                # Battery Charge/Discharge Power
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_battery_charge_discharge_power",
                    state=charge_discharge_power,
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Battery Charge/Discharge Power",
                        "unit_of_measurement": "W",
                        "device_class": "power",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                # Battery temperature sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_battery_temperature",
                    state=battery_temp,
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Battery Temperature",
                        "unit_of_measurement": "°C",
                        "device_class": "temperature",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
            else:
                self.log(f"Warn: SolaX API: No battery realtime data read for plant {plant_id}, keeping the previous battery sensor values")

            # Battery SOC max sensor
            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_battery_capacity",
                state=battery_soc_max,
                attributes={
                    "friendly_name": f"SolaX {plant_name} Battery Capacity",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                    "state_class": "measurement",
                },
                app="solax",
            )

            # Battery max power sensor
            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_battery_max_power",
                state=battery_max_power,
                attributes={
                    "friendly_name": f"SolaX {plant_name} Battery Max Power",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                    "state_class": "measurement",
                },
                app="solax",
            )
            # Inverter max power sensor
            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_inverter_max_power",
                state=inverter_max_power,
                attributes={
                    "friendly_name": f"SolaX {plant_name} Inverter Max Power",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                    "state_class": "measurement",
                },
                app="solax",
            )

            # PV capacity sensor
            pv_capacity = plant.get("pvCapacity", 0.0)
            self.dashboard_item(
                f"sensor.{self.prefix}_solax_{plant_id}_pv_capacity",
                state=pv_capacity,
                attributes={
                    "friendly_name": f"SolaX {plant_name} PV Capacity",
                    "unit_of_measurement": "kWp",
                    "device_class": "power",
                    "state_class": "measurement",
                },
                app="solax",
            )

            # Publish realtime data, but only when this cycle actually read it.  Publishing on a failed
            # read would push stale totals, or zeros before the first successful read
            realtime_plant_id = plant.get("plantId")
            if realtime_plant_id and realtime_plant_id in self.realtime_plant_failed:
                self.log(f"Warn: SolaX API: No realtime data read for plant {realtime_plant_id}, keeping the previous sensor values")
            elif realtime_plant_id and realtime_plant_id in self.realtime_data:
                realtime = self.realtime_data[realtime_plant_id]

                # The lifetime totals are held on a dip, SolaX can return a lower value for a while and the
                # recovery would otherwise be read as energy. The load below is built from the held values
                totals = {}
                for key, name in [("totalYield", "total_yield"), ("totalCharged", "total_charged"), ("totalDischarged", "total_discharged"), ("totalImported", "total_imported"), ("totalExported", "total_exported")]:
                    totals[key] = self.hold_counter_dip(f"sensor.{self.prefix}_solax_{plant_id}_{name}", realtime.get(key, 0.0)) or 0.0

                # Total Yield sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_total_yield",
                    state=totals["totalYield"],
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Total Yield",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                # Total Charged sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_total_charged",
                    state=totals["totalCharged"],
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Total Charged",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                # Total Discharged sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_total_discharged",
                    state=totals["totalDischarged"],
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Total Discharged",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                # Total Imported sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_total_imported",
                    state=totals["totalImported"],
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Total Imported",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

                # Total Exported sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_total_exported",
                    state=totals["totalExported"],
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Total Exported",
                        "unit_of_measurement": "kWh",
                        "device_class": "energy",
                        "state_class": "measurement",
                    },
                    app="solax",
                )
                # PV energy is built from the inverters, as the plant total yield above counts the output of an
                # AC-coupled battery inverter as generation. The load is derived from it so both are held together
                pv_yield = self.get_plant_pv_yield(realtime_plant_id, totals["totalYield"])
                if pv_yield is None:
                    self.log(f"Warn: SolaX API: No inverter yield read for plant {realtime_plant_id}, keeping the previous PV yield and load values")
                else:
                    self.dashboard_item(
                        f"sensor.{self.prefix}_solax_{plant_id}_pv_yield",
                        state=pv_yield,
                        attributes={
                            "friendly_name": f"SolaX {plant_name} PV Yield",
                            "unit_of_measurement": "kWh",
                            "device_class": "energy",
                            "state_class": "measurement",
                        },
                        app="solax",
                    )

                    # Work out total load
                    # This is total imported + total discharged - total exported - total charged + PV yield
                    total_load = totals["totalImported"] + totals["totalDischarged"] - totals["totalExported"] - totals["totalCharged"] + pv_yield
                    self.dashboard_item(
                        f"sensor.{self.prefix}_solax_{plant_id}_total_load",
                        state=total_load,
                        attributes={
                            "friendly_name": f"SolaX {plant_name} Total Load",
                            "unit_of_measurement": "kWh",
                            "device_class": "energy",
                            "state_class": "measurement",
                        },
                        app="solax",
                    )

                # Total Earnings sensor
                self.dashboard_item(
                    f"sensor.{self.prefix}_solax_{plant_id}_total_earnings",
                    state=realtime.get("totalEarnings", 0.0),
                    attributes={
                        "friendly_name": f"SolaX {plant_name} Total Earnings",
                        "unit_of_measurement": "currency",
                        "state_class": "measurement",
                    },
                    app="solax",
                )

    async def run(self, seconds, first):
        """
        Main run loop called every 5 seconds

        Args:
            seconds: Seconds counter
            first: True on first run

        Returns:
            True on success, False on failure
        """
        if first:
            # Reuse whatever hardware information is still current, a restart then avoids re-reading it all
            await self.load_static_info()
            await self.load_counter_state()

        # Plant info is static, it is only re-read once the data itself has aged out
        plant_info_refreshed = False
        if self.data_is_due(self.plant_info_updated, self.plant_info_attempted, SOLAX_PLANT_INFO_MAX_AGE):
            self.log("SolaX API: Fetching plant information...")
            self.plant_info_attempted = datetime.now(timezone.utc)
            result = await self.query_plant_info()
            if result is not None and self.plant_info is not None:
                self.plant_info_updated = datetime.now(timezone.utc)
                plant_info_refreshed = True
                await self.save_plant_info()
            elif self.plant_info is None:
                self.log("Warn: SolaX API: Failed to fetch plant information")
                return False
            else:
                # A refresh that fails keeps whatever was read before rather than dropping the plants
                self.log("Warn: SolaX API: Failed to refresh plant information, keeping the previous data")

        if first or plant_info_refreshed:
            self.plant_list = [plant.get('plantId') for plant in self.plant_info]
            if self.plant_sn_filter:
                self.plant_list = [pid for pid in self.plant_list if pid in self.plant_sn_filter]
            self.log(f"SolaX API: Found {len(self.plant_list)} plants IDs: {self.plant_list}")

        # Check readonly mode
        is_readonly = self.get_state_wrapper(f'switch.{self.prefix}_set_read_only', default='off') == 'on'

        # Device info is re-read once the data has aged out rather than on a fixed cycle since startup
        if self.data_is_due(self.device_info_updated, self.device_info_attempted, SOLAX_DEVICE_INFO_MAX_AGE):
            self.device_info_attempted = datetime.now(timezone.utc)
            # An empty plant list means nothing was read, so it must not count as a successful refresh
            device_info_ok = bool(self.plant_list)
            previous_devices = set(self.device_info.keys())
            for plantID in self.plant_list:
                self.log(f"SolaX API: Fetching device information for plant ID {plantID}...")
                for device_type in (SOLAX_DEVICE_TYPE_INVERTER, SOLAX_DEVICE_TYPE_BATTERY):
                    if await self.query_device_info(plantID, device_type=device_type) is None:
                        device_info_ok = False

                # await self.query_device_info(plantID, device_type=SOLAX_DEVICE_TYPE_METER)  # Meter
                # await self.query_plant_statistics_daily(plantID)

            if device_info_ok:
                self.device_info_updated = datetime.now(timezone.utc)
                # Refresh the cache so that a restart can skip this read
                await self.save_device_info()

                # Hardware changes show up in the plant record too, battery and PV capacity come from
                # there, so a changed device list makes the plant info suspect however recently it was read
                if previous_devices and set(self.device_info.keys()) != previous_devices:
                    self.log("SolaX API: Device list changed, re-reading plant information")
                    self.plant_info_updated = None
                    self.plant_info_attempted = None
            else:
                # Do not mark a partial read as fresh, or cache it over data that was complete
                self.log(f"Warn: SolaX API: Failed to read device information, retrying in {SOLAX_INFO_RETRY_MINUTES} minutes")

        if first or seconds % 60 == 0:
            for plantID in self.plant_list:
                # Note what failed to read, those sensors are not republished from stale data below
                if await self.query_plant_realtime_data(plantID) is None:
                    self.realtime_plant_failed.add(plantID)
                else:
                    self.realtime_plant_failed.discard(plantID)
                await self.query_device_realtime_data_all(plantID)

        # Fetch controls first time only
        if first:
            for plantID in self.plant_list:
                await self.fetch_controls(plant_id=plantID)

        # Publish
        if first or seconds % 60 == 0:
            await self.publish_plant_info()
            await self.publish_device_info()
            await self.publish_device_realtime_data()
            await self.publish_controls()
            await self.save_counter_state()

        # Filed every cycle, after this cycle's publish and before automatic_config(), so a plant Predbat
        # cannot drive is still described. refresh_discovery() owns the compare/retry/guard loop and never raises.
        self.refresh_discovery()

        # Automatic configuration: asked every cycle until this component has opted in to the discovery coordinator.
        # No plant Predbat can drive is an error, as it was when automatic_config() raised: the report is filed, and
        # the controls and the success timestamp are skipped so the component is retried.
        if self.automatic and not self.automatic_config_done:
            self.automatic_config_done = bool(await self.automatic_config())
            if not self.automatic_config_done and not self._discovery_plants():
                return False

        # Apply controls
        if not is_readonly and self.enable_controls:
            # Control
            if first or seconds % 60 == 0:
                for plantID in self.plant_list:
                    await self.apply_controls(plantID)
        else:
            self.log("SolaX API: Read-only mode enabled, skipping control application")

        # Update success timestamp
        self.update_success_timestamp()

        return True


class MockBase(SharedMockBase):  # pragma: no cover
    """Mock base for the Solax command-line harness, which works in UTC rather than local time."""

    def __init__(self):
        """Initialise the shared mock pinned to UTC."""
        super().__init__(local_tz=timezone.utc)


async def run_test_command(solax, plant_id, command, duration, next_motion, target_soc, power):  # pragma: no cover
    """
    Issue a single raw control command against a plant, used to bisect which command an inverter rejects

    Args:
        solax: SolaxAPI instance
        plant_id: Plant to control
        command: Command name from SOLAX_TEST_COMMANDS
        duration: Mode duration in seconds for the modes that take one
        next_motion: Action after the mode ends (160=Exit Remote Control, 161=Back to Self-Consume Mode)
        target_soc: Target SOC for soc_target
        power: Charge/discharge power in Watts for soc_target and positive_negative

    Returns:
        True if the command executed successfully, False otherwise
    """
    sn_list = solax.plant_inverters.get(plant_id, [])
    if not sn_list:
        print(f"✗ No inverters found for plant {plant_id}")
        return False

    if command == "self_consume":
        return await solax.self_consume_mode(sn_list, time_of_duration=duration, next_motion=next_motion)
    elif command == "self_consume_charge_only":
        return await solax.self_consume_charge_only_mode(sn_list, time_of_duration=duration, next_motion=next_motion)
    elif command == "exit_vpp":
        return await solax.exit_vpp_mode(sn_list)
    elif command == "soc_target":
        return await solax.soc_target_control_mode(sn_list, target_soc, charge_discharge_power=power)
    elif command == "positive_negative":
        success = True
        for sn in sn_list:
            success = await solax.positive_or_negative_mode(sn, battery_power=power, time_of_duration=duration, next_motion=next_motion) and success
        return success
    elif command == "work_mode_selfuse":
        return await solax.set_default_work_mode(sn_list, mode="selfuse")
    elif command == "work_mode_feedin":
        return await solax.set_default_work_mode(sn_list, mode="feedin")

    print(f"✗ Unknown test command: {command}")
    return False


async def test_solax_api(client_id, client_secret, region, plant_id, test_mode=None, duration=None, test_commands=None, next_motion=SOLAX_NEXT_MOTION_SELF_CONSUME, target_soc=50, power=0, command_delay=0):  # pragma: no cover
    """
    Test function for standalone execution

    Args:
        client_id: SolaX client ID
        client_secret: SolaX client secret
        region: API region
        plant_id: Optional plant ID filter
        test_mode: Optional control mode to test ('eco', 'charge', 'freeze_charge', 'export', 'freeze_export')
        duration: Optional timeOfDuration in seconds for the raw commands that take one
        test_commands: Optional list of raw commands to issue in order, see SOLAX_TEST_COMMANDS
        next_motion: Action after a VPP mode ends, for the raw commands that take one
        target_soc: Target SOC for the soc_target raw command
        power: Charge/discharge power in Watts for the soc_target and positive_negative raw commands
        command_delay: Seconds to hold between raw commands, use to let a mode take effect before backing out of it
    """
    print(f"\n{'=' * 60}")
    print(f"Testing SolaX API")
    print(f"Region: {region}")
    print(f"Client ID: {client_id[:10]}...")
    if plant_id:
        print(f"Plant ID filter: {plant_id}")
    if test_mode:
        print(f"Test mode: {test_mode}")
    if test_commands:
        print(f"Test commands: {', '.join(test_commands)}")
    if duration:
        print(f"Mode duration: {duration} seconds")
    print(f"{'=' * 60}\n")

    # Create mock base
    mock_base = MockBase()

    # Create SolaX API instance
    enable_controls = test_mode is not None
    solax = SolaxAPI(
        mock_base,
        client_id=client_id,
        client_secret=client_secret,
        region=region,
        plant_id=plant_id,
        automatic=True,
        enable_controls=enable_controls,
    )
    result = await solax.run(first=True, seconds=0)
    if not result:
        print("✗ Initialisation failed")
        return
    else:
        print("✓ Initialisation successful")

    # Show where each plant's PV energy comes from, the plant total against the inverters it is now built from
    for pv_plant_id in solax.plant_list:
        plant_realtime = solax.realtime_data.get(pv_plant_id, {})
        print(f"\nPV yield for plant {pv_plant_id}: plant totalYield {plant_realtime.get('totalYield')} kWh, dailyYield {plant_realtime.get('dailyYield')} kWh")
        for device_sn in solax.plant_inverters.get(pv_plant_id, []):
            device_realtime = solax.realtime_device_data.get(device_sn, {})
            print(f"  Inverter {device_sn}: totalYield {device_realtime.get('totalYield')} dailyYield {device_realtime.get('dailyYield')} totalACOutput {device_realtime.get('totalACOutput')} dailyACOutput {device_realtime.get('dailyACOutput')}")
        print(f"  Published PV yield: {solax.get_plant_pv_yield(pv_plant_id, plant_realtime.get('totalYield', 0.0))} kWh")

    # If raw test commands are specified, issue them in order against the first plant
    if test_commands and solax.plant_list:
        command_plant_id = solax.plant_list[0]
        command_duration = max(SOLAX_MIN_MODE_DURATION, duration) if duration else SOLAX_TEST_MODE_DURATION
        current_soc_kwh, max_soc_kwh = solax.get_current_soc_battery_kwh(command_plant_id)
        current_soc = int((current_soc_kwh / max_soc_kwh) * 100) if max_soc_kwh > 0 else 0
        failed = False
        for index, command in enumerate(test_commands):
            if index and command_delay:
                print(f"\nHolding for {command_delay} seconds before the next command...")
                await asyncio.sleep(command_delay)
            print(f"\n{'=' * 60}")
            print(f"Issuing command: {command}")
            print(f"Plant ID: {command_plant_id}")
            print(f"Battery SOC: {current_soc}% ({current_soc_kwh:.2f} of {max_soc_kwh:.2f} kWh)")
            print(f"{'=' * 60}\n")
            success = await run_test_command(solax, command_plant_id, command, command_duration, next_motion, target_soc, power)
            if success:
                print(f"✓ Command {command} succeeded")
            else:
                print(f"✗ Command {command} failed")
                failed = True
        if failed:
            return 1

    # If test_mode is specified, apply controls
    if test_mode and solax.plant_list:
        test_plant_id = solax.plant_list[0]
        print(f"\n{'=' * 60}")
        print(f"Testing control mode: {test_mode}")
        print(f"Plant ID: {test_plant_id}")
        print(f"{'=' * 60}\n")

        # Mock the controls structure based on the test mode
        now = datetime.now(solax.local_tz)

        if test_mode == "eco":
            # Set up controls with no active windows
            solax.controls[test_plant_id] = {
                "reserve": 10,
                "charge": {"start_time": "23:00:00", "end_time": "23:30:00", "enable": False, "target_soc": 100, "rate": 5000},
                "export": {"start_time": "23:30:00", "end_time": "23:59:00", "enable": False, "target_soc": 10, "rate": 5000},
            }
            print("✓ Configured for ECO mode (no active windows)")

        elif test_mode == "charge":
            # Set up controls with active charge window
            charge_start = now - timedelta(minutes=30)
            charge_end = now + timedelta(hours=2)
            solax.controls[test_plant_id] = {
                "reserve": 10,
                "charge": {
                    "start_time": charge_start.strftime("%H:%M:%S"),
                    "end_time": charge_end.strftime("%H:%M:%S"),
                    "enable": True,
                    "target_soc": 95,
                    "rate": 5000
                },
                "export": {"start_time": "23:30:00", "end_time": "23:59:00", "enable": False, "target_soc": 10, "rate": 5000},
            }
            print(f"✓ Configured for CHARGE mode ({charge_start.strftime('%H:%M')} - {charge_end.strftime('%H:%M')}, target: 95%)")

        elif test_mode == "freeze_charge":
            # Set up controls with charge window but current SOC = target SOC
            charge_start = now - timedelta(minutes=30)
            charge_end = now + timedelta(hours=2)
            current_soc_kwh, max_soc_kwh = solax.get_current_soc_battery_kwh(test_plant_id)
            current_soc = int((current_soc_kwh / max_soc_kwh) * 100) if max_soc_kwh > 0 else 50
            solax.controls[test_plant_id] = {
                "reserve": 10,
                "charge": {
                    "start_time": charge_start.strftime("%H:%M:%S"),
                    "end_time": charge_end.strftime("%H:%M:%S"),
                    "enable": True,
                    "target_soc": current_soc,  # Same as current = freeze
                    "rate": 5000
                },
                "export": {"start_time": "23:30:00", "end_time": "23:59:00", "enable": False, "target_soc": 10, "rate": 5000},
            }
            print(f"✓ Configured for FREEZE CHARGE mode ({charge_start.strftime('%H:%M')} - {charge_end.strftime('%H:%M')}, current SOC: {current_soc}%)")

        elif test_mode == "export":
            # Set up controls with active export window
            export_start = now - timedelta(minutes=30)
            export_end = now + timedelta(hours=2)
            solax.controls[test_plant_id] = {
                "reserve": 10,
                "charge": {"start_time": "23:00:00", "end_time": "23:30:00", "enable": False, "target_soc": 100, "rate": 5000},
                "export": {
                    "start_time": export_start.strftime("%H:%M:%S"),
                    "end_time": export_end.strftime("%H:%M:%S"),
                    "enable": True,
                    "target_soc": 15,
                    "rate": 4500
                },
            }
            print(f"✓ Configured for EXPORT mode ({export_start.strftime('%H:%M')} - {export_end.strftime('%H:%M')}, target: 15%)")

        elif test_mode == "freeze_export":
            # Set up controls with export window but target SOC >= current SOC
            export_start = now - timedelta(minutes=30)
            export_end = now + timedelta(hours=2)
            current_soc_kwh, max_soc_kwh = solax.get_current_soc_battery_kwh(test_plant_id)
            current_soc = int((current_soc_kwh / max_soc_kwh) * 100) if max_soc_kwh > 0 else 50
            target_soc = min(100, current_soc + 10)  # Higher than current = freeze
            solax.controls[test_plant_id] = {
                "reserve": 10,
                "charge": {"start_time": "23:00:00", "end_time": "23:30:00", "enable": False, "target_soc": 100, "rate": 5000},
                "export": {
                    "start_time": export_start.strftime("%H:%M:%S"),
                    "end_time": export_end.strftime("%H:%M:%S"),
                    "enable": True,
                    "target_soc": target_soc,  # Higher than current = freeze
                    "rate": 4500
                },
            }
            print(f"✓ Configured for FREEZE EXPORT mode ({export_start.strftime('%H:%M')} - {export_end.strftime('%H:%M')}, current: {current_soc}%, target: {target_soc}%)")

        else:
            print(f"✗ Unknown test mode: {test_mode}")
            return 1

        # Apply the controls
        print("\nApplying controls...")
        result = await solax.apply_controls(test_plant_id)
        if result:
            print("✓ Controls applied successfully")
        else:
            print("✗ Controls application failed")
            return 1

    return 0


def main():  # pragma: no cover
    """Main entry point for standalone testing"""
    parser = argparse.ArgumentParser(
        description="Test SolaX Cloud API and control modes",
        epilog="Example: python solax.py --client-id YOUR_ID --client-secret YOUR_SECRET --test-mode charge\n"
               "Example: python solax.py --client-id YOUR_ID --client-secret YOUR_SECRET --test-command self_consume --duration 3600",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--client-id", required=True, help="SolaX Cloud client ID")
    parser.add_argument("--client-secret", required=True, help="SolaX Cloud client secret")
    parser.add_argument("--region", default="eu", choices=["eu", "us", "cn"], help="API region (default: eu)")
    parser.add_argument("--plant-id", help="Optional plant ID to filter")
    parser.add_argument("--test-mode", choices=["eco", "charge", "freeze_charge", "export", "freeze_export"],
                        help="Test control mode: eco (self consume, no windows), charge (active charge), freeze_charge (at target), export (active export), freeze_export (at/above target)")
    parser.add_argument("--duration", type=int, default=None,
                        help=f"timeOfDuration in seconds for the --test-command modes that take one (default {SOLAX_TEST_MODE_DURATION}, minimum {SOLAX_MIN_MODE_DURATION})")
    parser.add_argument("--test-command", action="append", choices=SOLAX_TEST_COMMANDS, dest="test_commands",
                        help="Issue a single raw control command, repeat to run several in order (e.g. --test-command exit_vpp --test-command self_consume). Use to find which command an inverter rejects")
    parser.add_argument("--next-motion", type=int, default=SOLAX_NEXT_MOTION_SELF_CONSUME, choices=[SOLAX_NEXT_MOTION_EXIT, SOLAX_NEXT_MOTION_SELF_CONSUME],
                        help=f"Action after a VPP mode ends for --test-command ({SOLAX_NEXT_MOTION_EXIT}=Exit Remote Control, {SOLAX_NEXT_MOTION_SELF_CONSUME}=Back to Self-Consume Mode, default {SOLAX_NEXT_MOTION_SELF_CONSUME})")
    parser.add_argument("--target-soc", type=int, default=50, help="Target SOC for --test-command soc_target (default 50)")
    parser.add_argument("--power", type=int, default=0, help="Charge/discharge power in Watts for --test-command soc_target and positive_negative (default 0)")
    parser.add_argument("--command-delay", type=int, default=0,
                        help="Seconds to hold between chained --test-command commands, e.g. soc_target, wait, exit_vpp (default 0)")

    args = parser.parse_args()

    asyncio.run(test_solax_api(args.client_id, args.client_secret, args.region, args.plant_id, args.test_mode, args.duration,
                               args.test_commands, args.next_motion, args.target_soc, args.power, args.command_delay))


if __name__ == "__main__":  # pragma: no cover
    main()
