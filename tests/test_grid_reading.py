"""core/grid.py — the one place that turns the grid-voltage sensor into a verdict."""

from unittest.mock import MagicMock

import pytest

from custom_components.sun_allocator.core import grid
from custom_components.sun_allocator.const import CONF_GRID_MIN_VOLTAGE, DEFAULT_GRID_MIN_VOLTAGE


def _st(value):
    return None if value is None else MagicMock(state=value)


@pytest.mark.parametrize("value, expected", [
    ("231.4", True), ("200", True), ("199.9", False), ("0.0", False),
    ("unavailable", None), ("unknown", None), ("garbage", None), (None, None),
])
def test_grid_present(value, expected):
    assert grid.grid_present(_st(value), 200.0) is expected


def test_grid_volts_reads_number_or_none():
    assert grid.grid_volts(_st("231.4")) == pytest.approx(231.4)
    assert grid.grid_volts(_st("unavailable")) is None


def test_min_voltage_default_and_override():
    assert grid.grid_min_voltage({}) == DEFAULT_GRID_MIN_VOLTAGE
    assert grid.grid_min_voltage({CONF_GRID_MIN_VOLTAGE: "210"}) == 210.0


# --- hysteresis: leaving and coming back use different thresholds -------------

@pytest.mark.parametrize("value, was, expected", [
    ("205", False, False),   # was absent: 205 V is not enough to call it back
    ("210", False, True),    # min + hysteresis
    ("201", True, True),     # was present: stays present down to the threshold
    ("199", True, False),
    ("205", None, True),     # nothing known yet: plain threshold
])
def test_grid_present_with_hysteresis(value, was, expected):
    """Live (22–23.10): the mains sat at 193–206 V and the verdict flipped dozens of times
    around a single 200 V threshold. Coming back now needs min + GRID_HYSTERESIS_V."""
    assert grid.grid_present(_st(value), 200.0, was_present=was) is expected
