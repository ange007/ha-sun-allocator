"""Reading the grid-voltage sensor — the one place that turns it into a verdict.

Three consumers use it and deliberately keep DIFFERENT policies on top:

* the manual battery bypass (``_grid_available``) fails CLOSED — no reading, no bypass;
* the ``require_grid`` gate (``_grid_ok_for_require``) holds its last verdict through a
  short dropout, because it blocks a load;
* the grid listener only reacts to a change of verdict.

What they must NOT do is each parse the voltage, the threshold and "unreadable" on their
own: the gate's private copy is where a mid-blackout sensor blip came to read as "present".
"""

from __future__ import annotations

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN

from ..const import CONF_GRID_MIN_VOLTAGE, DEFAULT_GRID_MIN_VOLTAGE, GRID_HYSTERESIS_V


def grid_min_voltage(cfg) -> float:
    """Configured "grid present" threshold in volts."""
    try:
        return float(cfg.get(CONF_GRID_MIN_VOLTAGE, DEFAULT_GRID_MIN_VOLTAGE))
    except (TypeError, ValueError):
        return float(DEFAULT_GRID_MIN_VOLTAGE)


def grid_volts(state) -> float | None:
    """The reading in volts, or None when the sensor is missing / unavailable / unparsable."""
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    try:
        return float(state.state)
    except (TypeError, ValueError):
        return None


def grid_return_voltage(min_v: float) -> float:
    """Threshold for calling the grid BACK after it was gone (min + hysteresis)."""
    return min_v + GRID_HYSTERESIS_V


def grid_present(state, min_v: float, was_present: bool | None = None) -> bool | None:
    """True / False, or None when there is no usable reading.

    ``was_present`` applies the hysteresis: after the grid was judged gone it takes
    ``min_v + GRID_HYSTERESIS_V`` to call it back, while a present grid stays present down
    to ``min_v``. Unknown history (None) uses the plain threshold. None as the RESULT is its
    own answer on purpose — each consumer decides what "unknown" means for it.
    """
    volts = grid_volts(state)
    if volts is None:
        return None
    return volts_present(volts, min_v, was_present)


def volts_present(volts: float, min_v: float, was_present: bool | None = None) -> bool:
    """The threshold rule itself, for callers that already hold a reading."""
    return volts >= (grid_return_voltage(min_v) if was_present is False else min_v)
