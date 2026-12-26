# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Loader and marshalling layer for the C++ prediction kernel.

The kernel (prediction_kernel.cpp) is a fast mirror of the hot loop in
Prediction.run_prediction(). It is loaded as a plain C ABI shared library via
ctypes; if the library is missing, stale or fails to load, everything falls
back to the Python engine transparently.

PARITY RULE: any behavioural change to the hot loop in prediction.py must be
mirrored in prediction_kernel.cpp and KERNEL_PARITY_REVISION below and
PK_PARITY_REVISION in the .cpp must both be bumped so a stale binary is
rejected at load time rather than producing divergent results.
"""

import array
import ctypes
import struct
import os
import platform
import sys
import weakref

from car_cancel import CAR_CANCEL_MAX_SLOTS
from const import PREDICT_STEP, PREDBAT_MAX_CARS, EXPORT_MODE_TARGET, FULL_EXPORT_POWER
from utils import in_car_slot, in_iboost_slot

# Expected ABI/parity revisions of the shared library (see prediction_kernel.cpp)
# ABI 11: scalar results come back already rounded to 4dp. ABI 13 (car cancel branch) adds the car slot cancel table and cancel_floor_kw to
# PkContext; ABI 12 (main) the rate grid curve rows; ABI 14 is both.
# ABI 15: inverter_reserve_full_only_above_80 follows inverter_support_feedin_first in PkContext (#6423).
# ABI 16: site_import_limit follows pv_ac_limit in PkContext (#5490).
# ABI 17: calculate_export_on_pv is removed from PkContext (GH#6841).
# ABI 18: export_charge_slot_minutes follows has_iboost_plan in PkContext (#6553).
KERNEL_ABI_VERSION = 18
# Parity 22 (car cancel branch): an export over a cancellable car slot cancels it - car load off, buy-back penalty, dispatch rate reverted -
# merged with main's parity 20. Parity 23 (main): the battery rate grids. Parity 24: both.
# Parity 25: a Powerwall hold in the 81-96% band charges its grid top-up losses to metric_keep (#6423).
# Parity 26: a battery charge is clamped so the site's grid import stays within site_import_limit (#5490).
# Parity 27: on a hybrid that clamp moves no more PV to the AC side than the inverter passes (#5490).
# Parity 28: the site import limit caps the charge window's charge rate instead of clamping every battery charge (#5490).
# Parity 29: the calculate_export_on_pv penalty on a forced export while PV is generating is removed (GH#6841).
# Parity 30: with export-on-charge off, active exports clip charge windows out to whole plan slots (#6553).
KERNEL_PARITY_REVISION = 30

# A holiday pause of iBoost reaches the kernel through inputs it already has, not a field of its own. The kernel
# uses the gas rate only to decide whether iBoost may run, when the import or export rate is not above it, so
# a rate below any tariff stops iBoost at a step and one above any tariff lets it run.
IBOOST_GAS_RATE_BLOCK = -1.0e9
IBOOST_GAS_RATE_ALLOW = 1.0e9

# Maximum number of cars supported by the kernel (PK_MAX_CARS in prediction_kernel.cpp)
KERNEL_MAX_CARS = PREDBAT_MAX_CARS

# Module-level loader state - the library is loaded once per process and shared by every Prediction
KERNEL_LIB = None
KERNEL_LOAD_TRIED = False
KERNEL_STATUS = "not loaded"
# True when the loaded binary exposes pk_run_batch. Probed rather than required so a kernel built
# before the batch entry point existed still runs every scenario through the single-call path.
KERNEL_HAS_BATCH = False


class PkContext(ctypes.Structure):
    """ctypes mirror of the PkContext struct in prediction_kernel.cpp (field order must match exactly)"""

    _fields_ = [
        ("rate_import", ctypes.POINTER(ctypes.c_double)),
        ("rate_export", ctypes.POINTER(ctypes.c_double)),
        ("alert_keep", ctypes.POINTER(ctypes.c_double)),
        ("alert_keep_max", ctypes.POINTER(ctypes.c_double)),
        ("pv", ctypes.POINTER(ctypes.c_double)),
        ("load", ctypes.POINTER(ctypes.c_double)),
        ("pv10", ctypes.POINTER(ctypes.c_double)),
        ("load10", ctypes.POINTER(ctypes.c_double)),
        ("pv90", ctypes.POINTER(ctypes.c_double)),
        ("load90", ctypes.POINTER(ctypes.c_double)),
        ("charge_curve_row", ctypes.POINTER(ctypes.c_int32)),
        ("discharge_curve_row", ctypes.POINTER(ctypes.c_int32)),
        ("io_flag", ctypes.POINTER(ctypes.c_int32)),
        ("io_credit", ctypes.POINTER(ctypes.c_double)),
        ("charge_curves", ctypes.POINTER(ctypes.c_double)),
        ("discharge_curves", ctypes.POINTER(ctypes.c_double)),
        ("carbon", ctypes.POINTER(ctypes.c_double)),
        ("gas_rate", ctypes.POINTER(ctypes.c_double)),
        ("iboost_plan_load", ctypes.POINTER(ctypes.c_double)),
        ("car_load_flat", ctypes.POINTER(ctypes.c_double)),
        ("car_rate_flat", ctypes.POINTER(ctypes.c_double)),
        # The car slot cancel table (car_cancel.CarCancelTable); cancel_count 0 and null pointers without one
        ("cancel_count", ctypes.c_int32),
        ("cancel_start", ctypes.c_int32 * CAR_CANCEL_MAX_SLOTS),
        ("cancel_end", ctypes.c_int32 * CAR_CANCEL_MAX_SLOTS),
        ("cancel_forced_mask", ctypes.c_uint64),
        ("cancel_slot_flat", ctypes.POINTER(ctypes.c_int32)),
        ("cancel_need_mask", ctypes.POINTER(ctypes.c_uint64)),
        ("cancel_trusted", ctypes.POINTER(ctypes.c_int32)),
        ("cancel_revert_rate", ctypes.POINTER(ctypes.c_double)),
        ("cancel_penalty_rate", ctypes.c_double),
        ("cancel_floor_kw", ctypes.c_double * CAR_CANCEL_MAX_SLOTS),
        ("soc_kw", ctypes.c_double),
        ("soc_max", ctypes.c_double),
        ("reserve", ctypes.c_double),
        ("best_soc_min", ctypes.c_double),
        ("best_soc_keep", ctypes.c_double),
        ("best_soc_keep_weight", ctypes.c_double),
        ("battery_loss", ctypes.c_double),
        ("battery_loss_discharge", ctypes.c_double),
        ("inverter_loss", ctypes.c_double),
        ("inverter_freeze_export_discharge_rate", ctypes.c_double),
        ("inverter_limit", ctypes.c_double),
        ("export_limit", ctypes.c_double),
        ("pv_ac_limit", ctypes.c_double),
        ("site_import_limit", ctypes.c_double),
        ("battery_rate_min", ctypes.c_double),
        ("battery_rate_max_charge", ctypes.c_double),
        ("battery_rate_max_charge_dc", ctypes.c_double),
        ("battery_rate_max_discharge", ctypes.c_double),
        ("battery_rate_max_export", ctypes.c_double),
        ("battery_rate_max_scaling", ctypes.c_double),
        ("battery_rate_max_scaling10", ctypes.c_double),
        ("battery_rate_max_scaling_discharge", ctypes.c_double),
        ("charge_rate_now", ctypes.c_double),
        ("discharge_rate_now", ctypes.c_double),
        ("rate_max", ctypes.c_double),
        ("cost_today_sofar", ctypes.c_double),
        ("carbon_today_sofar", ctypes.c_double),
        ("export_today_now", ctypes.c_double),
        ("iboost_today", ctypes.c_double),
        ("car_charging_loss", ctypes.c_double),
        ("car_charging_limit", ctypes.c_double * KERNEL_MAX_CARS),
        ("car_charging_soc", ctypes.c_double * KERNEL_MAX_CARS),
        ("iboost_max_energy", ctypes.c_double),
        ("iboost_max_power", ctypes.c_double),
        ("iboost_min_power", ctypes.c_double),
        ("iboost_min_soc", ctypes.c_double),
        ("iboost_rate_threshold", ctypes.c_double),
        ("iboost_rate_threshold_export", ctypes.c_double),
        ("n_steps", ctypes.c_int32),
        ("minutes_now", ctypes.c_int32),
        ("forecast_minutes", ctypes.c_int32),
        ("inverter_hybrid", ctypes.c_int32),
        ("set_charge_freeze", ctypes.c_int32),
        ("set_reserve_enable", ctypes.c_int32),
        ("set_export_freeze", ctypes.c_int32),
        ("set_export_freeze_only", ctypes.c_int32),
        ("set_charge_window", ctypes.c_int32),
        ("set_export_window", ctypes.c_int32),
        ("set_discharge_during_charge", ctypes.c_int32),
        ("set_export_low_power", ctypes.c_int32),
        ("inverter_can_charge_during_export", ctypes.c_int32),
        ("inverter_support_feedin_first", ctypes.c_int32),
        ("inverter_reserve_full_only_above_80", ctypes.c_int32),
        ("num_cars", ctypes.c_int32),
        ("car_energy_reported_load", ctypes.c_int32),
        ("car_charging_from_battery", ctypes.c_int32),
        ("carbon_enable", ctypes.c_int32),
        ("iboost_enable", ctypes.c_int32),
        ("iboost_solar", ctypes.c_int32),
        ("iboost_solar_excess", ctypes.c_int32),
        ("iboost_gas", ctypes.c_int32),
        ("iboost_gas_export", ctypes.c_int32),
        ("iboost_charging", ctypes.c_int32),
        ("iboost_prevent_discharge", ctypes.c_int32),
        ("iboost_on_export", ctypes.c_int32),
        ("has_rate_gas", ctypes.c_int32),
        ("has_iboost_plan", ctypes.c_int32),
        ("export_charge_slot_minutes", ctypes.c_int32),
    ]


class PkExportLimit(ctypes.Structure):
    """One export instruction - mirrors PkExportLimit in prediction_kernel.cpp.

    Field order and types must match the C struct exactly; ctypes applies the same natural alignment
    the compiler does, so the double lands 8-aligned after the two int32s.
    """

    _fields_ = [
        ("mode", ctypes.c_int32),
        ("target", ctypes.c_int32),
        ("power", ctypes.c_double),
    ]


class PkScenario(ctypes.Structure):
    """ctypes mirror of the PkScenario struct in prediction_kernel.cpp (field order must match exactly)"""

    _fields_ = [
        ("charge_limit", ctypes.POINTER(ctypes.c_double)),
        ("charge_start", ctypes.POINTER(ctypes.c_int32)),
        ("charge_end", ctypes.POINTER(ctypes.c_int32)),
        ("export_limits", ctypes.POINTER(PkExportLimit)),
        ("export_start", ctypes.POINTER(ctypes.c_int32)),
        ("export_end", ctypes.POINTER(ctypes.c_int32)),
        ("soc_out", ctypes.POINTER(ctypes.c_double)),
        ("export_floor_soc", ctypes.POINTER(ctypes.c_double)),
        ("n_charge", ctypes.c_int32),
        ("n_export", ctypes.c_int32),
        ("pv_scenario", ctypes.c_int32),
        ("end_record", ctypes.c_int32),
        ("step", ctypes.c_int32),
    ]


class PkResult(ctypes.Structure):
    """ctypes mirror of the PkResult struct in prediction_kernel.cpp (field order must match exactly)"""

    _fields_ = [
        ("final_metric", ctypes.c_double),
        ("import_kwh_battery", ctypes.c_double),
        ("import_kwh_house", ctypes.c_double),
        ("export_kwh", ctypes.c_double),
        ("soc_min", ctypes.c_double),
        ("final_soc", ctypes.c_double),
        ("battery_cycle", ctypes.c_double),
        ("metric_keep", ctypes.c_double),
        ("final_iboost", ctypes.c_double),
        ("final_carbon_g", ctypes.c_double),
        ("car_soc_next", ctypes.c_double * KERNEL_MAX_CARS),
        ("iboost_next", ctypes.c_double),
        ("soc_min_minute", ctypes.c_int32),
        ("car_soc_next_valid", ctypes.c_int32),
        ("iboost_running", ctypes.c_int32),
        ("iboost_running_solar", ctypes.c_int32),
        ("iboost_running_full", ctypes.c_int32),
    ]


class PkBatchJob(ctypes.Structure):
    """ctypes mirror of the PkBatchJob struct in prediction_kernel.cpp (field order must match exactly)"""

    _fields_ = [
        ("charge_limit", ctypes.POINTER(ctypes.c_double)),
        ("charge_start", ctypes.POINTER(ctypes.c_int32)),
        ("charge_end", ctypes.POINTER(ctypes.c_int32)),
        ("export_limits", ctypes.POINTER(PkExportLimit)),
        ("export_start", ctypes.POINTER(ctypes.c_int32)),
        ("export_end", ctypes.POINTER(ctypes.c_int32)),
        ("soc_out", ctypes.POINTER(ctypes.c_double)),
        ("export_end_soc_out", ctypes.POINTER(ctypes.c_double)),
        ("export_floor_soc", ctypes.POINTER(ctypes.c_double)),
        ("n_charge", ctypes.c_int32),
        ("n_export", ctypes.c_int32),
        ("pv_scenario", ctypes.c_int32),
        ("end_record", ctypes.c_int32),
        ("step", ctypes.c_int32),
        ("soc_range_start_step", ctypes.c_int32),
        ("soc_range_end_step", ctypes.c_int32),
        ("phase", ctypes.c_int32),
    ]


class PkBatchResult(ctypes.Structure):
    """ctypes mirror of the PkBatchResult struct in prediction_kernel.cpp (field order must match exactly)"""

    _fields_ = [
        ("result", PkResult),
        ("soc_range_min", ctypes.c_double),
        ("soc_range_max", ctypes.c_double),
        ("status", ctypes.c_int32),
        ("pad", ctypes.c_int32),
    ]


class BatchJob:
    """One queued prediction: its trial inputs, how the result should be shaped, and the result itself.

    run_prediction_kernel_batch reads only the input fields (charge_limit, charge_window,
    export_window, export_limits, pv_scenario, end_record) and the SoC range steps. step, sim_hash,
    want_range, range_window, want_export_end_soc and result belong to the batch runner in prediction_batch.py, which is
    the only thing that creates these; they live here so the ctypes layer can be tested on its own.
    step is deliberately not one of the kernel's inputs - run_prediction_kernel_batch overrides it
    with PREDICT_STEP, so it is only read when a job falls back to the Python engine.
    """

    __slots__ = (
        "charge_limit",
        "charge_window",
        "export_window",
        "export_limits",
        "pv_scenario",
        "end_record",
        "step",
        "soc_range_start_step",
        "soc_range_end_step",
        "sim_hash",
        "want_range",
        "range_window",
        "want_export_end_soc",
        "need_export_end_soc",
        "export_end_soc",
        "export_end_key",
        "export_floor_soc",
        "floor_twin",
        "base_hash",
        "result",
    )

    def __init__(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step, soc_range_start_step=-1, soc_range_end_step=-1, sim_hash=None, want_range=False, range_window=None, want_export_end_soc=False):
        """Record one job's trial inputs; result stays None until the batch is flushed"""
        self.charge_limit = charge_limit
        self.charge_window = charge_window
        self.export_window = export_window
        self.export_limits = export_limits
        self.pv_scenario = pv_scenario
        self.end_record = end_record
        self.step = step
        self.soc_range_start_step = soc_range_start_step
        self.soc_range_end_step = soc_range_end_step
        self.sim_hash = sim_hash
        self.want_range = want_range
        self.range_window = range_window
        # Also report the SoC at the end of each export window (PkBatchJob.export_end_soc_out), in the
        # result (want_export_end_soc) or only to the batch runner, for a pv10 twin (need_export_end_soc)
        self.want_export_end_soc = want_export_end_soc
        self.need_export_end_soc = False
        self.export_end_soc = None
        self.export_end_key = None
        # The export floor for this job: SoCs per export window (export_floor_soc), or the nominal twin
        # job in the same batch whose window-end SoCs to floor from (floor_twin, run a phase earlier)
        self.export_floor_soc = None
        self.floor_twin = None
        # prediction_cache_base of the inputs, when the batch runner has computed it
        self.base_hash = None
        self.result = None


def kernel_library_candidates():
    """Return the ordered list of shared library paths to try loading.

    Order: PREDBAT_KERNEL_SO override, then a local/Docker native build, then the
    cross-built per-architecture binary named by platform.machine(). Candidates
    that are missing or fail to load are skipped (Python engine fallback).
    """
    candidates = []
    env_path = os.environ.get("PREDBAT_KERNEL_SO")
    if env_path:
        candidates.append(env_path)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    # Local development/Docker build (named _lib so Python's importer never picks it up in place of this module)
    candidates.append(os.path.join(base_dir, "prediction_kernel_lib.so"))
    # Cross-built per-architecture binaries (see build_kernel_cross.sh, delivered by
    # self-update); Linux ones are glibc-based as the app images are Ubuntu
    machine = platform.machine().lower()
    if machine and sys.platform == "linux":
        candidates.append(os.path.join(base_dir, "prediction_kernel_lib_{}.so".format(machine)))
    elif machine and sys.platform == "darwin":
        candidates.append(os.path.join(base_dir, "prediction_kernel_lib_darwin_{}.so".format(machine)))
    return candidates


def kernel_status_summary(pred):
    """Return (message, is_warning) describing whether the kernel is active for this Prediction.

    Intended for a per-plan-cycle status log line, e.g. self.log("Prediction kernel: " + message).
    is_warning is True only for the "enabled but not available" case, which is worth flagging
    since it means every prediction this cycle silently falls back to the slower Python engine.
    """
    if not getattr(pred, "prediction_kernel_enable", False):
        return "disabled", False
    if getattr(pred, "kernel_handle", 0):
        return "enabled and active ({})".format(KERNEL_STATUS), False
    return "enabled but NOT available ({}) - falling back to the Python engine".format(KERNEL_STATUS), True


def load_kernel(log=None):
    """Load and verify the kernel shared library, returns the ctypes library or None.

    The result is cached module-wide, so the library is loaded and verified once
    per process; failures are logged once and result in a permanent fallback to
    the Python engine.
    """
    global KERNEL_LIB, KERNEL_LOAD_TRIED, KERNEL_STATUS, KERNEL_HAS_BATCH

    if KERNEL_LOAD_TRIED:
        return KERNEL_LIB
    KERNEL_LOAD_TRIED = True

    for path in kernel_library_candidates():
        if not os.path.exists(path):
            continue
        try:
            lib = ctypes.CDLL(path)
            lib.pk_abi_version.restype = ctypes.c_int32
            lib.pk_abi_version.argtypes = []
            lib.pk_parity_revision.restype = ctypes.c_int32
            lib.pk_parity_revision.argtypes = []
            abi = lib.pk_abi_version()
            revision = lib.pk_parity_revision()
            if abi != KERNEL_ABI_VERSION or revision != KERNEL_PARITY_REVISION:
                KERNEL_STATUS = "stale binary {} (abi {} revision {}, expected abi {} revision {})".format(path, abi, revision, KERNEL_ABI_VERSION, KERNEL_PARITY_REVISION)
                if log:
                    log("Warn: Prediction kernel {} - using Python engine".format(KERNEL_STATUS))
                continue
            lib.pk_context_create.restype = ctypes.c_int64
            lib.pk_context_create.argtypes = [ctypes.POINTER(PkContext)]
            lib.pk_context_free.restype = None
            lib.pk_context_free.argtypes = [ctypes.c_int64]
            lib.pk_run.restype = ctypes.c_int32
            lib.pk_run.argtypes = [ctypes.c_int64, ctypes.POINTER(PkScenario), ctypes.POINTER(PkResult)]
            try:
                lib.pk_run_batch.restype = ctypes.c_int32
                # The trailing c_int32 is n_threads - pk_run_batch takes five arguments, and ctypes
                # will happily pass a fourth-and-a-bit if the binding says otherwise
                lib.pk_run_batch.argtypes = [ctypes.c_int64, ctypes.POINTER(PkBatchJob), ctypes.c_int32, ctypes.POINTER(PkBatchResult), ctypes.c_int32]
                KERNEL_HAS_BATCH = True
            except AttributeError:
                KERNEL_HAS_BATCH = False
            KERNEL_LIB = lib
            KERNEL_STATUS = "loaded from {}".format(path)
            if log:
                log("Prediction kernel {}".format(KERNEL_STATUS))
            return KERNEL_LIB
        except (OSError, AttributeError) as error:
            KERNEL_STATUS = "failed to load {} ({})".format(path, error)
            if log:
                log("Warn: Prediction kernel {} - using Python engine".format(KERNEL_STATUS))

    return KERNEL_LIB


def select_array_typecode(candidates, ctype):
    """Pick an array.array typecode whose itemsize matches ctype exactly, or None if none does.

    array.array's integer typecodes are C types, so their widths are platform-defined - 'i' is a C
    int, which is 32 bit everywhere predbat runs but is not guaranteed to be. Getting this wrong is
    not a loud failure: from_buffer only checks the buffer is big enough, so a wider backing type is
    accepted and the kernel silently reads interleaved garbage. Matching the size up front, and
    falling back to the slower construction when nothing matches, keeps that impossible.
    """
    size = ctypes.sizeof(ctype)
    for typecode in candidates:
        if array.array(typecode).itemsize == size:
            return typecode
    return None


DOUBLE_TYPECODE = select_array_typecode(("d", "f"), ctypes.c_double)
INT32_TYPECODE = select_array_typecode(("i", "l", "h"), ctypes.c_int32)


def double_array(values):
    """Create a ctypes double array from any iterable of numbers.

    Built via array.array rather than (ctypes.c_double * n)(*values): the latter unpacks the list as
    positional arguments and is several times slower, which matters because these are rebuilt on
    every simulation. from_buffer returns a view over the array.array, and ctypes keeps the backing
    object alive through the view's _objects, so the buffer cannot be collected while the kernel is
    using it. The view is never written to once built: it is filled on the calling thread before
    pk_run/pk_run_batch is entered and the kernel only ever reads it, so even a buffer deliberately
    shared between jobs (the window memo in run_prediction_kernel_batch) is only read concurrently -
    the kernel's worker threads never see a buffer change under them, because the one thread that
    could change it is blocked inside the call.

    An iterable is taken rather than a list so callers can hand over a map/generator and skip
    materialising an intermediate list - array.array consumes it in C and coerces each item to a double
    itself, which is what the caller's float() was doing.
    """
    if DOUBLE_TYPECODE is None:
        values = list(values)
        return (ctypes.c_double * len(values))(*values)
    backing = array.array(DOUBLE_TYPECODE, values)
    return (ctypes.c_double * len(backing)).from_buffer(backing)


# One (mode, target, power) record, matching PkExportLimit in prediction_kernel.cpp: two int32s
# then a double, which the compiler pads to 16 bytes with the double 8-aligned. struct's native
# layout ("@") applies the same padding, so packing with this and casting the bytes to the ctypes
# array is layout-identical to filling the fields one by one - and measured about a third faster,
# because it is one C-level pack per window instead of three Python attribute stores.
_EXPORT_LIMIT_STRUCT = struct.Struct("@iid")

# That reasoning is checked rather than trusted. from_buffer_copy already rejects a total-size
# mismatch, but two layouts of the same size with the double at a different offset would pack wrong
# and run on silently - and the platforms most likely to differ (armv7l, i686) are cross-built, so
# nobody exercises them here. Both the size and the field offsets are compared, the offsets derived
# from the same format string rather than written out, so this cannot drift from the Struct above.
#
# A mismatch disables the fast path instead of raising: the struct packing is an optimisation, and
# the per-field fallback below is correct on any layout. That matches how the rest of this module
# treats a kernel it cannot trust - fall back to something slower that works, rather than take the
# process down.
_EXPORT_LIMIT_STRUCT_USABLE = _EXPORT_LIMIT_STRUCT.size == ctypes.sizeof(PkExportLimit) and tuple(getattr(PkExportLimit, name).offset for name in ("mode", "target", "power")) == (
    0,
    struct.calcsize("@i"),
    struct.calcsize("@ii0d"),
)


# One PkBatchJob, packed the same way: a batch fills tens of thousands of jobs per plan, and setting
# its seventeen fields one at a time through ctypes cost about four times as much as packing the
# record with struct and copying the whole batch into the job array at once. The format is derived
# from PkBatchJob._fields_ rather than written out, so a field added to the struct changes it too -
# and the positional pack in run_prediction_kernel_batch then fails loudly on the argument count
# instead of packing the wrong fields.
#
# A pointer field is packed as the buffer's address (ctypes.addressof, 0 for None), which is exactly
# what assigning the buffer to the field stores. What assigning also does is keep the buffer alive
# through the job array's _objects; a packed job does not, so run_prediction_kernel_batch holds every
# buffer it points at in its own locals until pk_run_batch returns.
#
# The layout is checked rather than trusted, on the same terms as the export limits above: the size
# and every field offset are compared with what struct computes from the same format, and a mismatch
# falls back to filling the fields one by one.
def _batch_job_format_code(ctype):
    """Return the struct format code for one PkBatchJob field type (P for a pointer, i for an int32)"""
    if ctype is ctypes.c_int32:
        return "i"
    if issubclass(ctype, ctypes._Pointer):
        return "P"
    raise TypeError("PkBatchJob field type {} has no struct packing code".format(ctype))


_BATCH_JOB_CODES = [_batch_job_format_code(ctype) for _, ctype in PkBatchJob._fields_]
_BATCH_JOB_STRUCT = struct.Struct("@" + "".join(_BATCH_JOB_CODES))
_BATCH_JOB_STRUCT_USABLE = (
    struct.calcsize("@i") == ctypes.sizeof(ctypes.c_int32)
    and _BATCH_JOB_STRUCT.size == ctypes.sizeof(PkBatchJob)
    and [getattr(PkBatchJob, name).offset for name, _ in PkBatchJob._fields_] == [struct.calcsize("@" + "".join(_BATCH_JOB_CODES[:index]) + "0" + code) for index, code in enumerate(_BATCH_JOB_CODES)]
)

# Contents-keyed cache of marshalled export-limit buffers for the single-run path
# (run_prediction_kernel). The batch path caches by list identity, which never hits here because
# every prediction is handed a fresh list; a search fans out thousands of simulations over the same
# handful of distinct limit configurations, so keying on the tuple contents instead turns almost
# every call after the first into a dict lookup. Bounded so a long-lived process cannot grow it
# without limit - the working set of distinct plans in one fan-out is tens, not thousands.
_EXPORT_LIMIT_BUFFER_CACHE = {}
_EXPORT_LIMIT_BUFFER_CACHE_MAX = 512


def release_export_limit_buffers():
    """Drop the contents-keyed export-limit buffers once the plan search that filled them is over.

    The buffers only save re-marshalling the same few plans during a search; the next search simply builds
    them again, so holding them between cycles costs memory for no gain.
    """
    _EXPORT_LIMIT_BUFFER_CACHE.clear()


def _build_export_limit_array(export_limits):
    """Pack one export-limit list of (mode, target, power) tuples into a PkExportLimit array.

    The entries must already be tuples - see export_limit_array for where stored forms are converted.
    """
    buffer = PkExportLimit * len(export_limits)
    if not _EXPORT_LIMIT_STRUCT_USABLE:
        # Struct packing is not layout-identical to the ctypes struct on this platform, so fill the
        # fields one at a time instead. Slower, and never taken on any platform Predbat ships.
        packed = buffer()
        for index, (mode, target, power) in enumerate(export_limits):
            entry = packed[index]
            entry.mode = mode
            entry.target = target if mode == EXPORT_MODE_TARGET else 0
            entry.power = power if mode == EXPORT_MODE_TARGET else FULL_EXPORT_POWER
        return packed
    pack = _EXPORT_LIMIT_STRUCT.pack
    raw = b"".join(pack(mode, target, power) if mode == EXPORT_MODE_TARGET else pack(mode, 0, FULL_EXPORT_POWER) for mode, target, power in export_limits)
    return buffer.from_buffer_copy(raw)


def export_limit_array(export_limits):
    """Marshal a list of (mode, target, power) tuples into one array of PkExportLimit.

    An array of structs rather than three parallel arrays: the simulation reads all three fields of
    the same window on the same step, so they belong on one cache line, and this is one buffer to
    fill instead of three. The two modes carry neither a target nor a power, so they are written as
    0 and full rate, which the kernel never reads for them.

    The result is cached on the tuple contents: the kernel only ever reads the buffer, and a
    fan-out re-marshals the same few plans thousands of times.

    export_limits must already be (mode, target, power) tuples. Stored and legacy forms (a bare
    packed float, a list from a YAML or JSON round trip, or a mapping) are converted where a plan
    enters Predbat - restoring a saved plan or loading a debug dump (export_limits_from_stored) -
    and the planner only builds tuples (pack_export_limit). Checking every entry again here cost a
    full pass over the plan on every call, thousands of times per optimisation, so it is not
    repeated. Anything else fails loudly rather than being packed wrong: a list or mapping entry
    makes the cache key unhashable, and a bare float cannot be unpacked into three fields.
    """
    key = tuple(export_limits)
    buffer = _EXPORT_LIMIT_BUFFER_CACHE.get(key)
    if buffer is None:
        if len(_EXPORT_LIMIT_BUFFER_CACHE) >= _EXPORT_LIMIT_BUFFER_CACHE_MAX:
            _EXPORT_LIMIT_BUFFER_CACHE.clear()
        buffer = _build_export_limit_array(export_limits)
        _EXPORT_LIMIT_BUFFER_CACHE[key] = buffer
    return buffer


def int32_array(values):
    """Create a ctypes int32 array from any iterable of ints - see double_array for why array.array is used"""
    if INT32_TYPECODE is None:
        values = list(values)
        return (ctypes.c_int32 * len(values))(*values)
    backing = array.array(INT32_TYPECODE, values)
    return (ctypes.c_int32 * len(backing)).from_buffer(backing)


# ---------------------------------------------------------------------------
# Window bounds cache
#
# A search re-runs thousands of simulations over the same charge/export windows, changing only the
# limits. The start/end bounds handed to the kernel are therefore identical call after call, but
# were re-derived from the window dicts every time - measured as the largest single block of Python
# time in a plan. They are cached here, keyed on the identity of the window list.
#
# CORRECTNESS: the cache is only sound while no window's start or end changes underneath it. Every
# such mutation must call invalidate_window_cache() - route them through the set_window_start() and
# set_window_end() helpers below rather than assigning window["start"] or window["end"] directly.
# The prediction path does not need them: _prepare_export applies a trial start copy-on-write, to a
# window dict and list of its own, so nothing the cache has seen is touched. run_window_cache_tests replays a full plan with VALIDATE_WINDOW_CACHE on, which
# re-derives the bounds on every hit and fails on any stale entry, so a missed invalidation is a
# test failure rather than a silently wrong plan.
#
# Entries pin their window list (so a freed list cannot have its id() reused by a later
# allocation, which would alias to the wrong entry) and the cache is bounded, so a caller that
# never repeats a list - a forked pool worker, which unpickles fresh lists every call - thrashes
# harmlessly within the bound instead of growing without limit.
# ---------------------------------------------------------------------------
WINDOW_CACHE_MAX = 16
VALIDATE_WINDOW_CACHE = False
WINDOW_CACHE_ENABLED = True
_WINDOW_BOUNDS_CACHE = {}


def disable_window_cache():
    """Turn the window bounds cache off in this process - used as the pool worker initialiser.

    A worker unpickles fresh window lists on every call, so it can never hit the cache; leaving it
    on there only pays the failed lookup. Measured at ~3% of a pooled plan.
    """
    global WINDOW_CACHE_ENABLED
    WINDOW_CACHE_ENABLED = False
    _WINDOW_BOUNDS_CACHE.clear()


def invalidate_window_cache():
    """Drop all cached window bounds - must be called whenever a window's start or end changes"""
    _WINDOW_BOUNDS_CACHE.clear()


def set_window_start(window, start):
    """Set a window's start time, invalidating any cached bounds derived from it.

    Use this instead of assigning window["start"] directly - see the window bounds cache notes
    above for why a bare assignment is unsafe.
    """
    if window["start"] != start:
        window["start"] = start
        _WINDOW_BOUNDS_CACHE.clear()


def set_window_end(window, end):
    """Set a window's end time, invalidating any cached bounds derived from it - see set_window_start"""
    if window["end"] != end:
        window["end"] = end
        _WINDOW_BOUNDS_CACHE.clear()


def _window_cache_entry(window_list):
    """Return the cache entry [window_list, starts, ends, bounds_tuple] for a window list.

    The derived fields start as None and are filled in on first use, so a caller that only wants
    the hash tuple never pays to build the ctypes arrays, and vice versa.
    """
    key = id(window_list)
    entry = _WINDOW_BOUNDS_CACHE.get(key)
    # The window count is part of the hit condition, not just the identity: a list that grows or
    # shrinks in place keeps its id(), and run_prediction_kernel passes n_charge/n_export from
    # len(window_list) alongside these arrays. A stale shorter array would then be read past its end
    # by the C kernel - a memory-safety failure rather than merely a wrong plan. Bare start/end
    # writes are handled by set_window_start/set_window_end instead; nothing on the planning path
    # resizes a window list today, so this is a guard against the class rather than a live fix.
    if entry is not None and entry[0] is window_list and entry[4] == len(window_list):
        if VALIDATE_WINDOW_CACHE:
            _validate_entry(window_list, entry)
        return entry
    if len(_WINDOW_BOUNDS_CACHE) >= WINDOW_CACHE_MAX:
        _WINDOW_BOUNDS_CACHE.clear()
    entry = [window_list, None, None, None, len(window_list)]
    _WINDOW_BOUNDS_CACHE[key] = entry
    return entry


def window_bound_arrays(window_list):
    """Return (start_array, end_array) as ctypes int32 arrays for a window list, cached by identity.

    The returned arrays are shared with other callers and must not be modified.
    """
    if not WINDOW_CACHE_ENABLED:
        return int32_array([window["start"] for window in window_list]), int32_array([window["end"] for window in window_list])
    entry = _window_cache_entry(window_list)
    if entry[1] is None:
        entry[1] = int32_array([window["start"] for window in window_list])
        entry[2] = int32_array([window["end"] for window in window_list])
    return entry[1], entry[2]


def window_bound_tuple(window_list):
    """Return a tuple of (start, end) pairs for a window list, cached by identity (prediction cache key)"""
    if not WINDOW_CACHE_ENABLED:
        return tuple([(window["start"], window["end"]) for window in window_list])
    entry = _window_cache_entry(window_list)
    if entry[3] is None:
        entry[3] = tuple([(window["start"], window["end"]) for window in window_list])
    return entry[3]


def _validate_entry(window_list, entry):
    """Re-derive the bounds and raise if the cached entry is stale (VALIDATE_WINDOW_CACHE only)"""
    starts = [window["start"] for window in window_list]
    ends = [window["end"] for window in window_list]
    if entry[1] is not None and (starts != list(entry[1]) or ends != list(entry[2])):
        raise AssertionError("Stale window bounds cache (arrays): a window changed without invalidate_window_cache().\n  starts cached {} actual {}\n  ends   cached {} actual {}".format(list(entry[1]), starts, list(entry[2]), ends))
    if entry[3] is not None and tuple(zip(starts, ends)) != entry[3]:
        raise AssertionError("Stale window bounds cache (tuple): a window changed without invalidate_window_cache().\n  cached {}\n  actual {}".format(entry[3], tuple(zip(starts, ends))))


def kernel_context_free(handle):
    """Free a kernel context by handle (used as a weakref finaliser)"""
    if KERNEL_LIB and handle:
        KERNEL_LIB.pk_context_free(handle)


def iboost_pause_sets_gas_rate(pred, minutes_now):
    """Whether a holiday pause of iBoost has to turn the kernel's gas comparison on (see IBOOST_GAS_RATE_BLOCK).

    True while a pause is in force and no gas comparison is configured, so the comparison is there only for
    the pause and every step after it has to pass.
    """
    return pred.iboost_start_minute > minutes_now and not (pred.rate_gas and (pred.iboost_gas or pred.iboost_gas_export))


def build_static_context_arrays(pred, n_steps, minutes_now, num_cars):
    """Build the per-step context arrays that do not depend on the load forecast.

    Split out from create_kernel_context so a caller building several contexts that differ only in
    their load can compute these once - see the static_cache argument there. Everything here reads
    rates, PV, temperature, carbon, gas, iboost and car data.
    """
    rate_import = []
    rate_export = []
    alert_keep = []
    alert_keep_max = []
    io_flag = []
    io_credit = []
    pv = []
    pv10 = []
    pv90 = []
    charge_curve_row = []
    discharge_curve_row = []
    charge_curves = []
    discharge_curves = []
    charge_rows = {}
    discharge_rows = {}
    step_temperature = None
    step_rows = None
    carbon = []
    gas_rate = []
    iboost_plan_load = []
    pause_sets_gas_rate = iboost_pause_sets_gas_rate(pred, minutes_now)
    car_load_flat = [0.0] * (num_cars * n_steps)
    car_rate_flat = [0.0] * (num_cars * n_steps)
    # The battery ceiling curves are a pure function of the temperature at that step (Prediction.rate_curves, memoised
    # there per temperature), and a forecast normally holds one value for hours at a time, so each distinct curve
    # becomes one row of a small table and each step carries its row index.
    for k in range(n_steps):
        minute = k * PREDICT_STEP
        minute_absolute = minute + minutes_now
        rate_import.append(pred.rate_import.get(minute_absolute, 0))
        rate_export.append(pred.rate_export.get(minute_absolute, 0))
        alert_keep.append(pred.all_active_keep.get(minute_absolute, 0))
        # Negative means no ceiling at this step - 0 is a real request to empty the battery
        alert_keep_max.append(pred.all_active_keep_max.get(minute_absolute, -1))
        io_flag.append(1 if pred.io_adjusted.get(minute_absolute, 0) else 0)
        io_credit.append(pred.io_confirmed_credit.get(minute_absolute, 0.0))
        pv.append(pred.pv_forecast_minute_step[minute])
        pv10.append(pred.pv_forecast_minute10_step[minute])
        pv90.append(pred.pv_forecast_minute90_step[minute])
        # The step's battery ceiling curves - mirrors prediction.py run_prediction()'s rate_curves(battery_temperature)
        battery_temperature = pred.battery_temperature_prediction.get(minute, pred.battery_temperature)
        if battery_temperature != step_temperature:
            step_temperature = battery_temperature
            step_rows = []
            for curve, rows, table in zip(pred.rate_curves(battery_temperature), (charge_rows, discharge_rows), (charge_curves, discharge_curves)):
                row = rows.get(curve)
                if row is None:
                    row = len(rows)
                    rows[curve] = row
                    table.extend(curve)
                step_rows.append(row)
        charge_curve_row.append(step_rows[0])
        discharge_curve_row.append(step_rows[1])
        carbon.append(pred.carbon_intensity.get(minute, 0) if pred.carbon_intensity else 0)
        # Holiday pause - mirrors iboost_paused in prediction.py run_prediction(): the gas rate stops the charging
        # and solar modes, and a planned slot has no load
        iboost_paused = minute_absolute < pred.iboost_start_minute
        if iboost_paused:
            gas_rate.append(IBOOST_GAS_RATE_BLOCK)
        elif pause_sets_gas_rate:
            gas_rate.append(IBOOST_GAS_RATE_ALLOW)
        else:
            # Gas rate pre-scaled by iboost_gas_scale - mirrors prediction.py:719/725
            gas_rate.append((pred.rate_gas.get(minute_absolute, 99) * pred.iboost_gas_scale) if pred.rate_gas else 0)
        iboost_plan_load.append(in_iboost_slot(minute_absolute, pred.iboost_plan) if pred.iboost_plan and not iboost_paused else 0)
        if num_cars > 0:
            car_load, car_rate_slot = in_car_slot(minute_absolute, num_cars, pred.car_charging_slots)
            for car_n in range(num_cars):
                car_load_flat[car_n * n_steps + k] = car_load[car_n]
                car_rate_flat[car_n * n_steps + k] = car_rate_slot[car_n]

    return (rate_import, rate_export, alert_keep, alert_keep_max, io_flag, io_credit, pv, pv10, pv90, charge_curve_row, discharge_curve_row, carbon, gas_rate, iboost_plan_load, car_load_flat, car_rate_flat, charge_curves, discharge_curves)


def create_kernel_context(pred, static_cache=None):
    """Build the per-plan static context for a Prediction object and hand it to the kernel.

    Returns the kernel context handle (>0) or 0 when the kernel is unavailable or
    the context could not be built; 0 means the Python engine will be used.

    static_cache is an opt-in dict for a caller building several contexts that differ ONLY in their
    load forecast - calculate_marginal_costs builds one such context per matrix cell (28 by default,
    more with a longer marginal_forecast_hours). Passing the same dict to each build computes the
    load-independent arrays once instead of once per cell, which
    is nearly all of the work here. The contract is the caller's to keep: anything else that differs
    between contexts sharing a cache - rates, PV, temperature, carbon, car slots - would be silently
    taken from the first build. Callers with nothing to share pass nothing and get a full build.
    """
    lib = load_kernel(log=pred.log)
    if not lib:
        return 0

    try:
        forecast_minutes = pred.forecast_minutes
        minutes_now = pred.minutes_now
        num_cars = pred.num_cars
        if forecast_minutes <= 0 or (forecast_minutes % PREDICT_STEP) != 0 or num_cars > KERNEL_MAX_CARS:
            return 0
        n_steps = forecast_minutes // PREDICT_STEP

        # The load arrays are what a static_cache caller varies, so they are always rebuilt here
        load = []
        load10 = []
        load90 = []
        load_step = pred.load_minutes_step
        load10_step = pred.load_minutes_step10
        load90_step = pred.load_minutes_step90
        for k in range(n_steps):
            minute = k * PREDICT_STEP
            load.append(load_step[minute])
            load10.append(load10_step[minute])
            load90.append(load90_step[minute])

        # Keyed on the shape the arrays were built for, so a cache handed to a differently shaped
        # Prediction rebuilds rather than returning arrays of the wrong length
        shape = (n_steps, minutes_now, num_cars)
        static = static_cache.get("arrays") if static_cache is not None else None
        if static is None or static[0] != shape:
            static = (shape, build_static_context_arrays(pred, n_steps, minutes_now, num_cars))
            if static_cache is not None:
                static_cache["arrays"] = static
        rate_import, rate_export, alert_keep, alert_keep_max, io_flag, io_credit, pv, pv10, pv90, charge_curve_row, discharge_curve_row, carbon, gas_rate, iboost_plan_load, car_load_flat, car_rate_flat, charge_curves, discharge_curves = static[1]

        ctx = PkContext()
        ctx.rate_import = double_array(rate_import)
        ctx.rate_export = double_array(rate_export)
        ctx.alert_keep = double_array(alert_keep)
        ctx.alert_keep_max = double_array(alert_keep_max)
        ctx.pv = double_array(pv)
        ctx.load = double_array(load)
        ctx.pv10 = double_array(pv10)
        ctx.load10 = double_array(load10)
        ctx.pv90 = double_array(pv90)
        ctx.load90 = double_array(load90)
        ctx.charge_curve_row = int32_array(charge_curve_row)
        ctx.discharge_curve_row = int32_array(discharge_curve_row)
        ctx.io_flag = int32_array(io_flag)
        ctx.io_credit = double_array(io_credit)
        ctx.charge_curves = double_array(charge_curves)
        ctx.discharge_curves = double_array(discharge_curves)
        ctx.carbon = double_array(carbon)
        ctx.gas_rate = double_array(gas_rate)
        ctx.iboost_plan_load = double_array(iboost_plan_load)
        ctx.car_load_flat = double_array(car_load_flat)
        ctx.car_rate_flat = double_array(car_rate_flat)
        if not set_cancel_context(ctx, getattr(pred, "car_cancel", None), n_steps, num_cars, log=pred.log):
            return 0

        ctx.soc_kw = pred.soc_kw
        ctx.soc_max = pred.soc_max
        ctx.reserve = pred.reserve
        ctx.best_soc_min = pred.best_soc_min
        ctx.best_soc_keep = pred.best_soc_keep
        ctx.best_soc_keep_weight = pred.best_soc_keep_weight
        ctx.battery_loss = pred.battery_loss
        ctx.battery_loss_discharge = pred.battery_loss_discharge
        ctx.inverter_loss = pred.inverter_loss
        ctx.inverter_freeze_export_discharge_rate = pred.inverter_freeze_export_discharge_rate
        ctx.inverter_limit = pred.inverter_limit
        ctx.export_limit = pred.export_limit
        ctx.pv_ac_limit = pred.pv_ac_limit
        ctx.site_import_limit = pred.site_import_limit
        ctx.battery_rate_min = pred.battery_rate_min
        ctx.battery_rate_max_charge = pred.battery_rate_max_charge
        ctx.battery_rate_max_charge_dc = pred.battery_rate_max_charge_dc
        ctx.battery_rate_max_discharge = pred.battery_rate_max_discharge
        ctx.battery_rate_max_export = pred.battery_rate_max_export
        ctx.battery_rate_max_scaling = pred.battery_rate_max_scaling
        ctx.battery_rate_max_scaling10 = pred.battery_rate_max_scaling * pred.charge_scaling10
        ctx.battery_rate_max_scaling_discharge = pred.battery_rate_max_scaling_discharge
        ctx.charge_rate_now = pred.charge_rate_now
        ctx.discharge_rate_now = pred.discharge_rate_now
        ctx.rate_max = pred.rate_max
        ctx.cost_today_sofar = pred.cost_today_sofar
        ctx.carbon_today_sofar = pred.carbon_today_sofar
        ctx.export_today_now = pred.export_today_now
        ctx.iboost_today = pred.iboost_today
        ctx.car_charging_loss = pred.car_charging_loss
        for car_n in range(num_cars):
            ctx.car_charging_limit[car_n] = pred.car_charging_limit[car_n]
            ctx.car_charging_soc[car_n] = pred.car_charging_soc[car_n]
        ctx.iboost_max_energy = pred.iboost_max_energy
        ctx.iboost_max_power = pred.iboost_max_power
        ctx.iboost_min_power = pred.iboost_min_power
        ctx.iboost_min_soc = pred.iboost_min_soc
        ctx.iboost_rate_threshold = pred.iboost_rate_threshold
        ctx.iboost_rate_threshold_export = pred.iboost_rate_threshold_export

        ctx.n_steps = n_steps
        ctx.minutes_now = minutes_now
        ctx.forecast_minutes = forecast_minutes
        ctx.inverter_hybrid = 1 if pred.inverter_hybrid else 0
        ctx.set_charge_freeze = 1 if pred.set_charge_freeze else 0
        ctx.set_reserve_enable = 1 if pred.set_reserve_enable else 0
        ctx.set_export_freeze = 1 if pred.set_export_freeze else 0
        ctx.set_export_freeze_only = 1 if pred.set_export_freeze_only else 0
        ctx.set_charge_window = 1 if pred.set_charge_window else 0
        ctx.set_export_window = 1 if pred.set_export_window else 0
        ctx.set_discharge_during_charge = 1 if pred.set_discharge_during_charge else 0
        ctx.set_export_low_power = 1 if pred.set_export_low_power else 0
        ctx.inverter_can_charge_during_export = 1 if pred.inverter_can_charge_during_export else 0
        ctx.inverter_support_feedin_first = 1 if pred.inverter_support_feedin_first else 0
        ctx.inverter_reserve_full_only_above_80 = 1 if pred.inverter_reserve_full_only_above_80 else 0
        ctx.num_cars = num_cars
        ctx.car_energy_reported_load = 1 if pred.car_energy_reported_load else 0
        ctx.car_charging_from_battery = 1 if pred.car_charging_from_battery else 0
        ctx.carbon_enable = 1 if pred.carbon_enable else 0
        ctx.iboost_enable = 1 if pred.iboost_enable else 0
        ctx.iboost_solar = 1 if pred.iboost_solar else 0
        ctx.iboost_solar_excess = 1 if pred.iboost_solar_excess else 0
        pause_sets_gas_rate = iboost_pause_sets_gas_rate(pred, minutes_now)
        ctx.iboost_gas = 1 if pred.iboost_gas or pause_sets_gas_rate else 0
        ctx.iboost_gas_export = 1 if pred.iboost_gas_export else 0
        ctx.iboost_charging = 1 if pred.iboost_charging else 0
        ctx.iboost_prevent_discharge = 1 if pred.iboost_prevent_discharge else 0
        ctx.iboost_on_export = 1 if pred.iboost_on_export else 0
        ctx.has_rate_gas = 1 if pred.rate_gas or pause_sets_gas_rate else 0
        ctx.has_iboost_plan = 1 if pred.iboost_plan else 0
        ctx.export_charge_slot_minutes = pred.export_charge_slot_minutes

        handle = lib.pk_context_create(ctypes.byref(ctx))
        if handle:
            weakref.finalize(pred, kernel_context_free, handle)
        return handle
    except (KeyError, TypeError, AttributeError) as error:
        if pred.log:
            pred.log("Warn: Prediction kernel context build failed ({}) - using Python engine".format(error))
        return 0


def set_cancel_context(ctx, car_cancel, n_steps, num_cars, log=None):
    """Copy a car_cancel.CarCancelTable into the kernel context, or leave cancel_count 0 and the pointers null without one.

    Returns False for a table built for another horizon or car count, whose arrays the kernel would read past
    their end: the caller then builds no context, so every prediction runs in the Python engine, which applies
    the table, rather than in a kernel handed arrays it cannot index. That is logged as a warning through log,
    as the slowdown would otherwise be silent.
    """
    if car_cancel is None or not car_cancel.slots:
        ctx.cancel_count = 0
        return True
    if car_cancel.n_steps != n_steps or len(car_cancel.slot_flat) != num_cars * n_steps or len(car_cancel.slots) > CAR_CANCEL_MAX_SLOTS:
        if log:
            log(
                "Warn: Prediction kernel: car slot cancel table does not fit ({} steps, {} slot lookups, {} slots for {} steps and {} cars) - using Python engine".format(
                    car_cancel.n_steps, len(car_cancel.slot_flat), len(car_cancel.slots), n_steps, num_cars
                )
            )
        return False
    slots = car_cancel.slots
    ctx.cancel_count = len(slots)
    for j, slot in enumerate(slots):
        ctx.cancel_start[j] = slot.start
        ctx.cancel_end[j] = slot.end
        ctx.cancel_floor_kw[j] = car_cancel.floor_kw[j]
    ctx.cancel_forced_mask = car_cancel.forced_mask
    ctx.cancel_slot_flat = int32_array(car_cancel.slot_flat) if num_cars > 0 else None
    ctx.cancel_need_mask = (ctypes.c_uint64 * n_steps)(*car_cancel.need_mask)
    ctx.cancel_trusted = int32_array(car_cancel.trusted)
    ctx.cancel_revert_rate = double_array(car_cancel.revert_rate)
    ctx.cancel_penalty_rate = car_cancel.penalty_rate
    return True


def kernel_supported(pred, save, step):
    """Check whether the kernel supports this prediction run (unsupported means Python fallback, never approximation)

    Any requested step is supported: the kernel always simulates at PREDICT_STEP (5 minute)
    granularity internally, which is strictly finer than the coarse "fast mode" step (e.g. 30)
    the Python engine falls back to for speed - so kernel runs are both faster and more accurate
    than a coarse-step Python run, never an approximation of what was asked for.
    """
    return not save and not pred.debug_enable and getattr(pred, "kernel_handle", 0) != 0


def kernel_result_tuple(pred, result, predict_soc):
    """Assemble the 17-field Prediction.run_prediction() result tuple from a PkResult.

    Shared by the single-scenario and batch paths - mirrors prediction.py:626-628, 1266-1284.

    The ten scalar fields arrive already rounded to 4dp (the kernel's round4_fast, ABI 11), so they
    are copied as they are. round(x, 4) on each was most of what converting a result cost - about
    1.5us of the 1.7us per simulation, paid on the calling thread for every job in a batch. The kernel
    rounds the scaled value rather than the exact binary one, so a field can sit one unit in the 4th
    decimal place away from what round(x, 4) gives; test_kernel_parity allows for exactly that.
    """
    car_charging_soc_next = pred.car_charging_soc_next[:]
    if result.car_soc_next_valid:
        # One read of the array field: each result.car_soc_next builds a fresh ctypes view
        car_soc_next = result.car_soc_next
        for car_n in range(pred.num_cars):
            car_charging_soc_next[car_n] = car_soc_next[car_n]

    iboost_next = result.iboost_next if pred.iboost_enable else pred.iboost_next

    return (
        result.final_metric,
        result.import_kwh_battery,
        result.import_kwh_house,
        result.export_kwh,
        result.soc_min,
        result.final_soc,
        result.soc_min_minute,
        result.battery_cycle,
        result.metric_keep,
        result.final_iboost,
        result.final_carbon_g,
        predict_soc,
        car_charging_soc_next,
        iboost_next,
        bool(result.iboost_running),
        bool(result.iboost_running_solar),
        bool(result.iboost_running_full),
    )


def reset_kernel_run_state(pred):
    """Clear the per-run state attributes exactly as the Python engine does - prediction.py:414-422

    Non-save runs never populate these, so they simply stay empty/False; a kernel run has to leave
    the Prediction in the same state a Python run would.
    """
    pred.predict_soc_best = {}
    pred.predict_metric_best = {}
    pred.predict_iboost_best = {}
    pred.predict_carbon_best = {}
    pred.predict_clipped_best = {}
    pred.predict_export_best = {}
    pred.predict_car_hold_best = {}
    pred.iboost_running = False
    pred.iboost_running_solar = False
    pred.iboost_running_full = False


def run_prediction_kernel_batch(pred, jobs, n_threads=1):
    """Run a whole fan-out of prediction scenarios through the kernel in one pk_run_batch call.

    Returns a list of (result_tuple, soc_range_min, soc_range_max, export_end_soc) in job order, where
    export_end_soc is the window-end SoC list for a job that asked for one and None otherwise, and result_tuple
    is the same 17-field tuple Prediction.run_prediction() returns, or None for a job the kernel
    refused - the caller re-runs those through the Python engine. Returns None when the batch could
    not be run at all (no kernel, no batch entry point, or a non-zero return code).

    Whether the kernel is allowed to answer at all is the caller's decision, not this function's:
    kernel_supported() also refuses debug and saving runs, and flush_batch checks it before getting
    here.

    Batched jobs never materialise the per-minute SoC series: their callers all discard it, and one
    buffer per job would be ~84MB on a large batch. The one thing a caller does want from it - the
    SoC range across a charge window - the kernel tracks inline over
    [soc_range_start_step, soc_range_end_step] instead.
    """
    lib = KERNEL_LIB
    if not lib or not KERNEL_HAS_BATCH or not getattr(pred, "kernel_handle", 0):
        return None

    # Jobs floored from a twin's window-end SoCs run in phase 1, after every phase 0 job (the twins
    # among them); results are handed back in the caller's order
    order = [index for index, job in enumerate(jobs) if job.floor_twin is None] + [index for index, job in enumerate(jobs) if job.floor_twin is not None]
    caller_jobs = jobs
    jobs = [caller_jobs[index] for index in order]
    n_jobs = len(jobs)
    # Packed jobs are copied into the job array after the loop; the per-field fallback fills it in place
    pack_jobs = _BATCH_JOB_STRUCT_USABLE
    job_array = None if pack_jobs else (PkBatchJob * n_jobs)()
    packed_jobs = []
    pack_job = _BATCH_JOB_STRUCT.pack
    addressof = ctypes.addressof
    result_array = (PkBatchResult * n_jobs)()
    # Every ctypes buffer behind a pointer field has to outlive the call. A packed job holds only the
    # buffer's address, so ctypes' container keepalive (job_array._objects) does not cover it: the
    # locals of this function do. The window arrays live in window_cache, the charge and export limit
    # buffers in their caches and this list, the window-end SoC buffers in export_end_buffers, and a
    # floor either here or on its job (a twin's floor is that twin's export_end_buffers entry).
    buffers = []
    # The charge fan-outs reuse the same window lists across every job, so their start/end arrays are
    # marshalled once per distinct list instead of once per job - which is most of what those batches
    # save. An export trial that moves a window's start builds its own list, which the trial's PV
    # scenarios share (PredictionBatch.shared_trial), so it is marshalled once per trial. Keyed on
    # identity, with the list retained so an id() cannot be recycled mid-batch. This relies on no
    # caller mutating a window list between enqueue and flush (see prediction_batch.py).
    window_cache = {}

    def window_arrays(windows):
        """Marshal a window list's start/end arrays, reusing an earlier job's arrays where possible"""
        entry = window_cache.get(id(windows))
        if entry is None:
            # From the identity-keyed bounds cache, which outlives the batch: the charge windows and a plan's
            # base export windows are the same lists batch after batch, so their arrays are built once, not once
            # per batch. That cache is kept honest by set_window_start/set_window_end (see its notes) and the
            # arrays are read-only to the kernel, as the single-run path already relies on.
            starts, ends = window_bound_arrays(windows)
            entry = (starts, ends, windows)
            window_cache[id(windows)] = entry
        return entry

    # The export limits are shared across a fan-out for exactly the same reason the window lists are,
    # so their marshalled PkExportLimit buffer is memoised the same way and on the same terms - keyed
    # on identity, with the list retained so an id() cannot be recycled mid-batch.
    limits_cache = {}
    # One window-end SoC buffer per job that asks for it, None otherwise, in job order - and by job, so a
    # phase 1 job can point its floor at its twin's buffer
    export_end_buffers = []
    export_end_by_job = {}

    # The scenarios of one trial share its charge limit list (PredictionBatch.shared_trial), and an export
    # fan-out shares one across every trial, so the buffer is memoised on the same terms as the two above
    charge_limit_cache = {}

    def charge_limit_array(charge_limit):
        """Marshal a charge limit list into a double buffer, reusing an earlier job's where possible"""
        entry = charge_limit_cache.get(id(charge_limit))
        if entry is None:
            entry = (double_array(charge_limit), charge_limit)
            charge_limit_cache[id(charge_limit)] = entry
        return entry[0]

    def limit_arrays(export_limits):
        """Marshal an export limit list into its PkExportLimit buffer, reusing an earlier job's where possible"""
        entry = limits_cache.get(id(export_limits))
        if entry is None:
            entry = (export_limit_array(export_limits), export_limits)
            limits_cache[id(export_limits)] = entry
        return entry

    for index, job in enumerate(jobs):
        charge_start, charge_end, _ = window_arrays(job.charge_window)
        export_start, export_end, _ = window_arrays(job.export_window)
        charge_limit = charge_limit_array(job.charge_limit)
        export_limits_buffer, _ = limit_arrays(job.export_limits)
        buffers.append((charge_limit, export_limits_buffer))

        export_end_buffer = (ctypes.c_double * len(job.export_window))() if (job.want_export_end_soc or job.need_export_end_soc) and job.export_window else None
        export_end_buffers.append(export_end_buffer)
        export_end_by_job[id(job)] = export_end_buffer
        floor_buffer = None
        phase = 0
        if job.floor_twin is not None:
            floor_buffer = export_end_by_job.get(id(job.floor_twin))
            phase = 1
        elif job.export_floor_soc is not None and len(job.export_floor_soc) == len(job.export_window):
            # A memo entry is either a ctypes buffer kept from an earlier twin or a list from the direct path
            floor_buffer = job.export_floor_soc if isinstance(job.export_floor_soc, ctypes.Array) else double_array(job.export_floor_soc)
            buffers.append(floor_buffer)

        # The caller's step is ignored - see run_prediction_kernel. Field order is PkBatchJob._fields_;
        # soc_out is always NULL because batched jobs never materialise the SoC series.
        if pack_jobs:
            packed_jobs.append(
                pack_job(
                    addressof(charge_limit),
                    addressof(charge_start),
                    addressof(charge_end),
                    addressof(export_limits_buffer),
                    addressof(export_start),
                    addressof(export_end),
                    0,
                    addressof(export_end_buffer) if export_end_buffer is not None else 0,
                    addressof(floor_buffer) if floor_buffer is not None else 0,
                    len(job.charge_window),
                    len(job.export_window),
                    int(job.pv_scenario),
                    job.end_record,
                    PREDICT_STEP,
                    job.soc_range_start_step,
                    job.soc_range_end_step,
                    phase,
                )
            )
        else:
            pk_job = job_array[index]
            pk_job.charge_limit = charge_limit
            pk_job.charge_start = charge_start
            pk_job.charge_end = charge_end
            pk_job.export_limits = export_limits_buffer
            pk_job.export_start = export_start
            pk_job.export_end = export_end
            pk_job.soc_out = None
            pk_job.export_end_soc_out = export_end_buffer
            pk_job.export_floor_soc = floor_buffer
            pk_job.n_charge = len(job.charge_window)
            pk_job.n_export = len(job.export_window)
            pk_job.pv_scenario = int(job.pv_scenario)
            pk_job.end_record = job.end_record
            pk_job.step = PREDICT_STEP
            pk_job.soc_range_start_step = job.soc_range_start_step
            pk_job.soc_range_end_step = job.soc_range_end_step
            pk_job.phase = phase

    if pack_jobs:
        job_array = (PkBatchJob * n_jobs).from_buffer_copy(b"".join(packed_jobs))

    return_code = lib.pk_run_batch(pred.kernel_handle, job_array, n_jobs, result_array, max(int(n_threads), 1))
    if return_code != 0:
        return None

    reset_kernel_run_state(pred)

    ordered = []
    for index in range(n_jobs):
        batch_result = result_array[index]
        if batch_result.status != 0:
            ordered.append((None, 0.0, 0.0, None))
            continue
        export_end_soc = None
        if jobs[index].want_export_end_soc or jobs[index].need_export_end_soc:
            buffer = export_end_buffers[index]
            # A caller asking for the SoCs gets a list; a twin's only reader is the batch, which keeps
            # the buffer itself (the memo and the floor take either)
            if buffer is None:
                export_end_soc = []
            elif jobs[index].want_export_end_soc:
                export_end_soc = list(buffer)
            else:
                export_end_soc = buffer
        ordered.append((kernel_result_tuple(pred, batch_result.result, {}), batch_result.soc_range_min, batch_result.soc_range_max, export_end_soc))
    results = [None] * n_jobs
    for position, index in enumerate(order):
        results[index] = ordered[position]
    return results


def run_prediction_kernel(pred, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, step, cache, export_floor_soc=None, series=True):
    """Run one prediction scenario through the C++ kernel.

    The caller's requested step is intentionally ignored - the kernel always simulates at
    PREDICT_STEP (5 minutes), see kernel_supported() - so a coarse "fast mode" step never
    reaches the kernel or the shared library ABI.

    With series=False, or for a cached run, the per-step SoC series is not produced and the
    series field of the result is an empty dict.

    Returns the same 17-tuple as Prediction.run_prediction() or None when the
    kernel could not run the scenario (caller falls back to the Python engine).
    """
    lib = KERNEL_LIB
    if not lib:
        return None

    # The kernel clips intersecting windows itself (clip_intersecting_charge_windows in
    # prediction_kernel.cpp), mirroring what the Python engine does before simulating. Doing it in
    # Python here cost more per simulation than the simulation, so the raw windows are handed over.

    n_steps = pred.forecast_minutes // PREDICT_STEP
    scenario = PkScenario()
    # The limits are fed to array.array directly: it coerces each item to a double in C, so the float() and
    # the intermediate list the comprehension built are both wasted work (measured 0.89 -> 0.53us per call).
    # The window fields keep their list comprehensions - map(itemgetter(...)) measured *slower* here at these
    # list lengths, the per-item call overhead outweighing what the comprehension costs.
    scenario.charge_limit = double_array(charge_limit)
    scenario.charge_start, scenario.charge_end = window_bound_arrays(charge_window)
    scenario.export_limits = export_limit_array(export_limits)
    scenario.export_start, scenario.export_end = window_bound_arrays(export_window)
    # A cached run discards the per-minute SoC series, and a caller that passes series=False does not
    # want it (see the `if want_series` block below), so the buffer is not allocated and the kernel
    # is told to skip filling it. That skips a round_py per step, which is snprintf+strtod and the
    # single most expensive thing in the kernel's hot loop - measured 52.8us -> 28.5us per scenario,
    # for a value that was being thrown away. Building the dict from the buffer costs more again.
    want_series = series and not cache
    soc_out = (ctypes.c_double * n_steps)() if want_series else None
    scenario.soc_out = soc_out
    floor_buffer = None
    if export_floor_soc is not None and len(export_floor_soc) == len(export_window):
        floor_buffer = export_floor_soc if isinstance(export_floor_soc, ctypes.Array) else double_array(export_floor_soc)
    scenario.export_floor_soc = floor_buffer
    scenario.n_charge = len(charge_window)
    scenario.n_export = len(export_window)
    scenario.pv_scenario = int(pv_scenario)
    scenario.end_record = end_record
    scenario.step = PREDICT_STEP  # the caller's step is ignored - see run_prediction_kernel docstring

    result = PkResult()
    return_code = lib.pk_run(pred.kernel_handle, ctypes.byref(scenario), ctypes.byref(result))
    if return_code != 0:
        return None

    reset_kernel_run_state(pred)

    # Assemble the same return value as the Python engine
    predict_soc = {}
    if want_series:
        # Indexed loop, not dict(zip(range(...), soc_out)): iterating a ctypes array boxes each double
        # through the sequence protocol and measured 34% slower than subscripting it.
        for k in range(n_steps):
            predict_soc[k * PREDICT_STEP] = soc_out[k]

    return kernel_result_tuple(pred, result, predict_soc)
