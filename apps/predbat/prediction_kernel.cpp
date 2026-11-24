// -----------------------------------------------------------------------------
// Predbat Home Battery System
// Copyright Trefor Southwell 2026 - All Rights Reserved
// This application maybe used for personal use only and not for commercial use
// -----------------------------------------------------------------------------
//
// C++ prediction kernel - a fast mirror of Prediction.run_prediction() in prediction.py.
//
// PARITY RULE: This file must produce bit-identical results to the Python engine
// for the scenarios it supports (see prediction_kernel.py capability check). The one
// documented exception is the 4dp rounding of the scalar results (round4_fast), which can
// differ from Python's round(x, 4) by one unit in the 4th decimal place.
// Any behavioural change to the hot loop in prediction.py MUST be mirrored here
// and PK_PARITY_REVISION below AND KERNEL_PARITY_REVISION in prediction_kernel.py must
// both be bumped. A mismatch at load time disables the kernel (Python fallback).
// Section comments reference the prediction.py line anchors they mirror.
//
// Build: bash apps/predbat/build_kernel.sh (g++/clang, C++17, no dependencies)

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <limits>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <map>
#include <memory>
#include <mutex>
// std::system_error, thrown when the system refuses a thread. libc++ pulls this in through <thread>,
// libstdc++ does not, so leaving it implicit builds on macOS and fails on GCC.
#include <system_error>
#include <thread>
#include <vector>

#if defined(__unix__) || defined(__APPLE__)
#include <pthread.h>
#endif

// ABI 4: PkScenario::soc_out may be null, and pk_run_batch was added. The null is the reason this had
// to move - Python now passes no SoC buffer for every cached run, and an ABI 3 binary writes to it
// unconditionally, so loading one against this Python segfaults on the first prediction rather than
// falling back. Bumping makes the loader reject it and use the Python engine, which is the whole
// point of the check.
// ABI 6: export limits moved from one packed double per window to three parallel arrays
// (mode/target/power). The packed form put the target in the integer part, the export power in the
// fraction and the mode in two reserved whole values, so the kernel had to unpack it by arithmetic -
// and reconstructing the power as 1 - frac round-tripped through binary floating point on the hot
// path.
// ABI 7: export limits are packed as PkExportLimit structs (array-of-structs) rather than those
// three arrays. Same three fields, but one buffer and one stride, with the (99.0, 100.0) gap gone
// because mode is explicit (GH#4914).
// ABI 8: io_credit, the bird-in-hand credit per step (prediction.py io_confirmed_credit), follows io_flag.
// ABI 9: PkBatchJob::export_end_soc_out - the rounded SoC at the step each export window ends, so plan
// scoring can floor pv10 export targets at where nominal reached without materialising the SoC series.
// ABI 10: export_floor_soc on PkScenario and PkBatchJob - one SoC per export window that each target
// export's target is raised to (as a whole percent, rounded down), mirroring floor_export_limits in
// prediction_batch.py - and PkBatchJob::phase, so a batch can floor a job from its nominal twin's
// export_end_soc_out within one call.
// ABI 11: the ten scalar PkResult fields from final_metric to final_carbon_g are returned already
// rounded to 4dp (round4_fast), and Python no longer rounds them. The layout is unchanged, but a binary
// from before this returns them unrounded, so it must be refused rather than read.
// ABI 12 (car cancel branch): the car slot cancel table (cancel_count to cancel_penalty_rate) follows car_rate_flat in PkContext.
// ABI 13 (car cancel branch): both of the above, plus cancel_floor_kw, each cancellable slot's car charge rate, after cancel_penalty_rate in PkContext.
// ABI 12 (main): the charge and discharge curves are rate grid curve rows of PK_CURVE_WIDTH (the battery rate grids).
// ABI 14: the car cancel branch's ABI 13 merged with main's ABI 12 - the cancel table and the PK_CURVE_WIDTH curve rows.
// ABI 15: inverter_reserve_full_only_above_80 follows inverter_support_feedin_first in PkContext (#6423).
// ABI 16: site_import_limit follows pv_ac_limit in PkContext (#5490).
// ABI 17: calculate_export_on_pv is removed from PkContext, so set_export_low_power is followed by inverter_can_charge_during_export (GH#6841).
// ABI 18: export_charge_slot_minutes follows has_iboost_plan in PkContext (#6553).
// ABI 19: PkContext gained export_budget_mode, export_budget_cap and the export budget seed at the end.
#define PK_ABI_VERSION 19
#define PK_CURVE_WIDTH 103 // a rate grid curve row: 101 SoC percents, the rated rate, then the absolute temperature cap
// Parity 14: the explicit (mode, target, power) fields replace the packed double throughout the hot
// loop (see the ABI 6 note); the floor a target exports to now reads the target field, matching
// prediction.py.
// Parity 15: in PV10, an Intelligent dispatch minute assumed gone (io_flag, beyond 30 minutes) no longer
// holds the battery for the car. The car still charges at the rate nominal pays, kept off the battery
// by adding it to the grid balance after the battery has acted; the rest of the import pays rate_max.
// Parity 16: each car charging in a step adds its own energy to the house load, not the running total
// across cars, which counted the first car once per car (GH#5313).
// Parity 17: a dispatch assumed gone pays the greater of rate_max (now the tariff's own highest import
// rate, without saving session or Axle rewards) and the slot's own rate (#5163).
// Parity 18: energy a charge window stores in a confirmed Intelligent dispatch run (io_credit) earns a score
// only credit off metric_keep.
// Parity 19 (main): in PV10, a dispatch minute of a confirmed run (io_credit set) is no longer assumed gone: the
// dispatch is kept and the non-car import pays PK_RUN_EVERY minutes of each half hour at the worst-case rate.
// Parity 19 (car cancel branch): an export over a cancellable car slot cancels it - car load off, buy-back penalty, dispatch rate reverted.
// Parity 20 (car cancel branch): a cancelled step is charged the buy-back penalty on at least the car's full charge rate (cancel_floor_kw).
// Parity 21 (car cancel branch): both of the above together; a cancelled step is not a confirmed run's dispatch, so it carries no dispatch_risk.
// Parity 20 (main): below a manual_soc or alert floor the keep penalty's import rate, and above a manual_soc_max
// ceiling its export rate, is at least PK_KEEP_TARGET_MIN_RATE, so a target in a free or negative-price
// slot still costs something to miss (#5162).
// Parity 22 (car cancel branch): the car cancel branch's parity 21 merged with main's parity 20.
// Parity 21 to 23 (main): the battery rate grids - each step's charge and discharge rate from a rate grid curve row.
// Parity 24: the car cancel branch's parity 22 merged with main's parity 23.
// Parity 25: a Powerwall hold in the 81-96% band charges its grid top-up losses to metric_keep (#6423).
// Parity 26: a battery charge is clamped so the site's grid import stays within site_import_limit (#5490).
// Parity 27: on a hybrid that clamp moves no more PV to the AC side than the inverter passes (#5490).
// Parity 28: the site import limit caps the charge window's charge rate instead of clamping every battery charge (#5490).
// Parity 29: the calculate_export_on_pv penalty on a forced export while PV is generating is removed (GH#6841).
// Parity 30: with export-on-charge off, each active export clips charge windows out to whole plan slots, so no
// slot both charges and exports (#6553).
// Parity 31: optional export energy budget (export_budget_mode) caps forced battery export, mirroring
// export_budget.py; a capped step recomputes the grid balance before the iBoost solar excess.
// Parity 32: pv_origin holds the PV part of the stored energy at export_budget_cap (export_budget.py), in the
// seed and after every step, so a battery bigger than the export allowance stores the rest as grid.
#define PK_PARITY_REVISION 32
#define PK_MAX_CARS 8
#define PK_CANCEL_MAX_SLOTS 64 // Must equal car_cancel.py CAR_CANCEL_MAX_SLOTS (it sizes PkContext's cancel arrays), so a change to either needs an ABI bump - the cancelled set is a 64-bit mask
#define PK_RUN_EVERY 5 // const.py RUN_EVERY
#define PK_KEEP_TARGET_MIN_RATE 1.0 // const.py KEEP_TARGET_MIN_RATE
#define PK_BAND_HOLD_MIN_PERCENT 80 // prediction.py BAND_HOLD_MIN_PERCENT
#define PK_BAND_HOLD_ROUND_UP_PERCENT 97 // prediction.py BAND_HOLD_ROUND_UP_PERCENT
#define PK_EXPORT_MODE_TARGET 0 // const.py EXPORT_MODE_TARGET
#define PK_EXPORT_MODE_FREEZE 1 // const.py EXPORT_MODE_FREEZE
#define PK_EXPORT_MODE_IDLE 2   // const.py EXPORT_MODE_IDLE

namespace {

// The three questions the simulation asks of an export limit. They read the mode field directly now
// rather than inferring it from a packed double, mirroring export_mode_of/export_target_of/
// export_power_of in utils.py.
// One export instruction per window. An array of these rather than three parallel arrays: the
// simulation reads all three fields of the same window on the same step, so they want to be on the
// same cache line, and it makes the Python side one buffer to fill instead of three.
struct PkExportLimit {
    int32_t mode;   // const.py EXPORT_MODE_TARGET / _FREEZE / _IDLE
    int32_t target; // SoC percent, meaningful only for EXPORT_MODE_TARGET
    double power;   // fraction of full export rate, 1.0 = full
};

inline bool pk_export_is_idle(int32_t mode) { return mode == PK_EXPORT_MODE_IDLE; }

// Export energy budget - mirror of export_budget.py (export_budget_battery_export_allowed / export_budget_update)
#define PK_EXPORT_BUDGET_PV_ORIGIN 1
#define PK_EXPORT_BUDGET_PV_EQUIVALENT 2

inline double pk_export_budget_house_from_battery(int32_t mode, double battery_out, double load, double pv)
{
    if (mode == PK_EXPORT_BUDGET_PV_ORIGIN) {
        return std::min(battery_out, std::max(load, 0.0));
    }
    return std::min(battery_out, std::max(load - pv, 0.0));
}

inline double pk_export_budget_allowed(int32_t mode, double bucket, double pv_part, double grid_part, double pv_now, double pv_direct_export, double house_from_battery_ac, double stored_to_ac)
{
    if (mode == PK_EXPORT_BUDGET_PV_EQUIVALENT) {
        return std::max(bucket + pv_now - pv_direct_export, 0.0);
    }
    const double house_stored = stored_to_ac > 0 ? house_from_battery_ac / stored_to_ac : 0.0;
    const double pv_left = std::max(pv_part - std::max(house_stored - grid_part, 0.0), 0.0);
    return pv_left * stored_to_ac;
}

inline void pk_export_budget_update(int32_t mode, double &bucket, double &pv_part, double &grid_part, double soc_before, double soc_after, double charge_kwh, double pv_now, double house_frac, double export_kwh, double cap)
{
    if (mode == PK_EXPORT_BUDGET_PV_EQUIVALENT) {
        bucket = std::min(std::max(bucket + pv_now - export_kwh, 0.0), cap);
        return;
    }
    const double delta = soc_after - soc_before;
    if (delta > 0) {
        const double pv_frac = charge_kwh > 0 ? std::min(charge_kwh, pv_now) / charge_kwh : 0.0;
        pv_part += delta * pv_frac;
        grid_part += delta * (1.0 - pv_frac);
    } else if (delta < 0) {
        const double removed = -delta;
        const double removed_house = removed * house_frac;
        const double removed_export = removed - removed_house;
        const double from_grid = std::min(grid_part, removed_house);
        grid_part -= from_grid;
        pv_part = std::max(pv_part - (removed_house - from_grid), 0.0);
        const double from_pv = std::min(pv_part, removed_export);
        pv_part -= from_pv;
        grid_part = std::max(grid_part - (removed_export - from_pv), 0.0);
    }
    const double total = pv_part + grid_part;
    if (total > 0) {
        const double scale = soc_after / total;
        pv_part *= scale;
        grid_part *= scale;
    } else {
        pv_part = 0.0;
        grid_part = soc_after;
    }
    if (pv_part > cap) {
        grid_part += pv_part - cap;
        pv_part = cap;
    }
}
inline bool pk_export_is_freeze(int32_t mode) { return mode == PK_EXPORT_MODE_FREEZE; }


// Mirror of CPython round(x, n): correctly-rounded decimal rounding (ties to even).
// snprintf performs a correctly-rounded binary->decimal conversion and strtod a
// correctly-rounded decimal->binary conversion, matching CPython's _Py_dg_dtoa path.
double round_py_slow(double value, int ndigits)
{
    if (!std::isfinite(value)) {
        return value;
    }
    char buf[64];
    snprintf(buf, sizeof(buf), "%.*f", ndigits, value);
    return strtod(buf, nullptr);
}

// round_py with the snprintf+strtod round trip (~96ns, the most expensive thing in the SoC-range and
// window-end loops) replaced by arithmetic wherever that provably gives the same double.
//
// With p = 10^ndigits (exact), y = value * p carries at most half an ulp of error. The correctly
// rounded decimal snprintf prints is the integer k nearest the EXACT value * p; nearbyint(y) is the
// integer nearest y. The two agree whenever y is further than half an ulp from a half-integer, and the
// guard below demands 1e-6, well above half an ulp of any |y| < 1e9. The string then denotes k / p,
// and strtod returns the double nearest k / p - which is exactly what the IEEE division k / p returns,
// as k and p are both exact. Anything near a tie, large, or non-finite takes the original path.
// pk_verify_round_py compares the two bit for bit, ties and signed zeros included.
__attribute__((noinline)) double round_py(double value, int ndigits)
{
    static const double pow10[] = {1.0, 10.0, 100.0, 1000.0, 10000.0, 100000.0, 1000000.0};
    if (ndigits >= 0 && ndigits <= 6 && std::isfinite(value)) {
        const double p = pow10[ndigits];
        const double y = value * p;
        if (std::fabs(y) < 1e9) {
            const double distance = std::fabs((y - std::floor(y)) - 0.5);
            if (distance > 1e-6) {
                return std::nearbyint(y) / p;
            }
        }
    }
    return round_py_slow(value, ndigits);
}

// The 4dp rounding the result fields are returned with (Python's kernel_result_tuple used to apply
// round(x, 4) to each). Scale, round half to even (nearbyint in the default rounding mode, as Python's
// round(float) does) and scale back - the division is correctly rounded, so the result is the double
// nearest k / 10^4. Unlike round_py this rounds the scaled double rather than the exact binary value,
// so a value within an ulp of a halfway point can land one unit in the 4th decimal place away from
// round(x, 4) - about 1 value in 10,000 on real plans, never enough to move one. That is accepted
// for the speed: round_py is ~96ns, this is a few, and ten fields are rounded per simulation.
inline double round4_fast(double value)
{
    return std::nearbyint(value * 1e4) / 1e4;
}

// Mirror of utils.py calc_percent_limit() for a scalar value
int32_t calc_percent_limit(double charge_limit, double soc_max)
{
    if (soc_max <= 0) {
        return 0;
    }
    return std::min(static_cast<int32_t>((charge_limit / soc_max * 100.0) + 0.5), 100);
}

// The SoC percent that Python's round(soc, 1) -> calc_percent_limit() pair produces.
//
// The 1dp rounding is not a modelling decision - it is there so utils.get_charge_rate_curve_cached's
// lru_cache hits - but rounding before the percent is taken occasionally moves the integer, so the
// kernel has to reproduce it exactly.
int32_t percent_via_round(double soc, double soc_max)
{
    return calc_percent_limit(round_py(soc, 1), soc_max);
}

// The number of entries of table[1..100] that are <= soc, for the non-decreasing table
// build_soc_percent_thresholds makes - exactly what std::upper_bound over table[1..] returns. The answer
// is the one p with (p == 0 or table[p] <= soc) and (p == 100 or table[p + 1] > soc), so walking from any
// starting p until both hold gives it; the hint only decides how far the walk goes. A battery's SoC
// moves a few percent at most between 5 minute steps, so starting from the previous step's percent is
// one or two comparisons where the binary search cost seven, each a hard-to-predict branch. soc must
// not be NaN (the caller only takes this path for soc >= 0), and table must hold 101 entries.
inline int32_t soc_percent_walk(const double *table, double soc, int32_t hint)
{
    int32_t p = hint;
    while (p < 100 && table[p + 1] <= soc) {
        p++;
    }
    while (p > 0 && table[p] > soc) {
        p--;
    }
    return p;
}

// Smallest SoC whose percent_via_round() reaches p, found by bisecting the double's bit pattern.
//
// Non-negative doubles compare in the same order as their bit patterns read as integers, so this is
// an exact bisection over every representable value in the bracket rather than an approximation:
// the boundary it returns is the true one, to the last bit.
double smallest_soc_for_percent(double soc_max, int32_t p, double hi_d)
{
    if (percent_via_round(0.0, soc_max) >= p) {
        return 0.0;
    }
    if (percent_via_round(hi_d, soc_max) < p) {
        return std::numeric_limits<double>::infinity();
    }
    uint64_t lo_bits, hi_bits;
    double lo_d = 0.0;
    std::memcpy(&lo_bits, &lo_d, sizeof(lo_bits));
    std::memcpy(&hi_bits, &hi_d, sizeof(hi_bits));
    while (hi_bits - lo_bits > 1) {
        const uint64_t mid_bits = lo_bits + (hi_bits - lo_bits) / 2;
        double mid_d;
        std::memcpy(&mid_d, &mid_bits, sizeof(mid_d));
        if (percent_via_round(mid_d, soc_max) >= p) {
            hi_bits = mid_bits;
        } else {
            lo_bits = mid_bits;
        }
    }
    double result;
    std::memcpy(&result, &hi_bits, sizeof(result));
    return result;
}

// Boundaries of the 101 SoC percent buckets, so the hot loop can map SoC to percent with a binary
// search over doubles instead of a round_py (snprintf + strtod, ~96ns and the most expensive thing
// in the loop - and unusable under threading, since it serialises on the C library's global locale).
// out[p] is the smallest SoC that reads as p percent; out[0] is unused.
void build_soc_percent_thresholds(std::vector<double> &out, double soc_max)
{
    out.assign(101, 0.0);
    if (soc_max <= 0) {
        return;
    }
    const double hi = soc_max * 2.0 + 1.0;
    for (int32_t p = 1; p <= 100; p++) {
        out[p] = smallest_soc_for_percent(soc_max, p, hi);
    }
    // upper_bound needs a non-decreasing sequence; the map is monotone so this only guards against
    // an unreachable percent leaving an infinity in front of a later finite entry
    for (int32_t p = 2; p <= 100; p++) {
        if (out[p] < out[p - 1]) {
            out[p] = out[p - 1];
        }
    }
}

// build_soc_percent_thresholds costs about half a millisecond - 100 exact bisections, each step a
// round_py - and its table depends on nothing but soc_max, yet every context used to build its own:
// about 31 per plan, nearly all of them for the marginal cost matrix. Contexts now copy a table
// memoised on soc_max's bit pattern. A hit returns exactly what a fresh build would, so no result
// changes. Guarded by its own mutex because contexts may be created from any thread, and bounded so a
// long-lived process that sees many battery sizes cannot grow it without limit.
std::mutex g_soc_table_mutex;
std::map<uint64_t, std::vector<double>> g_soc_table_cache;
constexpr size_t SOC_TABLE_CACHE_MAX = 16;

void cached_soc_percent_thresholds(std::vector<double> &out, double soc_max)
{
    uint64_t key;
    std::memcpy(&key, &soc_max, sizeof(key));
    {
        std::lock_guard<std::mutex> lock(g_soc_table_mutex);
        auto it = g_soc_table_cache.find(key);
        if (it != g_soc_table_cache.end()) {
            out = it->second;
            return;
        }
    }
    build_soc_percent_thresholds(out, soc_max);
    std::lock_guard<std::mutex> lock(g_soc_table_mutex);
    if (g_soc_table_cache.size() >= SOC_TABLE_CACHE_MAX) {
        g_soc_table_cache.clear();
    }
    g_soc_table_cache[key] = out;
}

// Per-plan static context passed from Python, arrays are all n_steps long
// (index k covers relative minute k*5) unless stated otherwise.
// Field order MUST match the ctypes Structure in prediction_kernel.py exactly.
struct PkContext {
    const double *rate_import;        // import rate per step
    const double *rate_export;        // export rate per step
    const double *alert_keep;         // alert keep value per step
    const double *alert_keep_max;     // soc ceiling keep value per step (manual_soc_max), negative = no ceiling
    const double *pv;                 // PV forecast kWh per step (central)
    const double *load;               // load kWh per step (central)
    const double *pv10;               // PV forecast kWh per step (PV10)
    const double *load10;             // load kWh per step (PV10)
    const double *pv90;               // PV forecast kWh per step (PV90)
    const double *load90;             // load kWh per step (PV90)
    const int32_t *charge_curve_row;    // per step, the row of charge_curves for that step's battery temperature
    const int32_t *discharge_curve_row; // per step, the row of discharge_curves
    const int32_t *io_flag;           // io_adjusted flag per step
    const double *io_credit;          // bird-in-hand credit, pence per kWh stored, per step
    const double *charge_curves;      // rows x 103: battery charge ceiling (kW/min) by SoC percent, the rated rate and the absolute cap, one row per distinct temperature (rate grid)
    const double *discharge_curves;   // rows x 103: battery discharge ceiling by SoC percent, the rated rate and the absolute cap
    const double *carbon;             // carbon intensity per step
    const double *gas_rate;           // gas rate per step, pre-scaled by iboost_gas_scale
    const double *iboost_plan_load;   // iBoost plan load kW per step (in_iboost_slot)
    const double *car_load_flat;      // car charging load kW, num_cars * n_steps (in_car_slot)
    const double *car_rate_flat;      // car premium rate, num_cars * n_steps (in_car_slot)

    // Car slot cancel table - car_cancel.py CarCancelTable; cancel_count is 0 and the pointers null without one
    int32_t cancel_count;                     // cancellable slots, at most PK_CANCEL_MAX_SLOTS; bit j of a mask is slot j
    int32_t cancel_start[PK_CANCEL_MAX_SLOTS]; // slot j's start, absolute minutes
    int32_t cancel_end[PK_CANCEL_MAX_SLOTS];   // slot j's end, absolute minutes
    uint64_t cancel_forced_mask;              // the slots a charger is force-holding off, cancelled whatever the plan does
    const int32_t *cancel_slot_flat;          // num_cars * n_steps: the slot j in_car_slot() picks for that car and step, or -1
    const uint64_t *cancel_need_mask;         // per step: the cancellable dispatches covering it (rounded out to half hours)
    const int32_t *cancel_trusted;            // per step: 1 when a dispatch that cannot be cancelled covers it
    const double *cancel_revert_rate;         // per step: the rate a cancelled dispatch reverts to, or negative when it cannot
    double cancel_penalty_rate;               // what each cancelled kWh costs to buy back (car_cancel.py CarCancelTable.penalty_rate)
    double cancel_floor_kw[PK_CANCEL_MAX_SLOTS]; // slot j's car charge rate: a cancelled step is charged on at least this

    double soc_kw;
    double soc_max;
    double reserve;
    double best_soc_min;
    double best_soc_keep;
    double best_soc_keep_weight;
    double battery_loss;
    double battery_loss_discharge;
    double inverter_loss;
    double inverter_freeze_export_discharge_rate; // per-minute rate (multiplied by step in the kernel), residual battery-side discharge entering the AC balance during Freeze Export
    double inverter_limit;    // per-minute rate (multiplied by step in the kernel)
    double export_limit;      // per-minute rate
    double pv_ac_limit;       // per-minute rate
    double site_import_limit; // per-minute rate, 0 = no limit (#5490)
    double battery_rate_min;
    double battery_rate_max_charge;
    double battery_rate_max_charge_dc;
    double battery_rate_max_discharge;
    double battery_rate_max_export;
    double battery_rate_max_scaling;
    double battery_rate_max_scaling10;
    double battery_rate_max_scaling_discharge;
    double charge_rate_now;
    double discharge_rate_now;
    double rate_max;
    double cost_today_sofar;
    double carbon_today_sofar;
    double export_today_now;
    double iboost_today;
    double car_charging_loss;
    double car_charging_limit[PK_MAX_CARS];
    double car_charging_soc[PK_MAX_CARS];
    double iboost_max_energy;
    double iboost_max_power;
    double iboost_min_power;
    double iboost_min_soc;
    double iboost_rate_threshold;
    double iboost_rate_threshold_export;

    int32_t n_steps;
    int32_t minutes_now;
    int32_t forecast_minutes;
    int32_t inverter_hybrid;
    int32_t set_charge_freeze;
    int32_t set_reserve_enable;
    int32_t set_export_freeze;
    int32_t set_export_freeze_only;
    int32_t set_charge_window;
    int32_t set_export_window;
    int32_t set_discharge_during_charge;
    int32_t set_export_low_power;
    int32_t inverter_can_charge_during_export;
    int32_t inverter_support_feedin_first;
    int32_t inverter_reserve_full_only_above_80;
    int32_t num_cars;
    int32_t car_energy_reported_load;
    int32_t car_charging_from_battery;
    int32_t carbon_enable;
    int32_t iboost_enable;
    int32_t iboost_solar;
    int32_t iboost_solar_excess;
    int32_t iboost_gas;
    int32_t iboost_gas_export;
    int32_t iboost_charging;
    int32_t iboost_prevent_discharge;
    int32_t iboost_on_export;
    int32_t has_rate_gas;
    int32_t has_iboost_plan;
    int32_t export_charge_slot_minutes; // > 0: a charge never shares a plan slot this long with an active export (#6553)
    int32_t export_budget_mode;           // 0 off, 1 pv_origin, 2 pv_equivalent
    double export_budget_cap;             // kWh, resolved (soc_max when not configured)
    double export_budget_seed_bucket;     // pv_equivalent bucket at minutes_now
    double export_budget_seed_pv_share;   // pv_origin share of the stored energy that is PV
};

// Per-scenario inputs; field order MUST match the ctypes Structure in prediction_kernel.py.
struct PkScenario {
    const double *charge_limit;   // kWh target per charge window
    const int32_t *charge_start;  // absolute minutes
    const int32_t *charge_end;
    const PkExportLimit *export_limits; // one instruction per export window
    const int32_t *export_start;
    const int32_t *export_end;
    double *soc_out;              // caller-allocated, n_steps entries, filled with round(soc, 3)
    const double *export_floor_soc; // optional, n_export entries: raise each target export to this SoC (-1 = none)

    int32_t n_charge;
    int32_t n_export;
    int32_t pv_scenario;          // 0 = nominal, 1 = pv10, 2 = pv90
    int32_t end_record;
    int32_t step;
};

// Scalar results; field order MUST match the ctypes Structure in prediction_kernel.py.
struct PkResult {
    double final_metric;
    double import_kwh_battery;
    double import_kwh_house;
    double export_kwh;
    double soc_min;
    double final_soc;
    double battery_cycle;
    double metric_keep;
    double final_iboost;
    double final_carbon_g;
    double car_soc_next[PK_MAX_CARS]; // rounded to 3dp, valid when car_soc_next_valid
    double iboost_next;               // valid when iboost_enable
    int32_t soc_min_minute;
    int32_t car_soc_next_valid;
    int32_t iboost_running;
    int32_t iboost_running_solar;
    int32_t iboost_running_full;
};

// One scenario in a pk_run_batch() call; field order MUST match the ctypes Structure in
// prediction_kernel.py.
//
// This is deliberately a separate type from PkScenario rather than extra fields on it: pk_run keeps
// its existing layout, so a kernel binary predating the batch entry point still loads and runs, and
// Python falls back to looping pk_run when pk_run_batch is absent.
//
// soc_out may be null. A batched scenario is always a cached (non-saving) run, whose caller discards
// the per-minute SoC series, and materialising one buffer per job would cost ~84MB on a large batch.
// The one thing callers do want from the series is the SoC range across a charge window, so the
// kernel tracks that inline over [soc_range_start_step, soc_range_end_step] instead - set
// soc_range_start_step < 0 to skip it.
struct PkBatchJob {
    const double *charge_limit;
    const int32_t *charge_start;
    const int32_t *charge_end;
    const PkExportLimit *export_limits;
    const int32_t *export_start;
    const int32_t *export_end;
    double *soc_out; // optional, null to skip
    // Optional, null to skip: n_export entries, each the rounded SoC at the step a target export window
    // ends (predict_soc[int((end - minutes_now) / 5) * 5]), or -1 for any other window or a step not simulated
    double *export_end_soc_out;
    // Optional, null to skip: n_export entries, the export floor SoCs (see PkScenario). May point at
    // another job's export_end_soc_out in the same batch, in which case that job must be in phase 0
    // and this one in phase 1.
    const double *export_floor_soc;

    int32_t n_charge;
    int32_t n_export;
    int32_t pv_scenario;
    int32_t end_record;
    int32_t step;
    int32_t soc_range_start_step; // <0 to skip the SoC range scan
    int32_t soc_range_end_step;   // inclusive
    // 0 or 1. Phase 0 jobs all run before any phase 1 job; the jobs must be ordered by phase.
    int32_t phase;
};

// Result for one batched scenario; field order MUST match the ctypes Structure in
// prediction_kernel.py. soc_range_min/max mirror thread_run_prediction_charge_min_max's scan over
// predict_soc and are only meaningful when the job asked for a range.
struct PkBatchResult {
    PkResult result;
    double soc_range_min;
    double soc_range_max;
    int32_t status; // 0 = ok, matching pk_run's return codes otherwise
    int32_t pad;
};

// Reusable per-simulation scratch buffers.
//
// build_window_membership assigns n_steps entries and the clip helpers clear-then-push, so all of
// these can be reused across scenarios without reallocating - which matters a lot under threading:
// each scenario would otherwise heap-allocate ~70KB, and 1200 of those per batch put every worker
// thread in contention on the allocator. Measured 4 threads at 0.6x of serial before this, because
// the simulation is cheap enough that malloc, not arithmetic, was the bottleneck.
//
// See thread_scratch() below: one of these now serves every batch a thread runs, not one per call.

// Counts PkScratch constructions for the life of the library, for pk_scratch_construct_count(). The
// suite asserts this stops growing with the number of batches rather than trusting the reuse.
std::atomic<int64_t> g_scratch_constructions{0};
// Counts pk_run_batch calls; each call's jobs carry its value so per-thread window setup is never reused across calls
std::atomic<uint64_t> g_batch_epoch{0};

// Counts worker threads started for the life of the library, for pk_worker_thread_count(). Thread
// creation measured 7.5us each and a benchmark plan used to start 201,545 of them - 1.5s of a 26s
// plan, which is what the pool exists to stop paying. The suite asserts this stops growing.
std::atomic<int64_t> g_worker_threads_started{0};

struct PkScratch {
    std::vector<int32_t> charge_member, export_member;
    std::vector<int32_t> clipped_start, clipped_end;
    std::vector<double> clipped_limit;
    std::vector<int32_t> export_end_at_step;
    std::vector<int32_t> export_floor_percent;
    // Window setup carried from one job to the next within one pk_run_batch call - see pk_run_one. The
    // keys are the addresses of the job's buffers, which identify their contents only while the batch's
    // buffers are all alive and unmodified, so setup_epoch ties every entry to the single batch call that
    // made it (0 is "never cache": pk_run).
    uint64_t setup_epoch = 0;
    bool export_setup_valid = false;
    const int32_t *export_key_start = nullptr;
    const int32_t *export_key_end = nullptr;
    const PkExportLimit *export_key_limits = nullptr;
    int32_t export_key_n = 0;
    std::vector<std::pair<int32_t, int32_t>> export_active;
    bool charge_setup_valid = false;
    const int32_t *charge_key_start = nullptr;
    const int32_t *charge_key_end = nullptr;
    int32_t charge_key_n = 0;
    std::vector<uint8_t> charge_enabled_key; // which charge windows have a limit above zero, the only way a limit changes the clipping
    std::vector<uint8_t> charge_enabled_now;
    std::vector<int32_t> clipped_src;

    PkScratch()
    {
        g_scratch_constructions.fetch_add(1, std::memory_order_relaxed);
    }
};

// One scratch per thread, reused for that thread's lifetime.
//
// Every field is fully rewritten before it is read on each run - build_window_membership assigns
// exactly n_steps entries and the clip helpers clear-then-push - which is the same invariant that
// already let one scratch serve a whole stride within a batch. Extending it across calls means a
// thread grows these buffers once instead of once per call: a benchmark plan issues ~25,000 batch
// calls, and at a median of 6 jobs each the ~70KB allocation was the same order as the simulation it
// wrapped.
//
// Thread-local rather than per-context because nothing here survives a simulation, so it never needs
// to belong to a particular context. A thread that later runs a context with a different n_steps
// simply has the vectors reassigned to the new length.
static PkScratch &thread_scratch()
{
    static thread_local PkScratch scratch;
    return scratch;
}

// Deep-copied context storage so Python-side buffers can be freed after create
struct ContextStore {
    std::vector<double> rate_import, rate_export, alert_keep, alert_keep_max;
    std::vector<double> pv, load, pv10, load10, pv90, load90;
    std::vector<int32_t> charge_curve_row, discharge_curve_row;
    std::vector<int32_t> io_flag;
    std::vector<double> io_credit;
    std::vector<double> charge_curves, discharge_curves;
    std::vector<double> carbon, gas_rate, iboost_plan_load;
    std::vector<double> car_load_flat, car_rate_flat;
    std::vector<int32_t> cancel_slot_flat, cancel_trusted;
    std::vector<uint64_t> cancel_need_mask;
    std::vector<double> cancel_revert_rate;
    std::vector<double> soc_percent_threshold; // see build_soc_percent_thresholds
    PkContext ctx;
};

std::mutex g_context_mutex;
std::map<int64_t, std::unique_ptr<ContextStore>> g_contexts;
int64_t g_next_handle = 1;

// Mirror of prediction.py get_diff()
inline double get_diff(double battery_draw, double pv_dc, double pv_ac, double load_yesterday, double inverter_loss, double inverter_loss_recp)
{
    double battery_balance = battery_draw + pv_dc;
    battery_balance = (battery_balance > 0) ? battery_balance * inverter_loss : battery_balance * inverter_loss_recp;
    return load_yesterday - battery_balance - pv_ac;
}

// Mirror of prediction.py get_total_inverted()
inline double get_total_inverted(double battery_draw, double pv_dc, double pv_ac, double inverter_loss, bool inverter_hybrid)
{
    double battery_balance = battery_draw + pv_dc;
    double total_inverted = (battery_balance > 0) ? battery_balance : std::fabs(battery_balance) / inverter_loss;
    if (inverter_hybrid) {
        total_inverted += pv_ac / inverter_loss;
    }
    return total_inverted;
}

// Mirror of prediction.py site_import_charge_max(): the most the battery can charge this step while the site's grid
// import stays within site_import_limit. site_load is the house and any car; neither is reduced (#5490). On a hybrid
// whose house and car alone are over the limit, PV goes to the house only as far as the inverter can pass it
inline double site_import_charge_max(double pv_now, double site_load, double site_import_limit, double inverter_loss, double inverter_loss_ac, bool inverter_hybrid, double inverter_limit)
{
    const double headroom = site_import_limit - site_load;
    if (!inverter_hybrid) {
        return std::max((headroom + pv_now * inverter_loss_ac) * inverter_loss, 0.0);
    }
    if (headroom >= 0) {
        return pv_now + headroom * inverter_loss;
    }
    return std::max({pv_now + headroom / inverter_loss_ac, pv_now - inverter_limit * inverter_loss / inverter_loss_ac, 0.0});
}

// Mirror of utils.py get_charge_rate_curve_cached()/get_discharge_rate_curve_cached() (rate_curve_ceiling()).
// soc_key is passed exactly as Python does (usually round(soc, 1), but raw soc for the DC-rate lookups).
// curve_row is the step's battery ceiling by SoC percent in kW/min (an absolute rate grid row); the path's own maximum
// is a separate limit.
// Entry 101 of a row is the rated rate the row was scaled from: at or below it the ceiling is absolute, above it (a
// hybrid's DC charge) the row scales with the path under the absolute temperature cap in entry 102 - mirrors utils.py
// rate_curve_ceiling().
inline double rate_curve_pct(int32_t soc_percent, double rate_setting, double rate_max, const double *curve_row, double rate_min)
{
    soc_percent = std::max(std::min(soc_percent, int32_t(100)), int32_t(0));
    const double rated = curve_row[101];
    const double max_rate = (rate_max <= rated || rated <= 0.0) ? std::min(rate_max, curve_row[soc_percent]) : std::min(curve_row[soc_percent] * (rate_max / rated), curve_row[102]);
    return std::max(std::min(rate_setting, max_rate), rate_min);
}

inline double rate_curve(double soc_key, double rate_setting, double rate_max, const double *curve_row, double soc_max, double rate_min)
{
    return rate_curve_pct(calc_percent_limit(soc_key, soc_max), rate_setting, rate_max, curve_row, rate_min);
}

// Build per-step window membership, mirroring Prediction.find_charge_window_optimised():
// dict keyed by absolute minute stepping 5 from each window start, last window wins,
// looked up at minute_absolute = minutes_now + k*5 (so misaligned windows never match).
// Mirrors remove_intersecting_windows() in utils.py, which the Python engine applies before
// simulating. Charge windows that collide with an enabled export window are trimmed, and a window
// with an export landing inside it is split in two. Two rules are easy to get wrong and are pinned
// by tests: a window that was never clipped survives whatever its length, while a remnant clipping
// itself created is dropped below 5 minutes; and windows that merely touch at a boundary overlap
// arithmetically but remove nothing, so they must not count as clipped.
//
// PARITY: any change here must be mirrored in utils.remove_intersecting_windows and vice versa.
//
// pk_floor_div rounds towards minus infinity, as Python's // does, so the two engines agree on any minute.
//
// slot_minutes > 0 (export-on-charge off) widens each active export out to whole plan slots before it clips, so a
// charge cut to the front of a slot whose back half exports is cut back to the slot start instead (#6553).
static inline int32_t pk_floor_div(int32_t a, int32_t b)
{
    int32_t q = a / b;
    if ((a % b != 0) && ((a < 0) != (b < 0))) {
        q--;
    }
    return q;
}

static void build_export_active(std::vector<std::pair<int32_t, int32_t>> &export_active, int32_t n_export, const int32_t *export_start, const int32_t *export_end, const PkExportLimit *export_limits, int32_t slot_minutes)
{
    export_active.clear();
    export_active.reserve(n_export);
    for (int32_t n = 0; n < n_export; n++) {
        if (!pk_export_is_idle(export_limits[n].mode)) {
            int32_t start = export_start[n];
            int32_t end = export_end[n];
            if (slot_minutes > 0) {
                start = pk_floor_div(start, slot_minutes) * slot_minutes;
                end = -pk_floor_div(-end, slot_minutes) * slot_minutes;
            }
            export_active.emplace_back(start, end);
        }
    }
    std::sort(export_active.begin(), export_active.end());
}

// out_src[i] is the index of the charge window that out_*[i] came from, so a caller that has cached the
// clipped windows can refresh just the limits when only the limit values change.
static void clip_intersecting_charge_windows(std::vector<int32_t> &out_start, std::vector<int32_t> &out_end, std::vector<double> &out_limit, std::vector<int32_t> &out_src, int32_t n_charge, const int32_t *charge_start, const int32_t *charge_end, const double *charge_limit,
                                             const std::vector<std::pair<int32_t, int32_t>> &export_active)
{
    // The outputs are written by index rather than with push_back, which was a call per segment and the
    // clip is a visible share of a job. Most charge windows yield one or two segments, so the outputs
    // start at two per charge window, but a charge window with k enabled export windows strictly inside
    // it yields k + 1, so emit grows them whenever they are full
    size_t capacity = static_cast<size_t>(n_charge) * 2;
    out_start.resize(capacity);
    out_end.resize(capacity);
    out_limit.resize(capacity);
    out_src.resize(capacity);
    size_t count = 0;
    auto emit = [&](int32_t start, int32_t end, double limit, int32_t src) {
        if (count == capacity) {
            capacity = capacity * 2 + 2;
            out_start.resize(capacity);
            out_end.resize(capacity);
            out_limit.resize(capacity);
            out_src.resize(capacity);
        }
        out_start[count] = start;
        out_end[count] = end;
        out_limit[count] = limit;
        out_src[count] = src;
        count++;
    };

    for (int32_t n = 0; n < n_charge; n++) {
        int32_t start = charge_start[n];
        int32_t end = charge_end[n];
        const double limit = charge_limit[n];

        if (!(limit > 0.0)) {
            // A disabled charge window can never be clipped
            emit(start, end, limit, n);
            continue;
        }

        bool clipped = false;
        for (const auto &dw : export_active) {
            const int32_t dstart = dw.first;
            const int32_t dend = dw.second;
            // export_active is sorted by start and a window's end only ever moves down while it is clipped, so
            // once an export window starts at or after the end none that follow can overlap it either
            if (dstart >= end) {
                break;
            }
            if (dend >= start) {
                if (dstart <= start) {
                    if (start != dend) {
                        start = dend;
                        clipped = true;
                    }
                } else if (dend >= end) {
                    if (end != dstart) {
                        end = dstart;
                        clipped = true;
                    }
                } else {
                    // Two segments - emit the head now, carry on clipping the tail
                    if ((dstart - start) >= 5) {
                        emit(start, dstart, limit, n);
                    }
                    start = dend;
                    clipped = true;
                }
            }
        }

        if (!clipped || ((end - start) >= 5)) {
            emit(start, end, limit, n);
        }
    }
    out_start.resize(count);
    out_end.resize(count);
    out_limit.resize(count);
    out_src.resize(count);
}

// Shared with the charge side, which has a bare kWh limit and no mode - hence both arrays, with
// only the one matching is_export ever read.
void build_window_membership(std::vector<int32_t> &member, int32_t n_windows, const int32_t *starts, const int32_t *ends, const double *limits, const PkExportLimit *export_limits, bool is_export, int32_t minutes_now, int32_t n_steps)
{
    member.assign(n_steps, -1);
    for (int32_t window_n = 0; window_n < n_windows; window_n++) {
        if (is_export ? pk_export_is_idle(export_limits[window_n].mode) : !(limits[window_n] > 0.0)) {
            continue;
        }
        for (int32_t m = starts[window_n]; m < ends[window_n]; m += 5) {
            int32_t rel = m - minutes_now;
            if (rel >= 0 && (rel % 5) == 0) {
                int32_t k = rel / 5;
                if (k < n_steps) {
                    member[k] = window_n;
                }
            }
        }
    }
}

} // namespace

extern "C" {

// ABI version of the shared library, checked by the Python loader
int32_t pk_abi_version(void)
{
    return PK_ABI_VERSION;
}

// Parity revision, must match KERNEL_PARITY_REVISION in prediction_kernel.py
int32_t pk_parity_revision(void)
{
    return PK_PARITY_REVISION;
}

// Create a per-plan context; deep-copies all arrays. Returns a handle (>0) or 0 on error.
int64_t pk_context_create(const PkContext *in)
{
    if (!in || in->n_steps <= 0 || in->num_cars < 0 || in->num_cars > PK_MAX_CARS || in->cancel_count < 0 || in->cancel_count > PK_CANCEL_MAX_SLOTS) {
        return 0;
    }
    auto store = std::make_unique<ContextStore>();
    cached_soc_percent_thresholds(store->soc_percent_threshold, in->soc_max);
    size_t n = static_cast<size_t>(in->n_steps);
    store->rate_import.assign(in->rate_import, in->rate_import + n);
    store->rate_export.assign(in->rate_export, in->rate_export + n);
    store->alert_keep.assign(in->alert_keep, in->alert_keep + n);
    store->alert_keep_max.assign(in->alert_keep_max, in->alert_keep_max + n);
    store->pv.assign(in->pv, in->pv + n);
    store->load.assign(in->load, in->load + n);
    store->pv10.assign(in->pv10, in->pv10 + n);
    store->load10.assign(in->load10, in->load10 + n);
    store->pv90.assign(in->pv90, in->pv90 + n);
    store->load90.assign(in->load90, in->load90 + n);
    store->charge_curve_row.assign(in->charge_curve_row, in->charge_curve_row + n);
    store->discharge_curve_row.assign(in->discharge_curve_row, in->discharge_curve_row + n);
    store->io_flag.assign(in->io_flag, in->io_flag + n);
    store->io_credit.assign(in->io_credit, in->io_credit + n);
    // The tables hold one row per distinct step temperature: as many rows as the highest row index used, plus one
    const size_t charge_rows = n > 0 ? static_cast<size_t>(*std::max_element(store->charge_curve_row.begin(), store->charge_curve_row.end())) + 1 : 1;
    const size_t discharge_rows = n > 0 ? static_cast<size_t>(*std::max_element(store->discharge_curve_row.begin(), store->discharge_curve_row.end())) + 1 : 1;
    store->charge_curves.assign(in->charge_curves, in->charge_curves + PK_CURVE_WIDTH * charge_rows);
    store->discharge_curves.assign(in->discharge_curves, in->discharge_curves + PK_CURVE_WIDTH * discharge_rows);
    store->carbon.assign(in->carbon, in->carbon + n);
    store->gas_rate.assign(in->gas_rate, in->gas_rate + n);
    store->iboost_plan_load.assign(in->iboost_plan_load, in->iboost_plan_load + n);
    size_t n_car = static_cast<size_t>(in->num_cars) * n;
    if (n_car > 0) {
        store->car_load_flat.assign(in->car_load_flat, in->car_load_flat + n_car);
        store->car_rate_flat.assign(in->car_rate_flat, in->car_rate_flat + n_car);
    }
    if (in->cancel_count > 0) {
        if (n_car > 0) {
            store->cancel_slot_flat.assign(in->cancel_slot_flat, in->cancel_slot_flat + n_car);
        }
        store->cancel_need_mask.assign(in->cancel_need_mask, in->cancel_need_mask + n);
        store->cancel_trusted.assign(in->cancel_trusted, in->cancel_trusted + n);
        store->cancel_revert_rate.assign(in->cancel_revert_rate, in->cancel_revert_rate + n);
    }
    store->ctx = *in;
    store->ctx.rate_import = store->rate_import.data();
    store->ctx.rate_export = store->rate_export.data();
    store->ctx.alert_keep = store->alert_keep.data();
    store->ctx.alert_keep_max = store->alert_keep_max.data();
    store->ctx.pv = store->pv.data();
    store->ctx.load = store->load.data();
    store->ctx.pv10 = store->pv10.data();
    store->ctx.load10 = store->load10.data();
    store->ctx.pv90 = store->pv90.data();
    store->ctx.load90 = store->load90.data();
    store->ctx.charge_curve_row = store->charge_curve_row.data();
    store->ctx.discharge_curve_row = store->discharge_curve_row.data();
    store->ctx.io_flag = store->io_flag.data();
    store->ctx.io_credit = store->io_credit.data();
    store->ctx.charge_curves = store->charge_curves.data();
    store->ctx.discharge_curves = store->discharge_curves.data();
    store->ctx.carbon = store->carbon.data();
    store->ctx.gas_rate = store->gas_rate.data();
    store->ctx.iboost_plan_load = store->iboost_plan_load.data();
    store->ctx.car_load_flat = store->car_load_flat.data();
    store->ctx.car_rate_flat = store->car_rate_flat.data();
    store->ctx.cancel_slot_flat = in->cancel_count > 0 ? store->cancel_slot_flat.data() : nullptr;
    store->ctx.cancel_need_mask = in->cancel_count > 0 ? store->cancel_need_mask.data() : nullptr;
    store->ctx.cancel_trusted = in->cancel_count > 0 ? store->cancel_trusted.data() : nullptr;
    store->ctx.cancel_revert_rate = in->cancel_count > 0 ? store->cancel_revert_rate.data() : nullptr;

    std::lock_guard<std::mutex> lock(g_context_mutex);
    int64_t handle = g_next_handle++;
    g_contexts[handle] = std::move(store);
    return handle;
}

// Free a context created by pk_context_create
void pk_context_free(int64_t handle)
{
    std::lock_guard<std::mutex> lock(g_context_mutex);
    g_contexts.erase(handle);
}

// Run one prediction scenario. Returns 0 on success, non-zero on error.
// Mirrors the hot loop of Prediction.run_prediction() (prediction.py:385-1200) for the
// supported configuration: save=None, debug off, step=5 (cars, iBoost and carbon included).
// Look up a context by handle, or null when the handle is unknown. The returned pointer stays valid
// as long as the caller does not free the context concurrently, which no caller does: contexts are
// created once per plan and released by a weakref finaliser once the Prediction is gone.
static const ContextStore *lookup_context(int64_t handle)
{
    std::lock_guard<std::mutex> lock(g_context_mutex);
    auto it = g_contexts.find(handle);
    if (it == g_contexts.end()) {
        return nullptr;
    }
    return it->second.get();
}

// Simulate one scenario against an already-resolved context.
//
// Shared by pk_run and pk_run_batch, and safe to call concurrently on one context: c is const, every
// working value below is a local, and results go only to the caller's own out/soc_range slots.
//
// soc_out may be null (see PkBatchJob). soc_range_min/max are optional out-params: when non-null and
// soc_range_start_step >= 0, they receive the min/max of the rounded SoC over that inclusive step
// range, mirroring the predict_soc scan in Prediction.thread_run_prediction_charge_min_max.
static int32_t pk_run_one(const ContextStore *store, const PkScenario *s, PkResult *out, int32_t soc_range_start_step, int32_t soc_range_end_step, double *soc_range_min_out, double *soc_range_max_out, double *export_end_soc_out, PkScratch &scratch, uint64_t setup_epoch)
{
    const PkContext *c = &store->ctx;
    const std::vector<double> &soc_pct_threshold = store->soc_percent_threshold;
    if (!s || !out || s->step != 5) {
        return 2;
    }
    // Seeded to match Prediction.thread_run_prediction_charge_min_max, which starts min at soc_max
    // and max at 0 so a range covering no recorded step leaves them in that state
    double soc_range_min = c->soc_max;
    double soc_range_max = 0.0;
    const bool want_soc_range = soc_range_start_step >= 0;

    const int32_t pv_scenario = s->pv_scenario;
    const bool is_pv10 = pv_scenario == 1;
    const bool is_pv90 = pv_scenario == 2;
    const int32_t step = s->step;
    const int32_t n_steps = c->n_steps;
    const bool inverter_hybrid = c->inverter_hybrid != 0;

    // Window membership - prediction.py:494-495 / find_charge_window_optimised
    std::vector<int32_t> &charge_window_optimised = scratch.charge_member;
    std::vector<int32_t> &export_window_optimised = scratch.export_member;

    // The caller hands over the raw charge windows; clipping them against the export windows used to
    // be done in Python on every simulation, which cost more than the simulation itself
    std::vector<int32_t> &clipped_start = scratch.clipped_start;
    std::vector<int32_t> &clipped_end = scratch.clipped_end;
    std::vector<double> &clipped_limit = scratch.clipped_limit;
    // Within one pk_run_batch call most jobs share their window buffers (a charge fan-out reuses the
    // windows and export plan and changes one limit; an export trial's scenarios share everything), so
    // the setup below is carried over from the previous job on the same thread whenever it would come
    // out the same. A buffer address names its contents for the length of one batch (Python keeps every
    // buffer alive and unwritten until pk_run_batch returns), so the keys are addresses and the epoch
    // drops everything when a new batch starts.
    //  - export side: depends on the export windows and which export limits are idle - the buffers
    //  - charge side: also on the charge windows and on which charge limits are above zero (a disabled
    //    window is never clipped and never a member); the limit values themselves only come through as
    //    clipped_limit, which is refreshed from the source window every job
    const bool use_setup_cache = setup_epoch != 0;
    if (!use_setup_cache || scratch.setup_epoch != setup_epoch) {
        scratch.setup_epoch = setup_epoch;
        scratch.export_setup_valid = false;
        scratch.charge_setup_valid = false;
    }
    const bool export_hit = use_setup_cache && scratch.export_setup_valid && scratch.export_key_start == s->export_start && scratch.export_key_end == s->export_end && scratch.export_key_limits == s->export_limits && scratch.export_key_n == s->n_export;
    if (!export_hit) {
        build_export_active(scratch.export_active, s->n_export, s->export_start, s->export_end, s->export_limits, c->export_charge_slot_minutes);
        build_window_membership(export_window_optimised, s->n_export, s->export_start, s->export_end, nullptr, s->export_limits, true, c->minutes_now, n_steps);
        scratch.export_setup_valid = use_setup_cache;
        scratch.export_key_start = s->export_start;
        scratch.export_key_end = s->export_end;
        scratch.export_key_limits = s->export_limits;
        scratch.export_key_n = s->n_export;
        scratch.charge_setup_valid = false;
    }
    std::vector<uint8_t> &charge_enabled_now = scratch.charge_enabled_now;
    charge_enabled_now.resize(s->n_charge);
    for (int32_t n = 0; n < s->n_charge; n++) {
        charge_enabled_now[n] = (s->charge_limit[n] > 0.0) ? 1 : 0;
    }
    const bool charge_hit = use_setup_cache && export_hit && scratch.charge_setup_valid && scratch.charge_key_start == s->charge_start && scratch.charge_key_end == s->charge_end && scratch.charge_key_n == s->n_charge && scratch.charge_enabled_key == charge_enabled_now;
    if (charge_hit) {
        for (size_t i = 0; i < scratch.clipped_src.size(); i++) {
            clipped_limit[i] = s->charge_limit[scratch.clipped_src[i]];
        }
    } else {
        clip_intersecting_charge_windows(clipped_start, clipped_end, clipped_limit, scratch.clipped_src, s->n_charge, s->charge_start, s->charge_end, s->charge_limit, scratch.export_active);
        build_window_membership(charge_window_optimised, static_cast<int32_t>(clipped_start.size()), clipped_start.data(), clipped_end.data(), clipped_limit.data(), nullptr, false, c->minutes_now, n_steps);
        scratch.charge_setup_valid = use_setup_cache;
        scratch.charge_key_start = s->charge_start;
        scratch.charge_key_end = s->charge_end;
        scratch.charge_key_n = s->n_charge;
        scratch.charge_enabled_key = charge_enabled_now;
    }

    // The step each export window ends at, for export_end_soc_out - looked up per step rather than
    // scanning the windows inside the hot loop. The first window to end at a step owns the slot; any
    // other ending at the same step copies its value after the loop.
    // Export floors as whole percents per window - floor_export_limits in prediction_batch.py: a target
    // export is raised to min(floor(soc / soc_max * 100), 100) when that is above its own target
    std::vector<int32_t> &export_floor_percent = scratch.export_floor_percent;
    const bool has_export_floor = s->export_floor_soc != nullptr && c->soc_max > 0;
    if (has_export_floor) {
        export_floor_percent.assign(s->n_export, -1);
        for (int32_t i = 0; i < s->n_export; i++) {
            const double floor_soc = s->export_floor_soc[i];
            if (floor_soc >= 0 && s->export_limits[i].mode == PK_EXPORT_MODE_TARGET) {
                const double percent = std::floor(floor_soc / c->soc_max * 100.0);
                export_floor_percent[i] = percent > 100.0 ? 100 : static_cast<int32_t>(percent);
            }
        }
    }

    std::vector<int32_t> &export_end_at_step = scratch.export_end_at_step;
    const bool want_export_end_soc = export_end_soc_out != nullptr;
    if (want_export_end_soc) {
        export_end_at_step.assign(n_steps, -1);
        for (int32_t i = 0; i < s->n_export; i++) {
            export_end_soc_out[i] = -1.0;
            // Only a target export can be floored, so only those are recorded - most windows in a
            // pre-clip plan are idle, and each recorded value costs a round_py
            if (s->export_limits[i].mode != PK_EXPORT_MODE_TARGET) {
                continue;
            }
            const int32_t rel = s->export_end[i] - c->minutes_now;
            if (rel < 0) {
                continue;
            }
            const int32_t k = (rel / 5 * 5) / step;
            if (k < n_steps && export_end_at_step[k] < 0) {
                export_end_at_step[k] = i;
            }
        }
    }

    // The car slots this plan's target exports cancel - prediction.py car_cancel / car_cancel.cancelled_mask(). Read
    // from the scenario's limits as passed in: the export floor never changes a window's mode. With no table or
    // nothing cancelled the run is exactly as without one.
    uint64_t cancel_mask = 0;
    if (c->cancel_count > 0) {
        cancel_mask = c->cancel_forced_mask;
        for (int32_t j = 0; j < c->cancel_count; j++) {
            for (int32_t i = 0; i < s->n_export; i++) {
                if (s->export_limits[i].mode == PK_EXPORT_MODE_TARGET && s->export_start[i] < c->cancel_end[j] && s->export_end[i] > c->cancel_start[j]) {
                    cancel_mask |= uint64_t(1) << j;
                    break;
                }
            }
        }
    }
    const bool car_cancel = cancel_mask != 0;
    // The energy each car would have bought in its cancelled slots so far, which the room left in it caps
    double car_cancelled_kwh[PK_MAX_CARS] = {0};

    // Initial state - prediction.py:435-490
    double soc = c->soc_kw;
    double soc_min = c->soc_max;
    int32_t soc_min_minute = c->minutes_now;
    double export_kwh = c->export_today_now;
    double import_kwh_battery = 0;
    double import_kwh_house = 0;
    double battery_cycle = 0;
    double metric_keep = 0;
    double metric = c->cost_today_sofar;
    double carbon_g = c->carbon_today_sofar;
    double iboost_today_kwh = c->iboost_today;
    bool four_hour_rule = true;
    bool record = true;
    double final_soc = soc;
    double final_metric = metric;
    double final_battery_cycle = battery_cycle;
    double final_metric_keep = metric_keep;
    double final_iboost_kwh = iboost_today_kwh;
    double final_carbon_g = carbon_g;
    double final_import_kwh_battery = import_kwh_battery;
    double final_import_kwh_house = import_kwh_house;
    double final_export_kwh = export_kwh;
    double charge_rate_now = c->charge_rate_now;
    double discharge_rate_now = c->discharge_rate_now;
    const bool car_enable = c->num_cars > 0;
    double car_soc[PK_MAX_CARS] = {0};
    for (int32_t car_n = 0; car_n < c->num_cars; car_n++) {
        car_soc[car_n] = c->car_charging_soc[car_n];
    }
    double car_soc_next[PK_MAX_CARS] = {0};
    int32_t car_soc_next_valid = 0;
    double iboost_next = 0;
    int32_t iboost_running = 0;
    int32_t iboost_running_solar = 0;
    int32_t iboost_running_full = 0;

    // Battery behaviour - prediction.py:501-521
    const double inverter_loss = c->inverter_loss;
    const double inverter_loss_ac = inverter_hybrid ? inverter_loss : 1.0;
    const double inverter_loss_recp = 1.0 / inverter_loss;
    const double inverter_limit = c->inverter_limit * step;
    const double export_limit = c->export_limit * step;
    const double pv_ac_limit = c->pv_ac_limit * step;
    const double site_import_limit = c->site_import_limit * step;
    const double reserve = c->reserve;
    const double soc_max = c->soc_max;
    const int32_t reserve_percent = calc_percent_limit(reserve, soc_max);
    const double battery_loss = c->battery_loss;
    const double battery_loss_discharge = c->battery_loss_discharge;
    const double best_soc_keep_weight = c->best_soc_keep_weight;
    const double best_soc_keep_orig = c->best_soc_keep;
    const double battery_rate_max_charge = c->battery_rate_max_charge;
    const double battery_rate_max_charge_dc = c->battery_rate_max_charge_dc;
    const double battery_rate_max_discharge = c->battery_rate_max_discharge;
    // Powerwall band hold penalty - prediction.py band_hold_loss_factor (#6423)
    const bool band_hold_enable = c->inverter_reserve_full_only_above_80 != 0;
    const double band_hold_round_trip = inverter_loss * inverter_loss * battery_loss * battery_loss_discharge;
    const double band_hold_loss_factor = band_hold_round_trip > 0 ? (1.0 / band_hold_round_trip - 1.0) : 0.0;
    const double battery_rate_max_export = c->battery_rate_max_export;
    const double battery_rate_min = c->battery_rate_min;
    const double inverter_freeze_export_discharge_rate = c->inverter_freeze_export_discharge_rate;
    // PV10 de-rating of the charge rate - prediction.py:587-592. PV90 is the upside case, no de-rate.
    const double battery_rate_max_scaling = is_pv10 ? c->battery_rate_max_scaling10 : c->battery_rate_max_scaling;
    const double battery_rate_max_scaling_discharge = c->battery_rate_max_scaling_discharge;
    const double *pv_step = is_pv10 ? c->pv10 : (is_pv90 ? c->pv90 : c->pv);
    const double *load_step = is_pv10 ? c->load10 : (is_pv90 ? c->load90 : c->load);

    // The SoC percent of the previous step (-1 before the first), the starting point of the next lookup
    int32_t soc_percent_hint = -1;

    // Export energy budget state - prediction.py run_prediction budget block
    const int32_t budget_mode = c->export_budget_mode;
    const double budget_cap = c->export_budget_cap;
    double budget_bucket = budget_mode ? c->export_budget_seed_bucket : 0.0;
    double budget_pv_part = (budget_mode && c->export_budget_seed_pv_share) ? std::min(soc * c->export_budget_seed_pv_share, budget_cap) : 0.0;
    double budget_grid_part = soc - budget_pv_part;
    const double budget_stored_to_ac = battery_loss_discharge * inverter_loss;

    // Simulate each forward step - prediction.py:570-1200
    for (int32_t k = 0; k < n_steps; k++) {
        const int32_t minute = k * step;
        const int32_t minute_absolute = minute + c->minutes_now;
        double reserve_expected = reserve;
        bool band_hold = false;
        bool force_charging = false;
        bool budget_forced = false;

        // Rates - prediction.py:577-580
        double import_rate = c->rate_import[k];
        double dispatch_rate = import_rate;
        bool dispatch_gone = c->io_flag[k] && is_pv10 && minute > 30;
        double dispatch_risk = 0.0;
        // car_cancel.step_reverted(): the step can revert, nothing trusted covers it, and every dispatch covering it is cancelled
        const bool cancel_reverted = car_cancel && c->cancel_revert_rate[k] >= 0 && !c->cancel_trusted[k] && c->cancel_need_mask[k] != 0 && (c->cancel_need_mask[k] & ~cancel_mask) == 0;
        if (cancel_reverted) {
            // Every dispatch here is cancelled, so the half hour is billed at peak, and it is no longer a dispatch that can go away
            import_rate = c->cancel_revert_rate[k];
            dispatch_rate = import_rate;
            dispatch_gone = false;
        }
        if (dispatch_gone && c->io_credit[k] != 0.0) {
            // The car is charging in this run, so a dispatch that goes away is seen within a Predbat cycle: the
            // dispatch is kept, and the house and battery pay PK_RUN_EVERY minutes of each half hour at the
            // worst-case rate - prediction.py dispatch_risk
            dispatch_gone = false;
            dispatch_risk = (std::max(c->rate_max, import_rate) - import_rate) * PK_RUN_EVERY / 30.0;
        }
        if (dispatch_gone) {
            // Worst case the slot goes away: the tariff's highest rate, or the slot's own if an event makes it dearer
            import_rate = std::max(c->rate_max, import_rate);
        }
        const double export_rate = c->rate_export[k];

        // Alert - prediction.py:583
        const double alert_keep = c->alert_keep[k];
        const double alert_keep_max = c->alert_keep_max[k];

        // Four hour rule scaling - prediction.py:589-592
        double keep_minute_scaling = four_hour_rule ? std::min(minute / 240.0, 1.0) * best_soc_keep_weight : best_soc_keep_weight;

        // Alert keep - prediction.py:595-600
        double best_soc_keep = best_soc_keep_orig;
        if (alert_keep > 0) {
            keep_minute_scaling = std::max(keep_minute_scaling, 10.0);
            best_soc_keep = std::max(best_soc_keep, std::min(alert_keep / 100.0 * soc_max, soc_max));
        }

        // Soc max keep is a ceiling rather than a floor (manual_soc_max) - mirrors prediction.py's
        // best_soc_max block right after the alert keep floor. Negative = no ceiling, 0 = empty the
        // battery (a real request, so presence is not encoded as a non-zero value).
        double best_soc_max = -1;
        if (alert_keep_max >= 0) {
            keep_minute_scaling = std::max(keep_minute_scaling, 10.0);
            best_soc_max = std::min(alert_keep_max / 100.0 * soc_max, soc_max);
        }

        // Find charge & discharge windows - prediction.py:602-607
        const int32_t charge_window_n = charge_window_optimised[k];
        const int32_t export_window_n = export_window_optimised[k];
        const bool charge_window_active = charge_window_n >= 0;
        const bool export_window_active = export_window_n >= 0;
        // Read the fields once per step rather than per use; target and power are only meaningful
        // for EXPORT_MODE_TARGET and are ignored by the branches that handle the other two modes.
        const PkExportLimit export_now = export_window_active ? s->export_limits[export_window_n] : PkExportLimit{PK_EXPORT_MODE_IDLE, 0, 1.0};
        const int32_t export_mode_now = export_now.mode;
        int32_t export_target_now = export_now.target;
        if (has_export_floor && export_window_active && export_floor_percent[export_window_n] > export_target_now) {
            export_target_now = export_floor_percent[export_window_n];
        }
        const double export_power_now = export_now.power;

        // Find charge limit - prediction.py:609-620
        double charge_limit_n = 0;
        if (charge_window_active) {
            charge_limit_n = clipped_limit[charge_window_n];
            if (c->set_charge_freeze && (calc_percent_limit(charge_limit_n, soc_max) == reserve_percent)) {
                // Charge freeze via reserve
                charge_limit_n = std::max(soc, reserve);
            }
            if (c->set_reserve_enable && (soc >= charge_limit_n)) {
                reserve_expected = std::max(charge_limit_n, reserve);
                if (band_hold_enable) {
                    const int32_t hold_percent = calc_percent_limit(reserve_expected, soc_max);
                    band_hold = hold_percent > PK_BAND_HOLD_MIN_PERCENT && hold_percent < PK_BAND_HOLD_ROUND_UP_PERCENT;
                }
            }
        }

        // Outside the recording window - prediction.py:622-624
        if (record && minute >= s->end_record) {
            record = false;
        }

        // Save SoC prediction data - prediction.py:627-628. Batched scenarios pass a null buffer
        // (their caller discards the series); the rounded value is still what feeds the SoC range,
        // so the range matches a Python scan over predict_soc exactly.
        // round_py is snprintf+strtod, ~96ns and by far the most expensive thing in this loop, so it
        // is only paid when something actually consumes the value. soc itself is never rounded - the
        // result feeds soc_out and the SoC range and nothing else - so skipping it when a batched
        // scenario wants neither cannot change the simulation.
        const bool in_soc_range = want_soc_range && k >= soc_range_start_step && k <= soc_range_end_step;
        const bool at_export_end = want_export_end_soc && export_end_at_step[k] >= 0;
        if (s->soc_out || in_soc_range || at_export_end) {
            const double soc_rounded = round_py(soc, 3);
            if (s->soc_out) {
                s->soc_out[k] = soc_rounded;
            }
            if (at_export_end) {
                export_end_soc_out[export_end_at_step[k]] = soc_rounded;
            }
            if (in_soc_range) {
                if (soc_rounded < soc_range_min) {
                    soc_range_min = soc_rounded;
                }
                if (soc_rounded > soc_range_max) {
                    soc_range_max = soc_rounded;
                }
            }
        }

        // Get load and pv forecast - prediction.py:657-659
        double pv_now = pv_step[k];
        double load_yesterday = load_step[k];

        // Clip PV for AC-coupled inverters with a PV AC limit - prediction.py:664-668
        if (!inverter_hybrid && pv_ac_limit > 0 && pv_now > pv_ac_limit) {
            pv_now = pv_ac_limit;
        }

        // Modelling reset of charge/discharge rate - prediction.py:670-673
        if (c->set_charge_window || c->set_export_window) {
            charge_rate_now = battery_rate_max_charge;
            discharge_rate_now = battery_rate_max_discharge;
        }

        // Simulate car charging - prediction.py:675-702
        double car_rate_premium = 0;
        double car_amount_premium = 0;
        double car_load_energy_bypass = 0;
        double car_gone_kwh = 0;  // Car energy in a dispatch that has gone away, kept off the battery
        double car_gone_cost = 0; // ...and what it costs at the rate the nominal case pays for it
        if (car_enable) {
            for (int32_t car_n = 0; car_n < c->num_cars; car_n++) {
                const double car_load_now = c->car_load_flat[car_n * n_steps + k];
                if (car_load_now > 0.0) {
                    double car_load_scale = car_load_now * step / 60.0;
                    car_load_scale = car_load_scale * c->car_charging_loss;
                    if (car_cancel) {
                        const int32_t cancel_j = c->cancel_slot_flat[car_n * n_steps + k];
                        if (cancel_j >= 0 && ((cancel_mask >> cancel_j) & 1)) {
                            // Cancelled for an export: the car buys nothing here and keeps its room for later, but the
                            // energy it would have bought - at least its full charge rate, capped by the room left - must be bought back at peak (score only).
                            // A later uncancelled slot may refill that room, so the penalty can double-count: a deliberate conservative bias
                            car_load_scale = std::max(car_load_scale, c->cancel_floor_kw[cancel_j] * step / 60.0 * c->car_charging_loss);
                            car_load_scale = std::max(std::min(car_load_scale, c->car_charging_limit[car_n] - car_soc[car_n] - car_cancelled_kwh[car_n]), 0.0);
                            car_cancelled_kwh[car_n] += car_load_scale;
                            metric_keep += car_load_scale / c->car_charging_loss * c->cancel_penalty_rate;
                            continue;
                        }
                    }
                    car_load_scale = std::max(std::min(car_load_scale, c->car_charging_limit[car_n] - car_soc[car_n]), 0.0);
                    car_soc[car_n] = car_soc[car_n] + car_load_scale;

                    if (dispatch_gone) {
                        // Worst case the dispatch has gone away: the car is still charged at the rate the
                        // nominal case pays, but it no longer holds the battery and the battery cannot
                        // serve it - its energy joins the grid balance after the battery has acted
                        if (c->car_energy_reported_load) {
                            car_gone_kwh += car_load_scale / c->car_charging_loss;
                            car_gone_cost += car_load_scale / c->car_charging_loss * std::max(dispatch_rate, c->car_rate_flat[car_n * n_steps + k]);
                        } else {
                            car_load_energy_bypass += car_load_scale / c->car_charging_loss;
                        }
                        continue;
                    }

                    // Work out the premium rate for car charging
                    car_rate_premium = std::max(car_rate_premium, std::max(0.0, c->car_rate_flat[car_n * n_steps + k] - import_rate));

                    if (c->car_energy_reported_load) {
                        // Each car adds its own energy; car_amount_premium is the running total across cars
                        car_amount_premium += car_load_scale / c->car_charging_loss;
                        load_yesterday += car_load_scale / c->car_charging_loss;
                    } else {
                        car_load_energy_bypass += car_load_scale / c->car_charging_loss;
                    }

                    // Model not allowing the car to charge from the battery - applies regardless of
                    // car_energy_reported_load, which only controls CT-clamp house-load inclusion
                    if ((car_load_scale > 0) && (!c->car_charging_from_battery) && c->set_charge_window) {
                        discharge_rate_now = battery_rate_min; // 0
                    }
                }
            }
        }

        // iBoost - prediction.py:704-760
        bool iboost_rate_okay = true;
        double iboost_amount = 0;
        if (c->iboost_enable) {
            // Boost on energy rates
            if (import_rate > c->iboost_rate_threshold) {
                iboost_rate_okay = false;
            }
            if (export_rate > c->iboost_rate_threshold_export) {
                iboost_rate_okay = false;
            }

            // Boost on gas vs import/export rate
            if (c->iboost_gas && c->has_rate_gas) {
                if (import_rate > c->gas_rate[k]) {
                    iboost_rate_okay = false;
                }
            }
            if (c->iboost_gas_export && c->has_rate_gas) {
                if (export_rate > c->gas_rate[k]) {
                    iboost_rate_okay = false;
                }
            }

            // iBoost based on plan for given rates - prediction.py:731-733
            if (c->has_iboost_plan && (c->iboost_on_export || (export_window_n < 0))) {
                const double iboost_load = c->iboost_plan_load[k] * step / 60.0;
                iboost_amount = std::min({iboost_load, c->iboost_max_power * step, std::max(c->iboost_max_energy - iboost_today_kwh, 0.0)});
            }

            // iBoost based on Predbat charging - prediction.py:735-738
            if (c->iboost_charging && iboost_rate_okay && iboost_today_kwh < c->iboost_max_energy) {
                if (charge_window_active) {
                    iboost_amount = std::min(c->iboost_max_power * step, std::max(c->iboost_max_energy - iboost_today_kwh, 0.0));
                }
            }

            // Freeze discharge on iboost - prediction.py:740-743
            if (iboost_amount > 0 && c->iboost_prevent_discharge && c->set_charge_window) {
                discharge_rate_now = battery_rate_min; // 0
            }

            // iBoost running - prediction.py:745-747
            if (iboost_amount > 0 && minute == 0) {
                iboost_running_full = 1;
            }

            // iBoost load added - prediction.py:749-750
            load_yesterday += iboost_amount;

            // iBoost solar diversion model - prediction.py:752-759
            if (c->iboost_solar && !c->iboost_solar_excess) {
                if (iboost_rate_okay && iboost_today_kwh < c->iboost_max_energy && (pv_now > (c->iboost_min_power * step) && ((soc * 100.0 / soc_max) >= c->iboost_min_soc)) && (c->iboost_on_export || (export_window_n < 0))) {
                    const double iboost_pv_amount = std::min({pv_now, std::max(c->iboost_max_power * step - iboost_amount, 0.0), std::max(c->iboost_max_energy - iboost_today_kwh - iboost_amount, 0.0)});
                    pv_now -= iboost_pv_amount;
                    iboost_amount += iboost_pv_amount;
                    if (iboost_pv_amount > 0 && minute == 0) {
                        iboost_running_solar = 1;
                    }
                }
            }
        }

        // Set discharge during charge - prediction.py:770-775
        if (charge_window_active) {
            if (!c->set_discharge_during_charge) {
                discharge_rate_now = battery_rate_min;
            } else if (c->set_charge_window && soc >= charge_limit_n && (std::fabs(static_cast<double>(calc_percent_limit(soc, soc_max) - calc_percent_limit(charge_limit_n, soc_max))) <= 1.0)) {
                discharge_rate_now = battery_rate_min;
            }
        }

        // Current real charge rate - prediction.py:777-786.
        // Python rounds SoC to 1dp here purely to quantise an lru_cache key, but the rounding moves
        // the percent at bucket edges so it is observable. The precomputed bucket boundaries give
        // the identical percent from a binary search, with no round_py in the loop at all.
        int32_t soc_percent_round1;
        if (soc >= 0.0) {
            // Walks from the previous step's percent (see soc_percent_walk); the first step starts at the
            // percent soc/soc_max suggests, which only has to be near
            if (soc_percent_hint < 0) {
                soc_percent_hint = (soc_max > 0.0 && soc < soc_max * 1.5) ? static_cast<int32_t>(soc * 100.0 / soc_max) : 0;
                soc_percent_hint = std::min(std::max(soc_percent_hint, 0), 100);
            }
            soc_percent_round1 = soc_percent_walk(soc_pct_threshold.data(), soc, soc_percent_hint);
            soc_percent_hint = soc_percent_round1;
        } else {
            soc_percent_round1 = percent_via_round(soc, soc_max);
        }
        // The step's battery ceiling curves, picked for its forecast temperature (rate grid rows)
        const double *charge_row = c->charge_curves + PK_CURVE_WIDTH * static_cast<size_t>(c->charge_curve_row[k]);
        const double *discharge_row = c->discharge_curves + PK_CURVE_WIDTH * static_cast<size_t>(c->discharge_curve_row[k]);
        double charge_rate_now_curve = rate_curve_pct(soc_percent_round1, charge_rate_now, battery_rate_max_charge, charge_row, battery_rate_min) * battery_rate_max_scaling;
        double charge_rate_now_curve_step = charge_rate_now_curve * step;
        double discharge_rate_now_curve = rate_curve_pct(soc_percent_round1, discharge_rate_now, battery_rate_max_discharge, discharge_row, battery_rate_min) * battery_rate_max_scaling_discharge;
        double discharge_rate_now_curve_step = discharge_rate_now_curve * step;

        const double battery_to_min = std::max(soc - reserve_expected, 0.0) * battery_loss_discharge;
        const double battery_to_max = std::max(soc_max - soc, 0.0) * battery_loss;

        // prediction.py:791-793. The floor a target exports down to comes from the target field; the
        // two modes that carry no target keep the floor the packed sentinels used to produce - 99% for
        // a freeze (hold SoC) and 100% for an idle window (disabled, so the floor never binds) - so
        // this stays numerically identical to the packed form for them.
        double discharge_min = reserve;
        if (export_window_active) {
            const double export_floor_percent = export_mode_now == PK_EXPORT_MODE_TARGET ? static_cast<double>(export_target_now) : (export_mode_now == PK_EXPORT_MODE_FREEZE ? 99.0 : 100.0);
            discharge_min = std::max({soc_max * export_floor_percent / 100.0, reserve, c->best_soc_min});
        }

        double battery_draw = 0;
        double pv_dc = 0;
        double pv_ac = 0;

        // BEHAVIOUR CHANGE vs the packed encoding: this asked "< freeze", which no value in
        // (99.0, 100.0) satisfied while the freeze test below asked "== freeze", so such a window did
        // nothing at all (GH#4914). With a mode field that state cannot be represented - a window is
        // a target, a freeze or idle - so the interval is gone rather than preserved. The Python
        // engine already asks the mode here (prediction.py:918), so this also ends a real divergence
        // between the two: the comment claiming bit-parity on this line was already out of date.
        if (!c->set_export_freeze_only && export_window_active && export_mode_now == PK_EXPORT_MODE_TARGET && (soc > discharge_min)) {
            budget_forced = true;
            // Force export - prediction.py:795-902
            double export_rate_adjust = 1.0;
            if (c->set_export_low_power) {
                export_rate_adjust = export_power_now;
            }
            discharge_rate_now = battery_rate_max_export * export_rate_adjust;
            discharge_rate_now_curve = rate_curve_pct(soc_percent_round1, discharge_rate_now, battery_rate_max_export, discharge_row, battery_rate_min) * battery_rate_max_scaling_discharge;
            discharge_rate_now_curve_step = discharge_rate_now_curve * step;

            battery_draw = std::min(discharge_rate_now_curve_step, battery_to_min);
            pv_ac = pv_now * inverter_loss_ac;
            pv_dc = 0;

            // Exceed export limit? - prediction.py:813-855
            double diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp);
            if (diff < 0 && std::fabs(diff) > export_limit) {
                const double over_limit = std::fabs(diff) - export_limit;
                double reduce_by = over_limit;

                if (reduce_by > battery_draw * inverter_loss) {
                    if (c->inverter_can_charge_during_export) {
                        reduce_by = reduce_by - battery_draw * inverter_loss;
                        if (inverter_hybrid) {
                            // Note: Python passes the un-rounded soc for the DC-rate lookup here
                            const double charge_rate_now_curve_dc = rate_curve(soc, battery_rate_max_charge_dc, battery_rate_max_charge_dc, charge_row, soc_max, battery_rate_min) * battery_rate_max_scaling;
                            const double charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step;
                            battery_draw = std::max({-reduce_by * inverter_loss_recp, -battery_to_max, -charge_rate_now_curve_dc_step});
                        } else {
                            battery_draw = std::max({-reduce_by * inverter_loss, -battery_to_max, -charge_rate_now_curve_step});
                        }
                    } else {
                        battery_draw = 0;
                    }
                } else {
                    battery_draw = std::max(battery_draw - reduce_by * inverter_loss_recp, 0.0);
                }

                if (inverter_hybrid && battery_draw < 0) {
                    pv_dc = std::min(std::fabs(battery_draw), pv_now);
                    pv_ac = (pv_now - pv_dc) * inverter_loss_ac;
                }
            }

            // Exceeds inverter limit, scale back discharge - prediction.py:857-889
            double total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid);
            if (inverter_hybrid) {
                const double over_limit = total_inverted - inverter_limit;
                if (total_inverted > inverter_limit) {
                    double reduce_by = over_limit;
                    if (reduce_by > battery_draw) {
                        reduce_by = reduce_by - battery_draw;
                        battery_draw = 0;
                        if (c->inverter_can_charge_during_export) {
                            const double charge_rate_now_curve_dc = rate_curve(soc, battery_rate_max_charge_dc, battery_rate_max_charge_dc, charge_row, soc_max, battery_rate_min) * battery_rate_max_scaling;
                            const double charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step;
                            battery_draw = std::max({-reduce_by, -battery_to_max, -charge_rate_now_curve_dc_step});
                        }
                    } else {
                        battery_draw = battery_draw - reduce_by;
                    }

                    if (battery_draw < 0) {
                        pv_dc = std::min(std::fabs(battery_draw), pv_now);
                    }
                    pv_ac = (pv_now - pv_dc) * inverter_loss_ac;
                }
            } else {
                if (total_inverted > inverter_limit) {
                    const double over_limit = total_inverted - inverter_limit;
                    battery_draw = std::max(battery_draw - over_limit * inverter_loss, 0.0);
                }
            }

            // Once force discharge starts the four hour rule is disabled - prediction.py:901-902
            four_hour_rule = false;
        } else if (charge_window_active && soc < charge_limit_n) {
            // Force charge - prediction.py:903-950
            double battery_rate_max_charge_combined;
            if (inverter_hybrid && (battery_rate_max_charge_dc > battery_rate_max_charge)) {
                const double pv_above = std::max((pv_now / step) - battery_rate_max_charge, 0.0);
                battery_rate_max_charge_combined = battery_rate_max_charge + std::min(battery_rate_max_charge_dc - battery_rate_max_charge, pv_above);
            } else {
                battery_rate_max_charge_combined = battery_rate_max_charge;
            }
            // find_charge_rate with set_charge_low_power off (always the case for scenario runs)
            // reduces to the max rate and its curve value - utils.py:1145,1237-1238
            charge_rate_now = battery_rate_max_charge_combined;
            charge_rate_now_curve = rate_curve_pct(soc_percent_round1, battery_rate_max_charge_combined, battery_rate_max_charge_combined, charge_row, battery_rate_min) * battery_rate_max_scaling;
            charge_rate_now_curve_step = charge_rate_now_curve * step;
            if (site_import_limit > 0) {
                // Site import limit: the battery charges with whatever import is left after the house and car (#5490)
                charge_rate_now_curve_step = std::min(charge_rate_now_curve_step, site_import_charge_max(pv_now, load_yesterday + car_load_energy_bypass + car_gone_kwh, site_import_limit, inverter_loss, inverter_loss_ac, inverter_hybrid, inverter_limit));
                charge_rate_now_curve = charge_rate_now_curve_step / step;
            }

            battery_draw = -std::max({std::min(charge_rate_now_curve_step, std::max(charge_limit_n - soc, pv_now)), 0.0, -battery_to_max});
            force_charging = true;

            if (inverter_hybrid) {
                pv_dc = std::min(std::fabs(battery_draw), pv_now);
            } else {
                pv_dc = 0;
            }
            pv_ac = (pv_now - pv_dc) * inverter_loss_ac;

            // Charge hits limit mid-period, model the potential import - prediction.py:941-950
            if ((charge_limit_n - soc) < charge_rate_now_curve_step) {
                const double pv_compare = pv_dc + pv_ac;
                if (pv_dc >= (charge_limit_n - soc) && (pv_compare < charge_rate_now_curve_step)) {
                    const double charge_time_remains = (charge_limit_n - soc) / charge_rate_now_curve;
                    const double pv_in_period = pv_compare / step * charge_time_remains;
                    const double potential_import = std::min((charge_rate_now_curve * charge_time_remains) - pv_in_period, (charge_limit_n - soc));
                    metric_keep += std::max(potential_import * import_rate, 0.0);
                }
            }
        } else {
            // ECO Mode - prediction.py:951-997
            //
            // Freeze Export is the same inverter mode with charging disabled: execute.py sets the
            // charge rate to 0 (or pauses charging) and otherwise leaves the inverter in
            // Demand/ECO mode, never touching the discharge rate. So it shares this flow with the
            // charge rate zeroed rather than being modelled by a parallel branch - see #4676.
            const bool freeze_export = c->set_export_freeze && export_window_active && !pk_export_is_idle(export_mode_now) && (pk_export_is_freeze(export_mode_now) || c->set_export_freeze_only);

            pv_ac = pv_now * inverter_loss_ac;
            pv_dc = 0;

            const double potential_to_charge = pv_ac;
            double required_for_load = load_yesterday;
            if (required_for_load > potential_to_charge) {
                required_for_load += (required_for_load - potential_to_charge) * inverter_loss_recp - (required_for_load - potential_to_charge);
            }
            const double diff = required_for_load - potential_to_charge;

            if (diff > 0) {
                battery_draw = std::min({diff, discharge_rate_now_curve_step, inverter_limit, battery_to_min});
                if (band_hold) {
                    // What the hold kept the battery from supplying, at the battery's full rate - prediction.py held_back
                    const double held_back = std::min({diff, battery_rate_max_discharge * step, inverter_limit}) - battery_draw;
                    if (held_back > 0) {
                        metric_keep += held_back * inverter_loss * band_hold_loss_factor * import_rate;
                    }
                }
            } else {
                // Freeze Export disables charging, so the battery holds rather than absorbing the
                // surplus - the #4207 recapture below is the only way it charges, and only for the
                // part of the surplus the export limit cannot take.
                const double charge_rate_scale = freeze_export ? 0.0 : 1.0;

                if (inverter_hybrid) {
                    const double charge_rate_now_dc = battery_rate_max_charge_dc;
                    // Note: Python passes the un-rounded soc for the DC-rate lookup here
                    const double charge_rate_now_curve_dc = rate_curve(soc, charge_rate_now_dc, battery_rate_max_charge_dc, charge_row, soc_max, battery_rate_min) * battery_rate_max_scaling;
                    const double charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step * charge_rate_scale;

                    const double virtual_inverter_limit = inverter_limit + pv_now;
                    battery_draw = std::max({diff, -charge_rate_now_curve_dc_step, -virtual_inverter_limit, -battery_to_max});
                } else {
                    battery_draw = std::max({diff, -charge_rate_now_curve_step * charge_rate_scale, -inverter_limit, -battery_to_max});
                }

                if (inverter_hybrid) {
                    pv_dc = std::min(std::fabs(battery_draw), pv_now);
                } else {
                    pv_dc = 0;
                }
                pv_ac = (pv_now - pv_dc) * inverter_loss_ac;
            }

            if (freeze_export) {
                // Genuine PV surplus beyond what load+export_limit can absorb still charges the
                // battery on inverters that implement a real "Feed-in First" mode (#4207) - mirrors
                // the recapture logic in the force export branch above. Inverters that merely
                // disable charging for Freeze Export really do clip the surplus, hence the
                // inverter_support_feedin_first gate.
                if (diff < 0 && std::fabs(diff) > export_limit && c->inverter_can_charge_during_export && c->inverter_support_feedin_first) {
                    const double over_limit = std::fabs(diff) - export_limit;
                    if (inverter_hybrid) {
                        const double charge_rate_now_curve_dc = rate_curve(soc, battery_rate_max_charge_dc, battery_rate_max_charge_dc, charge_row, soc_max, battery_rate_min) * battery_rate_max_scaling;
                        const double charge_rate_now_curve_dc_step = charge_rate_now_curve_dc * step;
                        battery_draw = std::max({-over_limit * inverter_loss_recp, -battery_to_max, -charge_rate_now_curve_dc_step});
                    } else {
                        battery_draw = std::max({-over_limit * inverter_loss, -battery_to_max, -charge_rate_now_curve_step});
                    }

                    if (battery_draw < 0) {
                        pv_dc = std::min(std::fabs(battery_draw), pv_now);
                        pv_ac = (pv_now - pv_dc) * inverter_loss_ac;
                    }
                }

                // Some inverters (observed on AlphaESS) continue a small residual battery
                // discharge during Freeze Export instead of covering house load. Feed the
                // battery-side rate into the normal AC balance so load consumes it first and any
                // surplus may export. Configuring this rate says the inverter leaks only this much
                // rather than covering load, so it replaces the shortfall discharge above.
                if (inverter_freeze_export_discharge_rate > 0 && battery_draw >= 0) {
                    double freeze_draw = std::min(inverter_freeze_export_discharge_rate * step * battery_loss_discharge, battery_to_min);
                    const double freeze_diff = get_diff(freeze_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp);
                    if (freeze_diff < 0 && std::abs(freeze_diff) > export_limit) {
                        freeze_draw = std::max(freeze_draw - (std::abs(freeze_diff) - export_limit) * inverter_loss_recp, 0.0);
                    }
                    battery_draw = freeze_draw;
                }
            }
        }

        // Clamp at inverter limit - prediction.py:999-1049
        if (inverter_hybrid) {
            const double battery_inverted = get_total_inverted(battery_draw, pv_dc, 0, inverter_loss, inverter_hybrid);
            if (battery_inverted > inverter_limit) {
                const double over_limit = battery_inverted - inverter_limit;

                if (battery_draw + pv_dc > 0) {
                    battery_draw = std::max(battery_draw - over_limit, 0.0);
                } else {
                    battery_draw = std::min(battery_draw + over_limit * inverter_loss, 0.0);
                }

                if (battery_draw < 0) {
                    pv_dc = std::min(std::fabs(battery_draw), pv_now);
                    pv_ac = (pv_now - pv_dc) * inverter_loss_ac;
                }
            }

            // Clip battery discharge back - prediction.py:1015-1031
            double total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid);
            if (total_inverted > inverter_limit && (battery_draw + pv_dc) > 0) {
                double over_limit = total_inverted - inverter_limit;
                if (battery_draw + pv_dc > 0) {
                    battery_draw = std::max(battery_draw - over_limit, 0.0);
                }

                if (battery_draw == 0) {
                    total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid);
                    over_limit = 0;
                    if (total_inverted > inverter_limit) {
                        over_limit = total_inverted - inverter_limit;
                    }
                    battery_draw = std::max({-over_limit * inverter_loss, -charge_rate_now_curve_step, -battery_to_max, -pv_ac});
                }

                if (battery_draw < 0) {
                    pv_dc = std::min(std::fabs(battery_draw), pv_now);
                    pv_ac = (pv_now - pv_dc) * inverter_loss_ac;
                }
            }

            // Clip solar - prediction.py:1033-1041
            total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid);
            if (total_inverted > inverter_limit) {
                const double over_limit = total_inverted - inverter_limit;
                pv_ac = std::max(pv_ac - over_limit * inverter_loss, 0.0);
            }
        } else {
            const double total_inverted = get_total_inverted(battery_draw, pv_dc, pv_ac, inverter_loss, inverter_hybrid);
            if (total_inverted > inverter_limit) {
                const double over_limit = total_inverted - inverter_limit;
                if (battery_draw > 0) {
                    battery_draw = std::max(battery_draw - over_limit, 0.0);
                } else {
                    battery_draw = std::min(battery_draw + over_limit * inverter_loss, 0.0);
                }
            }
        }

        // Export limit, clip PV output - prediction.py:1051-1058
        double diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp);
        if (diff < 0 && std::fabs(diff) > export_limit) {
            const double over_limit = std::fabs(diff) - export_limit;
            pv_ac = std::max(pv_ac - over_limit, 0.0);
        }

        // Export energy budget - cap forced battery export (prediction.py)
        double budget_house_frac = 1.0;
        if (budget_mode && battery_draw > 0) {
            double battery_ac = battery_draw * inverter_loss;
            const double house_from_battery_ac = pk_export_budget_house_from_battery(budget_mode, battery_ac, load_yesterday, pv_ac);
            const double battery_export_ac = battery_ac - house_from_battery_ac;
            if (budget_forced && battery_export_ac > 0) {
                const double allowed = pk_export_budget_allowed(budget_mode, budget_bucket, budget_pv_part, budget_grid_part, pv_now, std::max(pv_ac - load_yesterday, 0.0), house_from_battery_ac, budget_stored_to_ac);
                if (battery_export_ac > allowed) {
                    battery_draw -= (battery_export_ac - allowed) / inverter_loss;
                    battery_ac = battery_draw * inverter_loss;
                    // The iBoost solar excess below must only see the export left after the cap
                    diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp);
                }
            }
            budget_house_frac = battery_ac > 0 ? house_from_battery_ac / battery_ac : 1.0;
        }
        const double budget_soc_before = soc;

        // Adjust battery soc - prediction.py:1060-1064
        if (battery_draw > 0) {
            soc = std::max(soc - battery_draw / battery_loss_discharge, reserve_expected);
        } else {
            // Bird in hand: score only credit for what a charge window stores in a confirmed dispatch run - prediction.py
            // A reverted step's dispatch is cancelled, so there is no confirmed run to bank
            if (force_charging && c->io_credit[k] != 0.0 && !cancel_reverted) {
                metric_keep -= std::min(-battery_draw * battery_loss, soc_max - soc) * c->io_credit[k];
            }
            soc = std::min(soc - battery_draw * battery_loss, soc_max);
        }

        // iBoost final count - prediction.py:1066-1092
        if (c->iboost_enable) {
            // iBoost solar excess diversion model - prediction.py:1068-1078 (uses the pre-clip diff)
            if (c->iboost_solar && c->iboost_solar_excess) {
                double excess = 0;
                if (diff < 0) {
                    excess = -diff;
                }
                if (iboost_rate_okay && iboost_today_kwh < c->iboost_max_energy && (excess > (c->iboost_min_power * step) && ((soc * 100.0 / soc_max) >= c->iboost_min_soc)) && (c->iboost_on_export || (export_window_n < 0))) {
                    const double iboost_pv_amount = std::min({excess, std::max(c->iboost_max_power * step - iboost_amount, 0.0), std::max(c->iboost_max_energy - iboost_today_kwh - iboost_amount, 0.0)});
                    load_yesterday += iboost_pv_amount;
                    iboost_amount += iboost_pv_amount;
                    if (iboost_pv_amount > 0 && minute == 0) {
                        iboost_running_solar = 1;
                    }
                }
            }

            // Cumulative iBoost energy - prediction.py:1080-1081
            iboost_today_kwh += iboost_amount;

            // Model iboost reset - prediction.py:1083-1085
            if ((minute_absolute % (24 * 60)) == ((24 * 60) - step)) {
                iboost_today_kwh = 0;
            }

            // Save iBoost next prediction - prediction.py:1087-1092
            if (minute == 0) {
                const double scaled_boost = (iboost_amount / step) * PK_RUN_EVERY;
                iboost_next = round_py(c->iboost_today + scaled_boost, 6);
                if (iboost_next > c->iboost_today) {
                    iboost_running = 1;
                }
            }
        }

        // Count battery cycles - prediction.py:1094-1095
        battery_cycle = battery_cycle + std::fabs(battery_draw);

        // Work out left over energy after battery adjustment - prediction.py:1097-1098
        diff = get_diff(battery_draw, pv_dc, pv_ac, load_yesterday, inverter_loss, inverter_loss_recp);
        if (car_gone_kwh != 0) {
            // The car in a dispatch that has gone away is met by the grid (or PV surplus), never the battery
            diff += car_gone_kwh;
        }

        if (budget_mode) {
            double budget_export = 0.0;
            if (diff < 0) {
                budget_export = !c->car_energy_reported_load ? std::max(0.0, -diff - car_load_energy_bypass) : -diff;
            }
            pk_export_budget_update(budget_mode, budget_bucket, budget_pv_part, budget_grid_part, budget_soc_before, soc, std::max(-battery_draw, 0.0), pv_now, budget_house_frac, budget_export, budget_cap);
        }

        // Metric keep - prediction.py:1100-1102
        if (best_soc_keep > 0 && soc <= best_soc_keep) {
            // A manual or alert floor still costs something to miss at a free or negative rate (#5162)
            const double keep_rate = (alert_keep > 0) ? std::max(import_rate, PK_KEEP_TARGET_MIN_RATE) : import_rate;
            metric_keep += (best_soc_keep - soc) * keep_rate * keep_minute_scaling * step / 60.0;
        }

        // Metric keep max - pretend the excess above the ceiling should have been exported instead
        // of held - mirrors prediction.py's best_soc_max block right after the floor.
        if (best_soc_max >= 0 && soc >= best_soc_max) {
            // Likewise a ceiling still costs something to break at a free or negative export rate (#5162)
            metric_keep += (soc - best_soc_max) * std::max(export_rate, PK_KEEP_TARGET_MIN_RATE) * keep_minute_scaling * step / 60.0;
        }

        // Import/export accounting - prediction.py:1104-1143
        if (diff > 0) {
            // Import
            if (c->carbon_enable) {
                carbon_g += diff * c->carbon[k];
            }
            if (charge_window_active) {
                import_kwh_battery += diff;
            } else {
                import_kwh_house += diff;
            }
            // Premium for car charging capped at the actual grid import - prediction.py:1119-1122
            car_amount_premium = std::min(diff, car_amount_premium);
            metric += import_rate * diff + car_rate_premium * car_amount_premium;
            if (dispatch_risk != 0.0) {
                // Not on the car's share: the car stops with its dispatch
                metric += dispatch_risk * (diff - car_amount_premium);
            }
            if (car_gone_kwh != 0) {
                // The car's share of the import is paid at its own rate, not the worst-case rate
                metric -= std::min(diff, car_gone_kwh) * (import_rate - car_gone_cost / car_gone_kwh);
            }
        } else {
            // Export
            const double energy = -diff;
            export_kwh += energy;
            if (c->carbon_enable) {
                carbon_g -= energy * c->carbon[k];
            }
            if (!c->car_energy_reported_load) {
                // Export can end up in a car outside the CT clamp, value that amount at 0 - prediction.py:1131-1135
                metric -= export_rate * std::max(0.0, energy - car_load_energy_bypass);
            } else {
                metric -= export_rate * energy;
            }
        }

        // Record final soc & metric - prediction.py:1145-1186
        if (record) {
            final_soc = soc;

            if (car_enable) {
                for (int32_t car_n = 0; car_n < c->num_cars; car_n++) {
                    if (minute == 0) {
                        // Next car SoC - prediction.py:1155-1157
                        car_soc_next[car_n] = round_py(car_soc[car_n], 3);
                        car_soc_next_valid = 1;
                    }
                }
            }

            final_metric = metric;
            final_battery_cycle = battery_cycle;
            final_metric_keep = metric_keep;
            final_iboost_kwh += iboost_amount;
            final_carbon_g = carbon_g;
            final_import_kwh_battery = import_kwh_battery;
            final_import_kwh_house = import_kwh_house;
            final_export_kwh = export_kwh;

            // Record soc min - prediction.py:1183-1186
            if (soc < soc_min) {
                soc_min_minute = minute_absolute;
            }
            soc_min = std::min(soc_min, soc);
        }
    }

    // Returned rounded to 4dp (see round4_fast and ABI 11), so the Python side copies them as they are
    out->final_metric = round4_fast(final_metric);
    out->import_kwh_battery = round4_fast(final_import_kwh_battery);
    out->import_kwh_house = round4_fast(final_import_kwh_house);
    out->export_kwh = round4_fast(final_export_kwh);
    out->soc_min = round4_fast(soc_min);
    out->final_soc = round4_fast(final_soc);
    out->battery_cycle = round4_fast(final_battery_cycle);
    out->metric_keep = round4_fast(final_metric_keep);
    out->final_iboost = round4_fast(final_iboost_kwh);
    out->final_carbon_g = round4_fast(final_carbon_g);
    for (int32_t car_n = 0; car_n < PK_MAX_CARS; car_n++) {
        out->car_soc_next[car_n] = car_soc_next[car_n];
    }
    out->iboost_next = iboost_next;
    out->soc_min_minute = soc_min_minute;
    out->car_soc_next_valid = car_soc_next_valid;
    out->iboost_running = iboost_running;
    out->iboost_running_solar = iboost_running_solar;
    out->iboost_running_full = iboost_running_full;
    if (soc_range_min_out) {
        if (want_soc_range) {
            // Mirrors the two clamping lines that follow the scan in
            // thread_run_prediction_charge_min_max, so an empty range collapses to a single value
            // rather than leaving min above max
            const double clamped_max = soc_range_max > soc_range_min ? soc_range_max : soc_range_min;
            const double clamped_min = soc_range_min < clamped_max ? soc_range_min : clamped_max;
            *soc_range_min_out = clamped_min;
            *soc_range_max_out = clamped_max;
        } else {
            // No range asked for. Python's all_n path skips the scan AND the clamping, returning
            // (soc_max, 0) untouched, so clamping here would hand back (soc_max, soc_max) instead.
            *soc_range_min_out = c->soc_max;
            *soc_range_max_out = 0.0;
        }
    }
    if (want_export_end_soc) {
        for (int32_t i = 0; i < s->n_export; i++) {
            if (s->export_limits[i].mode != PK_EXPORT_MODE_TARGET) {
                continue;
            }
            const int32_t rel = s->export_end[i] - c->minutes_now;
            if (rel < 0) {
                continue;
            }
            const int32_t k = (rel / 5 * 5) / step;
            if (k < n_steps && export_end_at_step[k] >= 0 && export_end_at_step[k] != i) {
                export_end_soc_out[i] = export_end_soc_out[export_end_at_step[k]];
            }
        }
    }
    return 0;
}

// Run one scenario. Kept with its original signature and struct so a binary built before the batch
// entry point existed still satisfies the loader and every single-scenario caller.
int32_t pk_run(int64_t handle, const PkScenario *s, PkResult *out)
{
    const ContextStore *c = lookup_context(handle);
    if (!c) {
        return 1;
    }
    return pk_run_one(c, s, out, -1, -1, nullptr, nullptr, nullptr, thread_scratch(), 0);  // c is the store
}

// Run n_jobs scenarios against one context in a single call.
//
// The point is to pay the Python/C boundary and the context lookup once for a whole fan-out of
// scenarios instead of once each: the per-call Python around pk_run measured ~31us against ~55us of
// simulation, and neither Python threads nor a process pool can recover it (the GIL serialises the
// former, pickling the latter).
//
// Per-job failures are reported in that job's status field rather than aborting the batch, so one
// malformed scenario cannot discard the rest of the fan-out.
// Simulate one batched scenario into its result slot. Split out so the serial and threaded paths
// below share exactly one copy of the marshalling.
static void run_batch_job(const ContextStore *c, const PkBatchJob &job, PkBatchResult &out, PkScratch &scratch, uint64_t epoch)
{
    PkScenario scenario;
    scenario.charge_limit = job.charge_limit;
    scenario.charge_start = job.charge_start;
    scenario.charge_end = job.charge_end;
    scenario.export_limits = job.export_limits;
    scenario.export_start = job.export_start;
    scenario.export_end = job.export_end;
    scenario.soc_out = job.soc_out;
    scenario.export_floor_soc = job.export_floor_soc;
    scenario.n_charge = job.n_charge;
    scenario.n_export = job.n_export;
    scenario.pv_scenario = job.pv_scenario;
    scenario.end_record = job.end_record;
    scenario.step = job.step;
    out.soc_range_min = 0.0;
    out.soc_range_max = 0.0;
    out.pad = 0;
    out.status = pk_run_one(c, &scenario, &out.result, job.soc_range_start_step, job.soc_range_end_step, &out.soc_range_min, &out.soc_range_max, job.export_end_soc_out, scratch, epoch);
}


// A pool of worker threads that outlives every batch and every context.
//
// pk_run_batch used to build and join a fresh std::vector<std::thread> per call. Measured over one
// benchmark plan that was 201,545 thread creations costing 1.5s - against 3.1s of simulation, so the
// creation cost was cancelling most of what the parallelism won and threading measured 1.6% overall.
// Parking workers on a condition variable replaces each creation with a wake.
//
// Workers park until `generation` changes, then take lane `index` of a stride partition. The calling
// thread takes lane 0 itself, so a six-job batch wakes five workers rather than six and the caller
// does useful work instead of blocking. Nobody holds the mutex while simulating; run_batch_job only
// reads the shared const context and writes its own result slot, which is what made the previous
// per-call threading safe and is unchanged here.
class PkThreadPool {
  public:
    // Start workers until at least `want` exist. Grows, never shrinks. Returns how many there are.
    int32_t reserve_workers(int32_t want)
    {
        std::lock_guard<std::mutex> lock(mutex);
        while (static_cast<int32_t>(workers.size()) < want) {
            const int32_t lane = static_cast<int32_t>(workers.size()) + 1;  // lane 0 is the caller
            std::unique_ptr<Worker> worker(new Worker());
            try {
                worker->thread = std::thread(&PkThreadPool::worker_loop, this, lane, worker.get());
            } catch (const std::system_error &) {
                // Out of thread resources - keep what we have and let the caller use fewer lanes.
                break;
            }
            workers.push_back(std::move(worker));
            g_worker_threads_started.fetch_add(1, std::memory_order_relaxed);
        }
        return static_cast<int32_t>(workers.size());
    }

    // Run jobs[0..n_jobs) across `use` lanes, the calling thread taking lane 0. `use` must be at
    // least 1 and no more than worker_count() + 1.
    void run(const ContextStore *c, const PkBatchJob *jobs, int32_t n_jobs, PkBatchResult *results, int32_t use, uint64_t epoch)
    {
        {
            std::lock_guard<std::mutex> lock(mutex);
            cur_ctx = c;
            cur_jobs = jobs;
            cur_results = results;
            cur_n_jobs = n_jobs;
            cur_use = use;
            cur_epoch = epoch;
            outstanding = use - 1;
            // Each worker has its own flag and its own condition variable, so exactly the lanes this
            // batch needs are woken. Broadcasting instead would wake every worker in the pool - with
            // a median batch of six jobs against sixteen workers that was ~250,000 wakeups per plan
            // spent entirely on threads that immediately went back to sleep.
            for (int32_t lane = 1; lane < use; lane++) {
                workers[lane - 1]->has_work = true;
            }
        }
        for (int32_t lane = 1; lane < use; lane++) {
            workers[lane - 1]->ready.notify_one();
        }

        PkScratch &scratch = thread_scratch();
        for (int32_t i = 0; i < n_jobs; i += use) {
            run_batch_job(c, jobs[i], results[i], scratch, epoch);
        }

        std::unique_lock<std::mutex> lock(mutex);
        work_done.wait(lock, [this] { return outstanding == 0; });
    }

  private:
    // One parked worker. The flag is written under the pool mutex before its condition variable is
    // signalled, so a wake cannot be lost even if the worker has not re-parked yet.
    struct Worker {
        std::condition_variable ready;
        bool has_work = false;
        std::thread thread;
    };

    void worker_loop(int32_t lane, Worker *self)
    {
        std::unique_lock<std::mutex> lock(mutex);
        for (;;) {
            self->ready.wait(lock, [self] { return self->has_work; });
            self->has_work = false;
            const ContextStore *c = cur_ctx;
            const PkBatchJob *jobs = cur_jobs;
            PkBatchResult *results = cur_results;
            const int32_t n_jobs = cur_n_jobs;
            const int32_t use = cur_use;
            const uint64_t epoch = cur_epoch;
            lock.unlock();

            PkScratch &scratch = thread_scratch();
            for (int32_t i = lane; i < n_jobs; i += use) {
                run_batch_job(c, jobs[i], results[i], scratch, epoch);
            }

            lock.lock();
            if (--outstanding == 0) {
                work_done.notify_one();
            }
        }
    }

    std::mutex mutex;
    std::condition_variable work_done;  // the caller waits here
    const ContextStore *cur_ctx = nullptr;
    const PkBatchJob *cur_jobs = nullptr;
    PkBatchResult *cur_results = nullptr;
    int32_t cur_n_jobs = 0;
    int32_t cur_use = 1;
    uint64_t cur_epoch = 0;
    int32_t outstanding = 0;
    std::vector<std::unique_ptr<Worker>> workers;
};

// The pool is created on first threaded use and deliberately never destroyed: a static destructor
// running while CPython tears the process down risks a deadlock for no benefit, and the OS reclaims
// the threads at exit.
std::atomic<PkThreadPool *> g_pool{nullptr};
std::mutex g_pool_create_mutex;
// Held for a whole batch. Python can enter pk_run_batch from two threads at once because ctypes
// releases the GIL, and one shared pool cannot serve two batches concurrently - its published job
// state would race. Nothing in predbat does this today; serialising is the safe answer if it ever does.
std::mutex g_dispatch_mutex;

#if defined(__unix__) || defined(__APPLE__)
// Threads do not survive fork(), so a child would inherit a pool whose workers do not exist and hang
// waiting for them. The prepare/parent pair keep the dispatch mutex consistent across the fork, and
// the child drops the pool so its next batch builds a fresh one. Nothing here allocates or takes a
// new lock, which is what the child handler is allowed to do; the dead pool leaks in the child.
void pk_atfork_prepare()
{
    g_dispatch_mutex.lock();
}

void pk_atfork_parent()
{
    g_dispatch_mutex.unlock();
}

void pk_atfork_child()
{
    g_dispatch_mutex.unlock();
    g_pool.store(nullptr, std::memory_order_relaxed);
}
#endif

// Fetch the pool, creating it on first use.
static PkThreadPool *pool_singleton()
{
    PkThreadPool *pool = g_pool.load(std::memory_order_acquire);
    if (pool) {
        return pool;
    }
    std::lock_guard<std::mutex> lock(g_pool_create_mutex);
    pool = g_pool.load(std::memory_order_relaxed);
    if (!pool) {
#if defined(__unix__) || defined(__APPLE__)
        static std::once_flag atfork_once;
        std::call_once(atfork_once, [] { pthread_atfork(pk_atfork_prepare, pk_atfork_parent, pk_atfork_child); });
#endif
        pool = new PkThreadPool();
        g_pool.store(pool, std::memory_order_release);
    }
    return pool;
}

// Run n_jobs scenarios against one context in a single call.
//
// The context lookup and the Python/C boundary are paid once for a whole fan-out rather than once
// per scenario, but the real point is n_threads: 19209 separate ctypes calls cannot be parallelised
// usefully from Python (the GIL serialises threads, and a process pool pays pickling), whereas one
// batch can split the work across cores with no GIL involved at all.
//
// n_threads <= 1 runs serially. Per-job failures land in that job's status field rather than
// aborting the batch, so one malformed scenario cannot discard the rest of the fan-out.
// Run one phase of a batch. Scenarios within a phase are independent - each reads the shared const
// context and writes only its own result slot - so they are split across threads by stride.
static void run_batch_phase(const ContextStore *c, const PkBatchJob *jobs, int32_t n_jobs, PkBatchResult *results, int32_t n_threads, uint64_t epoch)
{
    if (n_jobs <= 0) {
        return;
    }
    if (n_threads > 1 && n_jobs > 1) {
        std::lock_guard<std::mutex> dispatch(g_dispatch_mutex);
        int32_t use = n_threads < n_jobs ? n_threads : n_jobs;
        PkThreadPool *pool = pool_singleton();
        // Clamp to the lanes that actually exist: reserve_workers stops early if the system refuses a
        // thread, and a batch must never wait on a worker that was never started.
        const int32_t lanes = pool->reserve_workers(use - 1) + 1;
        if (use > lanes) {
            use = lanes;
        }
        if (use > 1) {
            pool->run(c, jobs, n_jobs, results, use, epoch);
            return;
        }
        // No workers available - fall through and run the phase inline.
    }
    for (int32_t i = 0; i < n_jobs; i++) {
        run_batch_job(c, jobs[i], results[i], thread_scratch(), epoch);
    }
}

int32_t pk_run_batch(int64_t handle, const PkBatchJob *jobs, int32_t n_jobs, PkBatchResult *results, int32_t n_threads)
{
    const ContextStore *c = lookup_context(handle);
    if (!c) {
        return 1;
    }
    if (!jobs || !results || n_jobs < 0) {
        return 2;
    }
    // Phase 0 jobs run before phase 1 jobs, so a phase 1 job can be floored from a phase 0 twin's
    // export_end_soc_out. The jobs must be ordered by phase; anything else is refused.
    int32_t split = n_jobs;
    for (int32_t i = 0; i < n_jobs; i++) {
        if (jobs[i].phase != 0 && jobs[i].phase != 1) {
            return 3;
        }
        if (jobs[i].phase == 1 && split == n_jobs) {
            split = i;
        } else if (jobs[i].phase == 0 && split != n_jobs) {
            return 3;
        }
    }
    // One epoch per call: a job buffer's address names its contents only for as long as this call lasts, so
    // the window setup a thread carries between jobs (pk_run_one) is never carried into another call
    const uint64_t epoch = g_batch_epoch.fetch_add(1, std::memory_order_relaxed) + 1;
    run_batch_phase(c, jobs, split, results, n_threads, epoch);
    run_batch_phase(c, jobs + split, n_jobs - split, results + split, n_threads, epoch);
    return 0;
}


// Test hook: how many PkScratch instances have been constructed since the library was loaded.
//
// The scratch buffers are the only heap allocation a simulation makes, and the kernel's whole
// batching win rests on not paying them per call - so the suite asserts this counter stops growing
// with the number of batches rather than trusting the code to be reusing them.
int64_t pk_scratch_construct_count(void)
{
    return g_scratch_constructions.load(std::memory_order_relaxed);
}


// Test hook: how many worker threads have been started since the library was loaded.
//
// Batches used to build and join a fresh set of threads on every call. The suite asserts this count
// stops growing once the pool is warm, because a thread creation costs several microseconds against
// a median batch of six jobs - it was cancelling the parallelism it was there to provide.
int64_t pk_worker_thread_count(void)
{
    return g_worker_threads_started.load(std::memory_order_relaxed);
}


// Test hook: sweep SoC densely and confirm the precomputed bucket boundaries give exactly the same
// percent as the round_py path they replace. Returns the number of disagreements (0 = equivalent).
int32_t pk_verify_soc_percent_table(double soc_max, int32_t samples)
{
    std::vector<double> table;
    build_soc_percent_thresholds(table, soc_max);
    int32_t bad = 0;
    const double hi = soc_max * 1.2 + 0.5;
    for (int32_t i = 0; i <= samples; i++) {
        const double soc = hi * static_cast<double>(i) / static_cast<double>(samples);
        const int32_t want = percent_via_round(soc, soc_max);
        const int32_t got = static_cast<int32_t>(std::upper_bound(table.begin() + 1, table.end(), soc) - (table.begin() + 1));
        if (want != got) {
            bad++;
        }
    }
    // Also probe either side of every boundary, where a disagreement would actually hide
    for (int32_t p = 1; p <= 100; p++) {
        const double edge = table[p];
        if (!std::isfinite(edge)) {
            continue;
        }
        for (int32_t d = -2; d <= 2; d++) {
            double probe = edge;
            for (int32_t n = 0; n < std::abs(d); n++) {
                probe = d < 0 ? std::nextafter(probe, -1.0) : std::nextafter(probe, 1e18);
            }
            if (probe < 0) {
                continue;
            }
            const int32_t want = percent_via_round(probe, soc_max);
            const int32_t got = static_cast<int32_t>(std::upper_bound(table.begin() + 1, table.end(), probe) - (table.begin() + 1));
            if (want != got) {
                bad++;
            }
        }
    }
    return bad;
}

// Test hook: confirm soc_percent_walk gives exactly std::upper_bound's answer from every starting hint, over
// a dense SoC sweep, either side of every bucket boundary, and random jumps between consecutive lookups.
// Returns the number of disagreements (0 = identical).
int32_t pk_verify_soc_percent_walk(double soc_max, int32_t samples, uint64_t seed)
{
    std::vector<double> table;
    build_soc_percent_thresholds(table, soc_max);
    uint64_t state = seed ? seed : 0x9E3779B97F4A7C15ull;
    auto next = [&state]() {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        return state;
    };
    int32_t bad = 0;
    auto check = [&](double soc, int32_t hint) {
        const int32_t want = static_cast<int32_t>(std::upper_bound(table.begin() + 1, table.end(), soc) - (table.begin() + 1));
        if (soc_percent_walk(table.data(), soc, hint) != want) {
            bad++;
        }
    };
    const double hi = soc_max * 1.2 + 0.5;
    int32_t previous = 0;
    for (int32_t i = 0; i <= samples; i++) {
        const double soc = hi * static_cast<double>(i) / static_cast<double>(samples);
        check(soc, 0);
        check(soc, 100);
        check(soc, static_cast<int32_t>(next() % 101));
        check(soc, previous);
        previous = static_cast<int32_t>(std::upper_bound(table.begin() + 1, table.end(), soc) - (table.begin() + 1));
    }
    for (int32_t p = 1; p <= 100; p++) {
        const double edge = table[p];
        if (!std::isfinite(edge)) {
            continue;
        }
        double below = edge;
        double above = edge;
        for (int32_t d = 0; d < 3; d++) {
            below = std::nextafter(below, -1.0);
            above = std::nextafter(above, 1e18);
            for (int32_t hint = 0; hint <= 100; hint += 25) {
                check(edge, hint);
                if (below >= 0.0) {
                    check(below, hint);
                }
                check(above, hint);
            }
        }
    }
    check(0.0, 0);
    check(0.0, 100);
    check(1e300, 0);
    check(1e300, 100);
    check(std::numeric_limits<double>::infinity(), 50);
    return bad;
}

// Test hook: confirm a context's SoC percent table - copied from the soc_max memo - is exactly what
// a fresh build for that context's soc_max gives. Returns the number of differing entries, -1 for an
// unknown handle (0 = identical).
int32_t pk_verify_context_soc_table(int64_t handle)
{
    const ContextStore *store = lookup_context(handle);
    if (!store) {
        return -1;
    }
    std::vector<double> fresh;
    build_soc_percent_thresholds(fresh, store->ctx.soc_max);
    if (fresh.size() != store->soc_percent_threshold.size()) {
        return static_cast<int32_t>(fresh.size() + store->soc_percent_threshold.size());
    }
    int32_t bad = 0;
    for (size_t i = 0; i < fresh.size(); i++) {
        if (std::memcmp(&fresh[i], &store->soc_percent_threshold[i], sizeof(double)) != 0) {
            bad++;
        }
    }
    return bad;
}

// Test hook: compare round_py's arithmetic path with the snprintf+strtod original, bit for bit,
// over random values of every magnitude the kernel rounds, values a few representable steps either side of every
// decimal tie, exact binary ties (odd multiples of 1/16 and 1/2048) and signed zeros, for ndigits 0-6.
// Returns the number of disagreements (0 = identical).
int32_t pk_verify_round_py(int32_t samples, uint64_t seed)
{
    uint64_t state = seed ? seed : 0x9E3779B97F4A7C15ull;
    auto next = [&state]() {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        return state;
    };
    auto same = [](double a, double b) { return std::memcmp(&a, &b, sizeof(double)) == 0; };
    int32_t bad = 0;
    auto check = [&](double v, int nd) {
        if (!same(round_py(v, nd), round_py_slow(v, nd))) {
            bad++;
        }
    };
    static const double scales[] = {1e-6, 1e-3, 0.1, 1.0, 10.0, 100.0, 1000.0, 1e5};
    for (int32_t i = 0; i < samples; i++) {
        const int nd = static_cast<int>(next() % 7);
        const double unit = static_cast<double>(next() >> 11) / 9007199254740992.0;
        const double scale = scales[next() % 8];
        double v = unit * scale;
        if (next() & 1) {
            v = -v;
        }
        check(v, nd);
        // A few representable steps either side of the nearest decimal tie at this precision
        const double p = std::pow(10.0, nd);
        const double tie = (std::floor(v * p) + 0.5) / p;
        double probe = tie;
        for (int32_t d = 0; d < 4; d++) {
            check(probe, nd);
            probe = std::nextafter(probe, 1e300);
        }
        probe = tie;
        for (int32_t d = 0; d < 4; d++) {
            probe = std::nextafter(probe, -1e300);
            check(probe, nd);
        }
    }
    for (int32_t m = -4001; m <= 4001; m += 2) {
        for (int nd = 0; nd <= 6; nd++) {
            check(m / 16.0, nd);
            check(m / 2048.0, nd);
        }
    }
    for (int nd = 0; nd <= 6; nd++) {
        check(0.0, nd);
        check(-0.0, nd);
        check(-1e-12, nd);
        check(1e-12, nd);
        check(2e9, nd);
        check(-2e9, nd);
    }
    return bad;
}

} // extern "C"
