"""Tests for the excess sensor write deadband (`_should_skip_update`).

Sub-threshold fluctuations are suppressed (no state write); meaningful changes
and 0-crossings always publish.
"""

from custom_components.sun_allocator.sensor.sensors.excess import (
    SunAllocatorExcessSensor,
)


def _sensor(last, new, cmax=1000.0):
    s = SunAllocatorExcessSensor.__new__(SunAllocatorExcessSensor)
    s._last_published_excess = last
    s._attr_extra_state_attributes = {"current_max_power": cmax}
    s._get_shared_snapshot = lambda: {
        "sensor_values": {}, "mppt_readings": [], "mppt_config": {},
        "temp_compensation": None,
    }
    s._calculate_value = lambda **_: new
    return s


def test_no_last_value_never_skips():
    assert _sensor(None, 100.0)._should_skip_update() is False


def test_subthreshold_change_is_skipped():
    # band = max(10, 0.015*1000=15) = 15W; delta 5W < 15 → skip.
    assert _sensor(100.0, 105.0)._should_skip_update() is True


def test_threshold_crossing_publishes():
    # delta 20W > 15W band → publish (no skip).
    assert _sensor(100.0, 120.0)._should_skip_update() is False


def test_zero_crossing_always_publishes():
    assert _sensor(0.0, 8.0)._should_skip_update() is False   # 0 → 8 (<band) still publishes
    assert _sensor(8.0, 0.0)._should_skip_update() is False   # 8 → 0 publishes


def test_absolute_floor_band_when_cmax_zero():
    # cmax=0 → band falls back to absolute 10W floor.
    assert _sensor(50.0, 56.0, cmax=0.0)._should_skip_update() is True   # 6 < 10
    assert _sensor(50.0, 65.0, cmax=0.0)._should_skip_update() is False  # 15 > 10


def test_calc_error_does_not_skip():
    s = _sensor(100.0, 100.0)
    def boom(**_):
        raise ValueError("x")
    s._calculate_value = boom
    assert s._should_skip_update() is False


# --- the deadband must not freeze the attributes ------------------------------
# Live (08.11): at night excess sits at 0, so every update was "0 → 0, inside the band"
# and skipped. The state was never written again, and its attributes froze at whatever
# they were at the last real change: battery_discharging=False and battery_power=0 while
# the battery was discharging 300–560 W. The probe also reads current_max_power /
# pv_power / forecast_untapped_w from these attributes, so a frozen copy feeds it stale
# headroom whenever excess is pinned at 0 during the day.


def _sensor_attrs(last_value, last_attrs, new_value, new_attrs, cmax=1000.0):
    s = SunAllocatorExcessSensor.__new__(SunAllocatorExcessSensor)
    s._last_published_excess = last_value
    s._attr_extra_state_attributes = {"current_max_power": cmax, **last_attrs}
    s._last_published_attrs = dict(s._attr_extra_state_attributes)
    s._get_shared_snapshot = lambda: {
        "sensor_values": {}, "mppt_readings": [], "mppt_config": {},
        "temp_compensation": None,
    }

    def calc(**_):
        s._attr_extra_state_attributes.update(new_attrs)
        return new_value
    s._calculate_value = calc
    return s


def test_discharge_flag_change_publishes_even_when_excess_stays_zero():
    s = _sensor_attrs(0.0, {"battery_discharging": False, "battery_power": 0.0},
                      0.0, {"battery_discharging": True, "battery_power": -560.0})
    assert s._should_skip_update() is False


def test_big_battery_power_move_publishes_even_when_excess_stays_zero():
    s = _sensor_attrs(0.0, {"battery_discharging": True, "battery_power": -300.0},
                      0.0, {"battery_discharging": True, "battery_power": -560.0})
    assert s._should_skip_update() is False


def test_probe_inputs_moving_publishes_even_when_excess_stays_zero():
    s = _sensor_attrs(0.0, {"pv_power": 400.0, "current_max_power": 1000.0},
                      0.0, {"pv_power": 400.0, "current_max_power": 1600.0})
    assert s._should_skip_update() is False


def test_nothing_meaningful_changed_is_still_skipped():
    """The deadband keeps doing its job: jitter in value AND attributes is coalesced."""
    s = _sensor_attrs(0.0, {"battery_discharging": True, "battery_power": -500.0,
                            "pv_power": 0.0},
                      0.0, {"battery_discharging": True, "battery_power": -505.0,
                            "pv_power": 0.0})
    assert s._should_skip_update() is True


# --- one input change advances the discharge streak once ------------------------

from custom_components.sun_allocator.const import (  # noqa: E402
    CONF_BATTERY_POWER,
    DEFAULT_EXCESS_DISCHARGE_STREAK,
)


def _streak_sensor():
    s = SunAllocatorExcessSensor.__new__(SunAllocatorExcessSensor)
    s._config = {"battery_discharge_tolerance_w": 50.0}
    s._attr_extra_state_attributes = {}
    return s


def test_streak_advances_once_per_input_snapshot():
    """Each input change computes the value twice — once for the deadband check, once
    for the actual write — and both advanced the streak, so a "3 consecutive readings"
    debounce confirmed a discharge after only 2."""
    s = _streak_sensor()
    snap = {CONF_BATTERY_POWER: -500.0}
    s._calculate_value(sensor_values=snap, mppt_readings=[], mppt_config={},
                       temp_compensation=None)
    s._calculate_value(sensor_values=snap, mppt_readings=[], mppt_config={},
                       temp_compensation=None)
    assert s._discharge_streak == 1


def test_discharge_confirms_after_the_configured_number_of_readings():
    s = _streak_sensor()
    for _ in range(DEFAULT_EXCESS_DISCHARGE_STREAK):
        snap = {CONF_BATTERY_POWER: -500.0}           # a fresh snapshot per input change
        for _twice in range(2):
            s._calculate_value(sensor_values=snap, mppt_readings=[], mppt_config={},
                               temp_compensation=None)
    assert s._discharge_streak == DEFAULT_EXCESS_DISCHARGE_STREAK
