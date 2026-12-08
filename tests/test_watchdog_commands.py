"""The watchdog fail-safe must reach every device, even when one of them hangs.

It switches devices off one after another. Its private copy of the OFF command had no
timeout, so a single hung relay (a Tuya cloud call that never answers) stalled the loop
and every device after it stayed ON — the exact opposite of a fail-safe. It now uses the
shared turn_off_entity, which bounds each call.
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from custom_components.sun_allocator.core import entity_control, watchdog
from custom_components.sun_allocator.const import CONF_DEVICES, CONF_DEVICE_ENTITY, CONF_DEVICE_ID


def _hass(hung_entity):
    calls = []

    async def async_call(domain, service, data, blocking=False):
        calls.append((domain, service, data.get("entity_id"), data.get("hvac_mode")))
        if data.get("entity_id") == hung_entity:
            await asyncio.Event().wait()  # never answers

    hass = MagicMock()
    hass.services.async_call = async_call
    hass.data = {}
    return hass, calls


def _entry(*entities):
    entry = MagicMock()
    entry.domain = "sun_allocator"
    entry.entry_id = "e1"
    entry.data = {CONF_DEVICES: [
        {CONF_DEVICE_ID: f"d{i}", CONF_DEVICE_ENTITY: e} for i, e in enumerate(entities)
    ]}
    return entry


@pytest.mark.asyncio
async def test_one_hung_device_does_not_stop_the_failsafe(monkeypatch):
    monkeypatch.setattr(entity_control, "SERVICE_CALL_TIMEOUT_SECONDS", 0.05)
    hass, calls = _hass(hung_entity="switch.hung")
    entry = _entry("switch.hung", "switch.boiler", "climate.floor")

    await asyncio.wait_for(watchdog._enforce_all_off(hass, entry, "test"), timeout=2)

    assert ("switch", "turn_off", "switch.boiler", None) in calls
    assert ("climate", "set_hvac_mode", "climate.floor", "off") in calls


@pytest.mark.asyncio
async def test_commands_are_unchanged(monkeypatch):
    """Same services and payloads as the old private copy."""
    hass, calls = _hass(hung_entity=None)
    entry = _entry("switch.boiler", "climate.floor", "light.lamp")

    await watchdog._enforce_all_off(hass, entry, "test")

    assert calls == [
        ("switch", "turn_off", "switch.boiler", None),
        ("climate", "set_hvac_mode", "climate.floor", "off"),
        ("light", "turn_off", "light.lamp", None),
    ]
