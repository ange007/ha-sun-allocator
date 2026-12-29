"""A load must not stay on by accident: lost OFF commands and a lost inverter link.

Both cases left a heater running on the battery with nothing to stop it:
- an OFF that never reached an ESPHome relay or a dimmable light was not repeated;
- an unreadable battery sensor read as "0 W, healthy", so the probe kept its budget.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import custom_components.sun_allocator as integration
from custom_components.sun_allocator.const import (
    CALC_METHOD_MPPT_PROBE,
    CONF_AUTO_CONTROL_ENABLED,
    CONF_BATTERY_POWER,
    CONF_CALCULATION_METHOD,
    CONF_DEVICE_CONTROL_MODE,
    CONF_DEVICE_DEBOUNCE_TIME,
    CONF_DEVICE_ENTITY,
    CONF_DEVICE_ID,
    CONF_DEVICE_MAX_EXPECTED_W,
    CONF_DEVICE_MIN_EXPECTED_W,
    CONF_DEVICE_NAME,
    CONF_DEVICES,
    CONF_ESPHOME_MODE_SELECT_ENTITY,
    CONF_POWER_ALLOCATION,
    CONTROL_MODE_PROPORTIONAL,
    DOMAIN,
    KEY_STARTUP_GRACE_PERIOD,
    UNAVAILABLE_CLEAR_GRACE_S,
)
from custom_components.sun_allocator.core import power_processor as pp
from custom_components.sun_allocator.core import probe

T0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
LIGHT = "light.relay"
SELECT = "select.relay_mode"
SWITCH = "switch.relay"


class _State:
    def __init__(self, state, changed, **attributes):
        self.state = state
        self.last_changed = changed
        self.attributes = attributes


class _House:
    """Fake hass with a clock, whose relay can lose commands or run the old firmware."""

    def __init__(self, old_firmware=False):
        self.now = T0
        self.entities = {}
        self.sent = []
        self.lose = 0                      # how many OFF commands get lost
        self.old_firmware = old_firmware
        self.states = MagicMock()
        self.states.get = self.entities.get
        self.services = MagicMock()
        self.services.async_call = self._call
        self.data = {}

    def put(self, entity_id, value, **attributes):
        old = self.entities.get(entity_id)
        changed = old.last_changed if old and old.state == value else self.now
        self.entities[entity_id] = _State(value, changed, **attributes)

    async def _call(self, domain, service, data, blocking=False):
        if domain == "persistent_notification":
            return
        option = data.get("option")
        off = service == "turn_off" or option == "Off"
        self.sent.append((domain, option or service))
        if off and self.lose:
            self.lose -= 1
            return
        entity_id = data["entity_id"]
        if service == "select_option":
            previous = self.entities[entity_id].state
            self.put(entity_id, option)
            # The old firmware acted on the previous option, and its turn_off was a no-op.
            acted_on = previous if self.old_firmware else option
            if acted_on != "Off":
                self.put(LIGHT, "on")
            elif not self.old_firmware:
                self.put(LIGHT, "off")
        else:
            self.put(entity_id, "off" if service == "turn_off" else "on")

    def async_create_task(self, coro):
        if hasattr(coro, "close"):
            coro.close()


def _device(entity, **extra):
    return {
        CONF_DEVICE_ID: "d1",
        CONF_DEVICE_NAME: "Heater",
        CONF_DEVICE_ENTITY: entity,
        CONF_AUTO_CONTROL_ENABLED: True,
        CONF_DEVICE_MIN_EXPECTED_W: 1000.0,
        CONF_DEVICE_DEBOUNCE_TIME: 0,
        KEY_STARTUP_GRACE_PERIOD: 0,
        **extra,
    }


ESPHOME_ONOFF = _device(LIGHT, **{CONF_ESPHOME_MODE_SELECT_ENTITY: SELECT})
ESPHOME_DIMMED = _device(LIGHT, **{
    CONF_ESPHOME_MODE_SELECT_ENTITY: SELECT,
    CONF_DEVICE_CONTROL_MODE: CONTROL_MODE_PROPORTIONAL,
    CONF_DEVICE_MAX_EXPECTED_W: 2000.0,
})
NATIVE_DIMMER = _device(LIGHT, **{
    CONF_DEVICE_CONTROL_MODE: CONTROL_MODE_PROPORTIONAL,
    CONF_DEVICE_MAX_EXPECTED_W: 2000.0,
})
PLAIN_SWITCH = _device(SWITCH)


def _entry(device, **config):
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {CONF_DEVICES: [device], **config}
    return entry


def _wire(house, device):
    entity = device[CONF_DEVICE_ENTITY]
    house.now = T0 - timedelta(hours=1)
    house.put(entity, "on")
    house.put(SELECT, "On")
    house.now = T0
    house.data = {DOMAIN: {"e1": {CONF_POWER_ALLOCATION: {"d1": 0}}}}
    return entity


async def _cycle(house, entry, excess, times=1, step_s=30):
    for _ in range(times):
        with patch.object(pp.dt_util, "now", return_value=house.now):
            await pp.process_excess_power(house, entry, excess)
        house.now += timedelta(seconds=step_s)


@pytest.fixture(autouse=True)
def _no_storage(monkeypatch):
    for name in ("persist_manual_overrides", "persist_on_time_state"):
        monkeypatch.setattr(pp, name, MagicMock())
    monkeypatch.setattr(pp, "async_dispatcher_send", MagicMock())
    monkeypatch.setattr(pp, "_persist_grid_restore_if_changed", MagicMock())
    monkeypatch.setattr(pp, "_apply_min_on_time", lambda *a, **k: a[6])


# --- a lost OFF command -----------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "device", [ESPHOME_ONOFF, ESPHOME_DIMMED, NATIVE_DIMMER, PLAIN_SWITCH],
    ids=["esphome-onoff", "esphome-dimmed", "native-dimmer", "plain-switch"],
)
@pytest.mark.parametrize("lost", [0, 1, 2, 5])
async def test_a_lost_off_is_sent_again_until_the_load_is_off(device, lost):
    house = _House()
    entity = _wire(house, device)
    house.lose = lost

    await _cycle(house, _entry(device), 0.0, times=8)

    assert house.entities[entity].state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("device", [ESPHOME_ONOFF, NATIVE_DIMMER, PLAIN_SWITCH])
async def test_no_more_commands_once_the_load_is_off(device):
    house = _House()
    _wire(house, device)
    entry = _entry(device)
    await _cycle(house, entry, 0.0, times=2)
    house.sent.clear()

    await _cycle(house, entry, 0.0, times=20)

    assert house.sent == []


@pytest.mark.asyncio
async def test_plain_switch_still_gets_a_single_off():
    house = _House()
    _wire(house, PLAIN_SWITCH)

    await _cycle(house, _entry(PLAIN_SWITCH), 0.0, times=5)

    assert house.sent == [("switch", "turn_off")]


@pytest.mark.asyncio
@pytest.mark.parametrize("device", [ESPHOME_ONOFF, ESPHOME_DIMMED])
async def test_off_also_stops_a_relay_with_the_old_firmware(device):
    house = _House(old_firmware=True)
    _wire(house, device)

    await _cycle(house, _entry(device), 0.0, times=3)

    assert house.entities[LIGHT].state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("device", [ESPHOME_ONOFF, NATIVE_DIMMER])
async def test_a_light_the_user_switched_on_is_left_alone(device):
    house = _House()
    _wire(house, device)
    entry = _entry(device)
    await _cycle(house, entry, 0.0, times=2)
    house.sent.clear()

    house.put(LIGHT, "on")                 # the user, not us
    await _cycle(house, entry, 0.0, times=10)

    assert house.entities[LIGHT].state == "on"
    assert house.sent == []


def test_an_entity_never_commanded_is_not_an_unconfirmed_off():
    house = _House()
    house.put(LIGHT, "on")
    house.now += timedelta(minutes=5)

    assert pp._own_off_unconfirmed(house, LIGHT, "d1", {}) is False
    assert pp._own_off_unconfirmed(house, LIGHT, "d1", None) is False
    assert pp._own_off_unconfirmed(
        house, LIGHT, "d1", {"last_controlled_at": {"d1": house.now}}
    ) is True


# --- a lost inverter link ---------------------------------------------------------

def test_battery_reading_state():
    grace = 120.0
    assert probe.battery_reading_state(True, None, 1000.0, grace) == ("ok", None)
    assert probe.battery_reading_state(False, None, 1000.0, grace) == ("hold", 1000.0)
    assert probe.battery_reading_state(False, 1000.0, 1119.0, grace) == ("hold", 1000.0)
    assert probe.battery_reading_state(False, 1000.0, 1120.0, grace) == ("lost", 1000.0)
    assert probe.battery_reading_state(True, 1000.0, 1500.0, grace) == ("ok", None)


async def _probe_rig(house, device):
    """Run the real setup_auto_control and return its periodic probe callback."""
    entry = _entry(device, **{
        CONF_CALCULATION_METHOD: CALC_METHOD_MPPT_PROBE,
        CONF_BATTERY_POWER: "sensor.battery",
    })
    timers = []
    registry = MagicMock()
    registry.async_get_entity_id.return_value = "sensor.excess"
    empty = AsyncMock(return_value={})

    def _interval(_hass, callback, _period):
        timers.append(callback)
        return lambda: None

    with patch.object(integration, "async_track_time_interval", _interval), \
            patch.object(integration, "async_track_state_change_event",
                         MagicMock(return_value=lambda: None)), \
            patch.object(integration.er, "async_get", MagicMock(return_value=registry)), \
            patch.object(integration, "load_grid_restore",
                         AsyncMock(return_value=({}, {}))), \
            patch.object(integration, "load_grace_state", empty), \
            patch.object(integration, "load_manual_overrides", empty), \
            patch.object(integration, "load_on_time_state", empty):
        await integration.setup_auto_control(house, entry)
    (tick,) = [t for t in timers if t.__name__ == "_probe_timer_callback"]

    async def _run(times, step_s=30):
        for _ in range(times):
            with patch.object(pp.dt_util, "now", return_value=house.now):
                await tick(house.now)
            house.now += timedelta(seconds=step_s)

    return _run


@pytest.mark.asyncio
async def test_probe_lets_the_load_go_when_the_battery_can_not_be_read():
    house = _House()
    _wire(house, PLAIN_SWITCH)
    house.put("sensor.excess", "0.0", pmax=3000.0)
    house.put("sensor.battery", "0")
    run = await _probe_rig(house, PLAIN_SWITCH)
    entry_data = house.data[DOMAIN]["e1"]
    entry_data["probe_state"] = {**probe.initial_state(), "headroom_w": 1000.0}
    entry_data["probe_headroom_w"] = 1000.0

    await run(10)
    assert house.entities[SWITCH].state == "on"     # healthy battery: the probe holds it

    house.put("sensor.battery", "unavailable")
    ticks_in_grace = int(UNAVAILABLE_CLEAR_GRACE_S // 30)
    await run(ticks_in_grace)
    assert house.entities[SWITCH].state == "on"     # a comms blip does not flap the load
    assert entry_data["probe_headroom_w"] <= 1000.0  # and nothing grows on blind data

    await run(2)
    assert house.entities[SWITCH].state == "off"
    assert entry_data["probe_headroom_w"] == 0.0
    assert entry_data["probe_battery_healthy"] is False


@pytest.mark.asyncio
async def test_probe_survives_a_short_battery_dropout():
    house = _House()
    _wire(house, PLAIN_SWITCH)
    house.put("sensor.excess", "0.0", pmax=3000.0)
    house.put("sensor.battery", "0")
    run = await _probe_rig(house, PLAIN_SWITCH)
    entry_data = house.data[DOMAIN]["e1"]
    entry_data["probe_state"] = {**probe.initial_state(), "headroom_w": 1000.0}
    entry_data["probe_headroom_w"] = 1000.0
    await run(2)

    for _ in range(5):                      # five dropouts, each shorter than the grace
        house.put("sensor.battery", "unavailable")
        await run(3)
        house.put("sensor.battery", "0")
        await run(1)

    assert house.entities[SWITCH].state == "on"
    assert ("switch", "turn_off") not in house.sent
