"""The hvac mode picked in the device form must actually be used.

The form stores a climate device as a clean entity id plus a separate ``hvac_mode`` key.
Since a May 2026 refactor every runtime path read the mode only from an ``entity|mode``
suffix — which the form no longer writes — so the choice was silently dropped and each
turn-on fell back to auto-detection (first of heat → heat_cool → auto the device offers).
"""

from custom_components.sun_allocator.core.entity_control import device_relay


def test_mode_from_separate_key():
    """What the device form writes today."""
    assert device_relay({"device_entity": "climate.floor", "hvac_mode": "auto"}) == (
        "climate.floor", "auto",
    )


def test_mode_from_legacy_suffix():
    """Older entries still carry the suffix — keep honouring it."""
    assert device_relay({"device_entity": "climate.floor|heat"}) == ("climate.floor", "heat")


def test_suffix_wins_over_key_when_both_exist():
    assert device_relay({"device_entity": "climate.floor|heat", "hvac_mode": "auto"}) == (
        "climate.floor", "heat",
    )


def test_no_mode_anywhere_is_none():
    """None keeps the existing auto-detect fallback in turn_on_entity."""
    assert device_relay({"device_entity": "climate.floor"}) == ("climate.floor", None)


def test_non_climate_ignores_the_key():
    assert device_relay({"device_entity": "switch.ac", "hvac_mode": None}) == ("switch.ac", None)


def test_empty_device():
    assert device_relay({}) == (None, None)


# --- the auto-control turn-on path actually uses it --------------------------

from datetime import datetime, timezone  # noqa: E402
from unittest.mock import AsyncMock, MagicMock  # noqa: E402

import pytest  # noqa: E402

from custom_components.sun_allocator.core import power_processor as pp  # noqa: E402


@pytest.mark.asyncio
async def test_auto_control_turns_a_climate_on_in_the_mode_from_the_form(monkeypatch):
    hass = MagicMock()
    hass.states.get.return_value = MagicMock(state="off")
    turn_on = AsyncMock()
    monkeypatch.setattr(pp, "turn_on_entity", turn_on)
    monkeypatch.setattr(pp, "turn_off_entity", AsyncMock())
    monkeypatch.setattr(pp, "_resolve_standard_power_used", lambda *a, **k: 300.0)
    device = {"device_id": "d1", "device_name": "Floor",
              "device_entity": "climate.floor", "hvac_mode": "auto"}
    entry_data = {"device_on_state": {}}

    await pp._control_standard_device(
        hass, device, True, False, 500.0, {}, {"refusal_reasons": [], "max_expected_w": 300.0},
        entry_data["device_on_state"], device_sensor_cache={}, device_on_time_state={},
        now=datetime(2026, 10, 8, 12, tzinfo=timezone.utc), entry_data=entry_data,
    )

    turn_on.assert_awaited_once()
    assert turn_on.await_args.args[2] == "auto"
