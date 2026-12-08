"""Every settings form must reopen with the stored config and save again unchanged.

HA fills each field with its default and validates the result against the field's
selector. A stored value the selector no longer accepts ("value must be one of …")
makes the page impossible to save — not just that field, the whole step — so the user is
locked out of editing the device or the hub. This walks every form builder with a
realistic stored config and every value each select accepts, so a new field, a renamed
option or a changed default cannot silently reintroduce that lock-out.
"""

import pytest

from custom_components.sun_allocator.config import (
    advanced_config_form as advanced,
    device_config_form as device,
    solar_config_form as solar,
    temperature_config_form as temperature,
)
from custom_components.sun_allocator.const import (
    CALC_METHOD_EXPORT,
    CALC_METHOD_MPPT,
    CALC_METHOD_MPPT_PROBE,
    MPPT_MAX_COUNT,
    PANEL_CONFIG_PARALLEL,
    PANEL_CONFIG_PARALLEL_SERIES,
    PANEL_CONFIG_SERIES,
    SCHEDULE_MODE_DISABLED,
    SCHEDULE_MODE_HELPER,
    SCHEDULE_MODE_STANDARD,
    STRATEGY_DISTRIBUTE_EVENLY,
    STRATEGY_FILL_ONE_BY_ONE,
)

# Shaped after a real install (entity ids generalised). Deliberately includes the storage
# quirks seen in the wild: mppt_count as an int, priority as a string, a template.
HUB = {
    "mppt_count": 1,
    "consumption": "sensor.load_power",
    "advanced_settings_enabled": True,
    "temperature_compensation_enabled": False,
    "battery_power": "sensor.battery_power",
    "battery_power_reversed": False,
    "battery_soc_sensor": "sensor.battery_soc",
    "reserve_battery_power": 200.0,
    "battery_sharing_soc": 80.0,
    "battery_protection_soc": 20.0,
    "battery_discharge_tolerance_w": 20.0,
    "grid_voltage_sensor": "sensor.grid_voltage",
    "grid_min_voltage": 200.0,
    "calculation_method": CALC_METHOD_MPPT,
    "device_allocation_strategy": STRATEGY_FILL_ONE_BY_ONE,
    "inverter_self_consumption": 50.0,
    "hysteresis_w": 50.0,
    "daily_reset_time": "06:00:00",
    "temperature_sensor": "sensor.outdoor_temp",
    "temp_coefficient_voc": -0.28,
    "temp_coefficient_pmax": -0.35,
}
MPPT = {
    "pv_power": "sensor.pv_power",
    "pv_voltage": "sensor.pv_voltage",
    "vmp": 41.5, "imp": 13.2, "voc": 49.6, "isc": 13.9,
    "panel_count": 4,
    "panel_configuration": PANEL_CONFIG_PARALLEL_SERIES,
}
DEVICE = {
    "device_id": "d1",
    "device_name": "Floor heating",
    "device_entity": "climate.floor",
    "hvac_mode": "heat_cool",
    "control_mode": "on_off",
    "auto_control_enabled": False,
    "turn_off_on_auto_control_disable": False,
    "priority": "50",
    "min_expected_w": 300.0,
    "max_expected_w": 320.0,
    "schedule_mode": SCHEDULE_MODE_STANDARD,
    "start_time": "07:00",
    "end_time": "11:00",
    "days_of_week": ["monday", "tuesday", "wednesday", "thursday", "friday",
                     "saturday", "sunday"],
    "debounce_time": 30,
    "min_on_time": 300,
    "allow_probe": True,
    "require_grid": True,
    "start_battery_soc": 0.0,
    "stop_battery_soc": 100.0,
    "actual_power_threshold_w": 20.0,
    "max_on_time_per_day": 0,
}


def _resave(schema):
    """What HA does when the user opens the step and presses Submit without edits."""
    return schema({})


@pytest.mark.parametrize("builder, stored", [
    (solar.build_solar_hub_schema, HUB),
    (solar.build_battery_schema, HUB),
    (solar.build_mppt_input_schema, MPPT),
    (advanced.build_advanced_config_schema, HUB),
    (temperature.build_temperature_config_schema, HUB),
    (device.build_device_basic_settings_schema, DEVICE),
    (device.build_device_advanced_settings_schema, DEVICE),
    (device.build_device_schedule_schema, DEVICE),
], ids=["hub", "battery", "mppt", "advanced", "temperature",
        "device-basic", "device-advanced", "device-schedule"])
def test_stored_config_resaves_unchanged(builder, stored):
    out = _resave(builder(stored))
    for key, value in out.items():
        if key in stored:
            assert _same(value, stored[key]), f"{key}: {stored[key]!r} → {value!r}"


def _same(a, b):
    """Selects hand values back as strings and number boxes coerce int↔float; neither is a
    change the user would notice, so compare on value, not representation."""
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)


@pytest.mark.parametrize("builder", [
    solar.build_solar_hub_schema,
    solar.build_battery_schema,
    advanced.build_advanced_config_schema,
    device.build_device_basic_settings_schema,
    device.build_device_advanced_settings_schema,
    device.build_device_schedule_schema,
], ids=["hub", "battery", "advanced", "device-basic", "device-advanced", "device-schedule"])
def test_fresh_defaults_are_accepted(builder):
    """A brand-new install / device: every default the form offers must be one of its own
    options, or the very first Submit fails. (Temperature compensation is left out on
    purpose: its sensor is a required pick with no sensible default.)"""
    _resave(builder({}))


@pytest.mark.parametrize("value", ["100", "75", "50", "25", "1", 100, 50, 1])
def test_every_priority_option_resaves(value):
    out = _resave(device.build_device_basic_settings_schema({**DEVICE, "priority": value}))
    assert str(out["priority"]) == str(value)


@pytest.mark.parametrize(
    "mode", [SCHEDULE_MODE_DISABLED, SCHEDULE_MODE_STANDARD, SCHEDULE_MODE_HELPER]
)
def test_every_schedule_mode_resaves(mode):
    out = _resave(device.build_device_basic_settings_schema({**DEVICE, "schedule_mode": mode}))
    assert out["schedule_mode"] == mode


@pytest.mark.parametrize("count", list(range(1, MPPT_MAX_COUNT + 1))
                         + [str(i) for i in range(1, MPPT_MAX_COUNT + 1)])
def test_every_mppt_count_resaves_as_int_or_str(count):
    """Stored as an int by older versions, as a str by the selector — both must reopen."""
    out = _resave(solar.build_solar_hub_schema({**HUB, "mppt_count": count}))
    assert str(out["mppt_count"]) == str(count)


@pytest.mark.parametrize(
    "method", [CALC_METHOD_MPPT, CALC_METHOD_MPPT_PROBE, CALC_METHOD_EXPORT]
)
def test_every_calculation_method_resaves(method):
    out = _resave(advanced.build_advanced_config_schema({**HUB, "calculation_method": method}))
    assert out["calculation_method"] == method


@pytest.mark.parametrize("strategy", [STRATEGY_FILL_ONE_BY_ONE, STRATEGY_DISTRIBUTE_EVENLY])
def test_every_allocation_strategy_resaves(strategy):
    out = _resave(advanced.build_advanced_config_schema(
        {**HUB, "device_allocation_strategy": strategy}
    ))
    assert out["device_allocation_strategy"] == strategy


@pytest.mark.parametrize("config", [
    PANEL_CONFIG_SERIES, PANEL_CONFIG_PARALLEL, PANEL_CONFIG_PARALLEL_SERIES,
])
def test_every_panel_configuration_resaves(config):
    out = _resave(solar.build_mppt_input_schema({**MPPT, "panel_configuration": config}))
    assert out["panel_configuration"] == config


@pytest.mark.parametrize("reset", ["06:00:00", "06:00", "00:00:00"])
def test_daily_reset_time_resaves_with_and_without_seconds(reset):
    _resave(advanced.build_advanced_config_schema({**HUB, "daily_reset_time": reset}))
