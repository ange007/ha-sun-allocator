"""Constants for the Sun Allocator integration."""

import json as _json
import os as _os

DOMAIN = "sun_allocator"

def _read_version() -> str:
    try:
        _path = _os.path.join(_os.path.dirname(__file__), "manifest.json")
        with open(_path, encoding="utf-8") as _f:
            return _json.load(_f).get("version", "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"

VERSION = _read_version()

# Service constants
SERVICE_SET_RELAY_MODE = "set_relay_mode"
SERVICE_SET_RELAY_POWER = "set_relay_power"

# Relay modes
RELAY_MODE_OFF = "Off"
RELAY_MODE_ON = "On"
RELAY_MODE_PROPORTIONAL = "Proportional"

# --- Configuration Keys ---
# These constants are used as keys in configuration dictionaries.

# Solar panel configuration keys
# CONF_PV_POWER, CONF_PV_VOLTAGE, CONF_PANEL_* live inside each mppt_inputs[i] dict
# (post-migration). They remain top-level only on un-migrated entries; migration
# wraps them into mppt_inputs:[{...}].
CONF_MPPT_INPUTS = "mppt_inputs"
CONF_MPPT_COUNT = "mppt_count"
MPPT_MAX_COUNT = 4
CONF_PV_POWER = "pv_power"
CONF_PV_VOLTAGE = "pv_voltage"
CONF_CONSUMPTION = "consumption"
CONF_BATTERY_POWER = "battery_power"
CONF_BATTERY_POWER_REVERSED = "battery_power_reversed"
CONF_PANEL_VMP = "vmp"
CONF_PANEL_IMP = "imp"
CONF_PANEL_VOC = "voc"
CONF_PANEL_ISC = "isc"
CONF_PANEL_COUNT = "panel_count"
CONF_PANEL_CONFIGURATION = "panel_configuration"

# Device configuration keys
CONF_DEVICES = "devices"
CONF_DEVICE_ID = "device_id"
CONF_DEVICE_NAME = "device_name"
CONF_DEVICE_ENTITY = "device_entity"
CONF_ESPHOME_MODE_SELECT_ENTITY = "esphome_mode_select_entity"
CONF_DEVICE_ENTITY_FRIENDLY_NAME = "device_entity_friendly_name"
CONF_AUTO_CONTROL_ENABLED = "auto_control_enabled"
CONF_DEVICE_MIN_ON_TIME = "min_on_time"
# LEGACY: no longer read by the runtime (superseded by CONF_DEVICE_CONTROL_MODE below).
# Kept only so device dicts persisted by older versions still load; not written anymore.
CONF_DEVICE_TYPE = "device_type"
# How the device is driven: simple on/off relay vs proportional (dimmer /
# ESPHome Proportional select). Replaces the user-facing device_type selector;
# chosen via the entity-picker mode suffix (entity|on_off / entity|proportional).
CONF_DEVICE_CONTROL_MODE = "control_mode"
CONTROL_MODE_ON_OFF = "on_off"
CONTROL_MODE_PROPORTIONAL = "proportional"
CONF_DEVICE_MIN_EXPECTED_W = "min_expected_w"
CONF_DEVICE_MAX_EXPECTED_W = "max_expected_w"
CONF_DEVICE_DEBOUNCE_TIME = "debounce_time"
CONF_DEVICE_PRIORITY = "priority"
CONF_DEVICE_ACTUAL_POWER_SENSOR = "actual_power_sensor"
CONF_DEVICE_ACTUAL_POWER_THRESHOLD_W = "actual_power_threshold_w"
CONF_DEVICE_CHECK_USABLE_TEMPLATE = "check_usable_template"
CONF_DEVICE_MAX_ON_TIME_PER_DAY = "max_on_time_per_day"
# Whether the mppt_probe controller may turn this device on via discovered
# headroom. Default True. Set False for self-modulating loads (e.g. inverter AC
# compressors) that the integration can only switch on/off — they then run only
# on genuine (cautious) excess, never on speculative probe budget.
CONF_DEVICE_ALLOW_PROBE = "allow_probe"
DEFAULT_DEVICE_ALLOW_PROBE = True
# Hard safety gate: this device may run ONLY while the grid is present (per the hub's
# grid-voltage sensor). Blackout → forced off, so a heavy load (e.g. floor heating) cannot
# drain the battery when there is no mains. Unlike the schedule/SOC gates this beats manual
# AND timed runs — a timed run deliberately bypasses battery protection, so without this a
# blackout would let it empty the battery. No grid sensor configured = gate disabled.
CONF_DEVICE_REQUIRE_GRID = "require_grid"
DEFAULT_DEVICE_REQUIRE_GRID = False

# Scheduling constants
CONF_DEVICE_SCHEDULE_MODE = "schedule_mode"
SCHEDULE_MODE_DISABLED = "disabled"
SCHEDULE_MODE_STANDARD = "standard"
SCHEDULE_MODE_HELPER = "helper"
CONF_DEVICE_SCHEDULE_HELPER_ENTITY = "schedule_helper_entity"
CONF_START_TIME = "start_time"
CONF_END_TIME = "end_time"
CONF_DAYS_OF_WEEK = "days_of_week"

# Advanced settings constants
CONF_ADVANCED_SETTINGS_ENABLED = "advanced_settings_enabled"
CONF_RESERVE_BATTERY_POWER = "reserve_battery_power"
CONF_INVERTER_SELF_CONSUMPTION = "inverter_self_consumption"
CONF_DEVICE_ALLOCATION_STRATEGY = "device_allocation_strategy"
CONF_MIN_INVERTER_VOLTAGE = "min_inverter_voltage"
CONF_HYSTERESIS_W = "hysteresis_w"
CONF_CURVE_FACTOR_K = "curve_factor_k"
CONF_EFFICIENCY_CORRECTION_FACTOR = "efficiency_correction_factor"
CONF_BATTERY_SOC_SENSOR = "battery_soc_sensor"
# Per-device SOC thresholds. Asymmetric by design (different battery phases):
#   start_battery_soc — charge-side START gate: begin only when SOC >= this (0 = off).
#   stop_battery_soc  — discharge-side STOP floor: while the battery is DISCHARGING, force
#                       off a running device when SOC < this. Default 100 (0 treated as 100)
#                       = "never discharge the battery for this device" until the user lowers
#                       it. Never allowed below the global battery_protection_soc.
CONF_DEVICE_START_BATTERY_SOC = "start_battery_soc"
CONF_DEVICE_STOP_BATTERY_SOC = "stop_battery_soc"
DEFAULT_DEVICE_STOP_BATTERY_SOC = 100.0
CONF_DEVICE_TURN_OFF_ON_AUTO_CONTROL_DISABLE = "turn_off_on_auto_control_disable"
# SOC threshold below which the battery takes absolute charge priority
# (reserve becomes unlimited → all charge protected). 0 = disabled.
CONF_BATTERY_SHARING_SOC = "battery_sharing_soc"
# Absolute battery-protection floor (global). SOC below this forces EVERY controlled
# device off regardless of charge direction, and is the hard minimum a per-device
# stop_battery_soc may be set to. 0 = disabled.
CONF_BATTERY_PROTECTION_SOC = "battery_protection_soc"
# Optional grid-availability guard for MANUAL control: when a grid-voltage sensor is
# configured and reads at/above CONF_GRID_MIN_VOLTAGE, a manually-forced (manual_on)
# device ignores the battery-protection force-off — the grid covers the load, so the
# inverter's own low-SOC cutoff protects the battery. Auto-control is unaffected.
CONF_GRID_VOLTAGE_SENSOR = "grid_voltage_sensor"
CONF_GRID_MIN_VOLTAGE = "grid_min_voltage"
DEFAULT_GRID_MIN_VOLTAGE = 200.0
# Flap protection: a controlled entity that blips ``unavailable`` (WiFi/Modbus hiccup)
# must NOT immediately wipe its manual override / on-state — that turns a momentary comms
# glitch into a lost force-on and relay flapping. Hold the last known state through
# outages shorter than this; only a SUSTAINED outage clears it (fresh start). Seconds.
UNAVAILABLE_CLEAR_GRACE_S = 120.0
# Symmetric restore for the require_grid gate: the gate is OUR action, so we undo it
# ourselves rather than leaving the device dead until someone notices. The grid must be
# back CONTINUOUSLY for this long before a device we cut is switched on again — a mains
# that flickers back for a few seconds would otherwise flap a heavy relay. Seconds.
GRID_RESTORE_SETTLE_S = 120.0
# Coming back needs this much MORE than the "grid present" threshold: a weak mains sitting
# around the threshold (193–206 V seen live) otherwise flips the verdict dozens of times.
GRID_HYSTERESIS_V = 10.0
# …but hysteresis alone would keep a device off for HOURS on a weak mains that never reaches
# min + hysteresis (rural / end-of-line grids sitting at 200–209 V are common). Holding at or
# above the plain threshold continuously for this long also counts as the grid being back;
# a dip below the threshold restarts the window, so brownout chatter is still ignored. Seconds.
GRID_WEAK_RETURN_S = 600.0
# After a cut caused by the grid SENSOR being unreadable (not by a real low reading), the
# restore waits for this long of continuous, present readings: a flaky sensor that comes
# back for 2–3 min at a time otherwise cycles a heavy relay every few minutes. Seconds.
GRID_SENSOR_STABLE_S = 600.0
# Local time of day at which per-day states reset — the sticky manual overrides and the
# on-time / max_on_time_per_day accumulators roll over on this "logical day" boundary
# instead of calendar midnight. Stored as an "HH:MM:SS" string (HA TimeSelector). Default
# 06:00: a manual choice made late in the evening survives past midnight (people may still
# be up) and only clears in the morning. "00:00:00" == calendar-midnight behaviour.
CONF_DAILY_RESET_TIME = "daily_reset_time"
DEFAULT_DAILY_RESET_TIME = "06:00:00"
# Max battery discharge (W) that does NOT block excess calculation.
# Small oscillations ≤ this threshold are treated as neutral (battery neither
# charges nor discharges for the purposes of excess). Default 20W absorbs typical
# inverter self-draw jitter; 0 = strict (any discharge blocks excess).
CONF_BATTERY_DISCHARGE_TOLERANCE_W = "battery_discharge_tolerance_w"
# Consecutive excess-calc ticks a battery discharge (beyond tolerance) must persist
# before it zeroes the excess. The raw battery reading is noisy (±80W around zero under
# curtailment); without this, a single-tick dip flickers excess 400↔0 and flaps devices.
DEFAULT_EXCESS_DISCHARGE_STREAK = 3

# Excess-power calculation method (Phase B). Selects how available surplus is
# estimated so it matches the inverter topology:
#   mppt       — untapped-headroom from the I-V model (cautious, default). Reads
#                potential from the panel operating point; underestimates when a
#                hybrid inverter curtails PV (battery full + low load).
#   mppt_probe — mppt plus active probing: when curtailment is detected and a
#                device is waiting, gently raise its load and watch whether
#                pv_power rises without the battery discharging → recover the
#                curtailed (free) energy that the cautious estimate cannot see.
#   export     — energy balance (pv − consumption − self − reserve-modulated
#                battery_charge), for grid-export inverters where pv_power
#                reflects true generation rather than load-following output.
CONF_CALCULATION_METHOD = "calculation_method"
CALC_METHOD_MPPT = "mppt"
CALC_METHOD_MPPT_PROBE = "mppt_probe"
CALC_METHOD_EXPORT = "export"

# Optional external PV-production forecast sensor (W), e.g. Forecast.Solar /
# Open-Meteo Solar Forecast. Surfaced as a diagnostic metric on the excess sensor
# (forecast_potential_w / forecast_untapped_w) and — when present — used as the
# probe's growth TARGET: the probe grows headroom toward the forecast and the
# battery validates it (discharge before the target → back off, distrust via the
# probe's cooldown). It also enables probe-style headroom growth in the plain
# `mppt` method (gated by each device's allow_probe / extra_pool), so opt-out
# devices stay on the cautious excess. It never lifts the published excess value.
# For multi-slope arrays, combine the per-slope forecasts into one entity via a
# template helper before selecting it here.
CONF_PV_FORECAST_SENSOR = "pv_forecast_sensor"

# Simulation / debug mode constants
CONF_SIM_ENABLED = "sim_enabled"
CONF_SIM_PV_POWER = "sim_pv_power"
CONF_SIM_PV_VOLTAGE = "sim_pv_voltage"
CONF_SIM_CONSUMPTION = "sim_consumption"
CONF_SIM_BATTERY_POWER = "sim_battery_power"
CONF_SIM_BATTERY_SOC = "sim_battery_soc"
CONF_SIM_OVERRIDE_CONSUMPTION = "sim_override_consumption"
CONF_SIM_OVERRIDE_BATTERY_POWER = "sim_override_battery_power"
CONF_SIM_OVERRIDE_BATTERY_SOC = "sim_override_battery_soc"

# Temperature compensation constants
CONF_TEMPERATURE_COMPENSATION_ENABLED = "temperature_compensation_enabled"
CONF_TEMPERATURE_SENSOR = "temperature_sensor"
CONF_TEMP_COEFFICIENT_VOC = "temp_coefficient_voc"
CONF_TEMP_COEFFICIENT_PMAX = "temp_coefficient_pmax"

# --- Default & Internal Values ---
# These constants define default values for settings and internal algorithm parameters.
DEFAULT_STARTUP_GRACE_PERIOD = 90
DEFAULT_DEBOUNCE_TIME = 15
DEFAULT_HYSTERESIS_W = 40.0
DEFAULT_BATTERY_SOC_HYSTERESIS = 2.0
DEFAULT_ACTUAL_POWER_THRESHOLD_W = 10.0
DEFAULT_BATTERY_DISCHARGE_TOLERANCE_W = 20.0
DEFAULT_CALCULATION_METHOD = CALC_METHOD_MPPT
DEFAULT_SIM_PV_POWER = 300.0
DEFAULT_SIM_PV_VOLTAGE = 35.0
DEFAULT_SIM_CONSUMPTION = 200.0
DEFAULT_SIM_BATTERY_POWER = 100.0
DEFAULT_SIM_BATTERY_SOC = 50.0

# Internal MPPT algorithm constants (not user-configurable)
INTERNAL_CURVE_FACTOR_K = 0.2
INTERNAL_EFFICIENCY_CORRECTION_FACTOR = 1.05

# Curtailment detection (Phase B). The inverter is considered to be curtailing PV
# (so the MPPT untapped estimate is a known underestimate) when the battery is at
# its charge limit, not discharging, and there is meaningful headroom between the
# estimated max and the actual output. "At its charge limit" is detected from the
# charge POWER being near zero (battery not accepting charge), NOT from SOC: many
# inverters cap charging below 100% (SOC limit, stop-charging voltage, preserve
# mode), so an SOC==100 trigger would never fire on those systems.
CURTAILMENT_UNTAPPED_MARGIN_W = 50.0  # min (current_max_power − pv_power) to flag
# Battery charge power (W) at/below which the battery counts as "at its limit"
# (not hungry for charge) — the precondition for curtailment / probing. Above
# this the battery is actively absorbing and takes priority (no probe).
BATTERY_CHARGE_IDLE_W = 50.0

# Probe control loop (Phase B, mppt_probe). The probe is a scalar feedback
# controller: it grows a "headroom" budget (extra watts beyond the cautious
# excess) so the normal priority allocator turns on / ramps waiting devices, then
# watches the battery. If the battery stays out of discharge the added load was
# covered by previously-curtailed PV (free) and headroom grows further; if the
# battery starts discharging the load was not free, so headroom backs off below
# that level and a cooldown prevents immediate re-probing (avoids cycling on/off
# devices like an AC compressor). All device-level cascade/partial/priority
# behaviour is handled by the existing allocator via the inflated budget.
PROBE_DWELL_S = 30.0            # settle time between probe steps
PROBE_STEP_W = 100.0           # headroom increment per step (W)
PROBE_SOC_BACKOFF_DROP = 1.0   # SOC% drop during a step that forces a back-off
PROBE_COOLDOWN_S = 300.0       # base wait after a back-off before growing again
# Adaptive cooldown: each consecutive back-off doubles the wait
# (base × 2**failures), capped here, so a load that repeatedly fails to sustain
# (e.g. an oversized AC in weak evening sun) is retried less and less instead of
# cycling every few minutes. A sustained success resets it to the base.
PROBE_COOLDOWN_MAX_S = 3600.0
# Fallback hard cap on discovered headroom, used only when the panel nameplate
# Pmax is unavailable. Normally the probe caps headroom at the live Pmax (read
# from the excess sensor), which auto-scales to any inverter/array size.
PROBE_MAX_HEADROOM_W = 5000.0
# Start-gate: the probe only grows headroom for a waiting on/off device whose
# minimum draw is within this multiple of the live untapped estimate (measured
# while the device is OFF, where untapped is valid and does not collapse). Stops
# the probe from blindly chasing a large load (e.g. a 700 W AC) when only ~100 W
# of curtailed surplus exists (evening), which would just cycle it. The multiple
# allows recovery beyond the cautious estimate (which underreports ~2×).
PROBE_START_GATE_FACTOR = 3.0
# How much battery discharge (W) the probe tolerates before backing off — i.e. how
# much battery "assist" is accepted to keep a probe-driven load running. Higher =
# a self-modulating load (e.g. an AC compressor) runs continuously with the
# battery buffering its peaks instead of cycling. Kept separate from
# DEFAULT_BATTERY_DISCHARGE_TOLERANCE_W so the cautious base excess stays strict.
CONF_PROBE_BATTERY_ASSIST_W = "probe_battery_assist_w"
DEFAULT_PROBE_BATTERY_ASSIST_W = 100.0
# Consecutive probe ticks the battery must be discharging (beyond the assist
# tolerance) before the probe backs off. Prevents a single momentary dip (a
# compressor peak or a passing cloud) from collapsing the headroom and dropping a
# device — the deficit must be confirmed sustained first.
PROBE_BACKOFF_STREAK = 2
# Fraction of the remaining gap to the forecast target the probe closes per tick
# when a forecast target is set (vs the fixed PROBE_STEP_W when probing blind).
# Reaches the target geometrically — fast while far, gentle near it — with
# PROBE_STEP_W as the minimum step so it never stalls just short of the target.
PROBE_FORECAST_APPROACH_FRACTION = 0.25

# Proportional strategy options
STRATEGY_FILL_ONE_BY_ONE = "fill"
STRATEGY_DISTRIBUTE_EVENLY = "distribute"

# Other internal constants
MAX_BRIGHTNESS = 255
MAX_PERCENTAGE = 100
MIN_PERCENTAGE = 0

# --- Static Options & Keys ---
# These constants are for lists of options, dictionary keys, etc.

# Dictionary keys for temperature compensation
KEY_TEMP_DIFF = "temp_diff"
KEY_VOC_COEF = "voc_coef"
KEY_PMAX_COEF = "pmax_coef"

# Device type options (LEGACY — paired with CONF_DEVICE_TYPE; not read by the runtime,
# retained for back-compat of stored config and as test fixtures).
DEVICE_TYPE_STANDARD = "standard"
DEVICE_TYPE_CUSTOM = "custom"
DEVICE_TYPE_CLIMATE = "climate"

# Panel configuration options
PANEL_CONFIG_SERIES = "series"
PANEL_CONFIG_PARALLEL = "parallel"
PANEL_CONFIG_PARALLEL_SERIES = "parallel-series"

# Days of week
DAY_MONDAY = "monday"
DAY_TUESDAY = "tuesday"
DAY_WEDNESDAY = "wednesday"
DAY_THURSDAY = "thursday"
DAY_FRIDAY = "friday"
DAY_SATURDAY = "saturday"
DAY_SUNDAY = "sunday"
DAYS_OF_WEEK = [
    DAY_MONDAY,
    DAY_TUESDAY,
    DAY_WEDNESDAY,
    DAY_THURSDAY,
    DAY_FRIDAY,
    DAY_SATURDAY,
    DAY_SUNDAY,
]

# Power distribution dictionary keys
CONF_POWER_ALLOCATION = "power_allocation"
CONF_POWER_DISTRIBUTION = "power_distribution"

# Dispatcher signal names
SIGNAL_POWER_DISTRIBUTION_UPDATED = "sunallocator_power_distribution_updated"

# Configuration flow steps
STEP_USER = "user"
STEP_DEVICE_NAME_TYPE = "device_name_type"
STEP_DEVICE_BASIC_SETTINGS = "device_basic_settings"
STEP_DEVICE_ADVANCED = "device_advanced"
STEP_DEVICE_SCHEDULE = "device_schedule"
STEP_DEVICE_SCHEDULE_HELPER = "device_schedule_helper"
STEP_MAIN_MENU = "main_menu"
STEP_SETTINGS = "settings"
STEP_BATTERY = "battery"
STEP_MANAGE_DEVICES = "manage_devices"
STEP_TEMPERATURE_COMPENSATION = "temperature_compensation"
STEP_ADVANCED_SETTINGS = "advanced_settings"
STEP_CONFIRM_REMOVE = "confirm_remove"
STEP_MPPT_INPUT = "mppt_input"
STEP_SIMULATION = "simulation"

# Configuration flow actions
ACTION_ADD = "add"
ACTION_ADD_DEVICE = ACTION_ADD
ACTION_EDIT = "edit"
ACTION_REMOVE = "remove"
ACTION_SETTINGS = "settings"
ACTION_MANAGE_DEVICES = "manage_devices"
ACTION_SIMULATION = "simulation"
ACTION_FINISH = "finish"
ACTION_BACK = "back"

# Configuration field constants
CONF_ACTION = "action"
CONF_CONFIRM = "confirm"

# UI constants
NONE_OPTION = "None"

# Sensor naming constants
SENSOR_NAME_PREFIX = "SunAllocator"
SENSOR_EXCESS_SUFFIX = "excess"
SENSOR_MAX_POWER_SUFFIX = "max_power"
SENSOR_CURRENT_MAX_POWER_SUFFIX = "current_max_power"
SENSOR_USAGE_PERCENT_SUFFIX = "usage_percent"
SENSOR_POWER_DISTRIBUTION_SUFFIX = "power_distribution"

# Temperature compensation defaults
DEFAULT_STANDARD_TEMPERATURE = 25.0
DEFAULT_VOC_COEFFICIENT = -0.3
DEFAULT_PMAX_COEFFICIENT = -0.4

# Entity state constants
STATE_ON = "on"
STATE_OFF = "off"

# Home Assistant domain constants
DOMAIN_LIGHT = "light"
DOMAIN_SWITCH = "switch"
DOMAIN_SELECT = "select"
DOMAIN_INPUT_BOOLEAN = "input_boolean"
DOMAIN_AUTOMATION = "automation"
DOMAIN_SCRIPT = "script"
DOMAIN_CLIMATE = "climate"

# Dictionary keys for debug info
KEY_PMAX = "pmax"
KEY_ENERGY_HARVESTING_POSSIBLE = "energy_harvesting_possible"
KEY_MIN_SYSTEM_VOLTAGE = "min_system_voltage"
KEY_LIGHT_FACTOR = "light_factor"
KEY_RELATIVE_VOLTAGE = "relative_voltage"
KEY_VOC_RATIO = "voc_ratio"
KEY_CALCULATION_REASON = "calculation_reason"
KEY_STARTUP_GRACE_PERIOD = "startup_grace_period"
