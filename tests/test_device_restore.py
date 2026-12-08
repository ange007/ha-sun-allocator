"""Tests for device restore/persist logic."""

from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.sun_allocator.const import (
    CONF_DEVICES,
    CONF_DEVICE_ENTITY,
    CONF_DEVICE_ID,
    CONF_ESPHOME_MODE_SELECT_ENTITY,
)
from custom_components.sun_allocator.core import device_restore as dr


def _entry(devices):
    cfg = MagicMock()
    cfg.entry_id = "entry_x"
    cfg.data = {CONF_DEVICES: devices}
    return cfg


@pytest.mark.asyncio
async def test_persist_device_state_writes_only_when_changed():
    hass = MagicMock()
    cfg = _entry([])
    storage = {"switch.x": {"last_percent": 50, "_restore_on": True}}
    save_mock = AsyncMock()

    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value=storage), \
         patch.object(dr, "_save_restore_data", new=save_mock):
        # Same values — no save.
        await dr.persist_device_state(hass, cfg, "switch.x", percent=50, is_on=True)
        save_mock.assert_not_awaited()
        # Different percent — save fires.
        await dr.persist_device_state(hass, cfg, "switch.x", percent=80, is_on=True)
        save_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_restore_entity_state_climate_round_trip():
    """A climate entity stored as `climate.x|heat` must be restored with the suffix attached."""
    hass = MagicMock()
    devices = [{CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "climate.heater|heat_cool"}]
    cfg = _entry(devices)
    storage = {"climate.heater": {"_restore_on": True}}
    state = MagicMock()
    state.state = "off"
    hass.states.get.return_value = state

    set_power = AsyncMock()
    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value=storage), \
         patch.object(dr, "set_power_for_entity", new=set_power):
        await dr.restore_entity_state(hass, cfg, "climate.heater")

    set_power.assert_awaited_once_with(hass, "climate.heater|heat_cool", 100)


@pytest.mark.asyncio
async def test_restore_entity_state_pipe_split_uses_max_split():
    """Pipe-only-once: a stray '|' inside hvac_mode must not break the base entity match."""
    hass = MagicMock()
    devices = [{CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "switch.x|legacy|garbage"}]
    cfg = _entry(devices)
    storage = {"switch.x": {"_restore_on": True}}
    state = MagicMock()
    state.state = "off"
    hass.states.get.return_value = state

    set_power = AsyncMock()
    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value=storage), \
         patch.object(dr, "set_power_for_entity", new=set_power):
        await dr.restore_entity_state(hass, cfg, "switch.x")

    # Single split → base "switch.x", suffix "legacy|garbage". Switch (non-climate) ignores suffix.
    set_power.assert_awaited_once_with(hass, "switch.x", 100)


@pytest.mark.asyncio
async def test_restore_all_skips_devices_already_in_target_state():
    hass = MagicMock()
    devices = [{CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "switch.x"}]
    cfg = _entry(devices)
    storage = {"switch.x": {"_restore_on": True}}
    state = MagicMock()
    state.state = "on"
    hass.states.get.return_value = state

    set_power = AsyncMock()
    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value=storage), \
         patch.object(dr, "set_power_for_entity", new=set_power):
        await dr.restore_all_devices(hass, cfg)

    set_power.assert_not_awaited()


@pytest.mark.asyncio
async def test_grace_state_round_trip():
    """Persist + load grace state preserves the deadline."""
    hass = MagicMock()
    cfg = _entry([])
    storage: dict = {}

    async def fake_load(_hass, _cfg):
        # Mirror Store.async_load which returns a freshly-deserialised dict each call.
        import copy
        return copy.deepcopy(storage)

    async def fake_save(_hass, _cfg, data):
        storage.clear()
        storage.update(data)

    deadline = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    with patch.object(dr, "_load_restore_data", new=fake_load), \
         patch.object(dr, "_save_restore_data", new=fake_save):
        await dr.persist_grace_state(hass, cfg, "dev1", deadline)
        loaded = await dr.load_grace_state(hass, cfg)

    assert loaded == {"dev1": deadline}


@pytest.mark.asyncio
async def test_grace_state_clear_on_none():
    hass = MagicMock()
    cfg = _entry([])
    storage = {dr._GRACE_STORAGE_KEY: {"dev1": "2026-01-01T12:00:00+00:00"}}

    async def fake_load(_hass, _cfg):
        return storage

    save_mock = AsyncMock()

    with patch.object(dr, "_load_restore_data", new=fake_load), \
         patch.object(dr, "_save_restore_data", new=save_mock):
        await dr.persist_grace_state(hass, cfg, "dev1", None)

    save_mock.assert_awaited_once()
    saved_data = save_mock.call_args.args[2]
    assert "dev1" not in saved_data[dr._GRACE_STORAGE_KEY]


@pytest.mark.asyncio
async def test_grace_state_idempotent_when_value_unchanged():
    """Re-persisting the same deadline must not write to storage again."""
    hass = MagicMock()
    cfg = _entry([])
    deadline = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    storage = {dr._GRACE_STORAGE_KEY: {"dev1": deadline.isoformat()}}

    async def fake_load(_hass, _cfg):
        return storage

    save_mock = AsyncMock()
    with patch.object(dr, "_load_restore_data", new=fake_load), \
         patch.object(dr, "_save_restore_data", new=save_mock):
        await dr.persist_grace_state(hass, cfg, "dev1", deadline)

    save_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_load_grace_state_drops_malformed_entries():
    hass = MagicMock()
    cfg = _entry([])
    storage = {
        dr._GRACE_STORAGE_KEY: {
            "ok": "2026-01-01T12:00:00+00:00",
            "bad": "not-a-date",
            "alsobad": 12345,
        }
    }

    async def fake_load(_hass, _cfg):
        return storage

    with patch.object(dr, "_load_restore_data", new=fake_load):
        loaded = await dr.load_grace_state(hass, cfg)

    assert list(loaded) == ["ok"]


@pytest.mark.asyncio
async def test_restore_all_restores_mode_select_first():
    """Restoring the mode_select before the relay matters for ESPHome devices in proportional mode."""
    hass = MagicMock()
    devices = [
        {
            CONF_DEVICE_ID: "d1",
            CONF_DEVICE_ENTITY: "light.bulb",
            CONF_ESPHOME_MODE_SELECT_ENTITY: "select.bulb_mode",
        }
    ]
    cfg = _entry(devices)
    storage = {
        "select.bulb_mode": {"last_mode": "Proportional"},
        "light.bulb": {"last_percent": 70},
    }

    state_select = MagicMock()
    state_select.state = "Off"

    def states_get(entity_id):
        return state_select if entity_id == "select.bulb_mode" else None

    hass.states.get.side_effect = states_get

    set_mode = AsyncMock()
    set_power = AsyncMock()
    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value=storage), \
         patch.object(dr, "set_mode_for_entity", new=set_mode), \
         patch.object(dr, "set_power_for_entity", new=set_power):
        await dr.restore_all_devices(hass, cfg)

    # Order: mode first, then power.
    set_mode.assert_awaited_once_with(hass, "select.bulb_mode", "Proportional")
    set_power.assert_awaited_once_with(hass, "light.bulb", 70)


# --- on-time daily total round trip -----------------------------------------

@pytest.mark.asyncio
async def test_on_time_state_round_trip():
    hass = MagicMock()
    cfg = _entry([])
    storage: dict = {}

    async def fake_load(_hass, _cfg):
        import copy
        return copy.deepcopy(storage)

    async def fake_save(_hass, _cfg, data):
        storage.clear()
        storage.update(data)

    on_time_state = {"dev1": {"on_time_day": date(2026, 7, 3), "on_time_accum_sec": 3600.0}}
    with patch.object(dr, "_load_restore_data", new=fake_load), \
         patch.object(dr, "_save_restore_data", new=fake_save):
        await dr.persist_on_time_state(hass, cfg, on_time_state)
        loaded = await dr.load_on_time_state(hass, cfg)

    assert loaded == {"dev1": {"on_time_day": date(2026, 7, 3), "on_time_accum_sec": 3600.0}}


@pytest.mark.asyncio
async def test_on_time_state_skips_devices_never_started():
    hass = MagicMock()
    cfg = _entry([])
    save_mock = AsyncMock()

    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value={}), \
         patch.object(dr, "_save_restore_data", new=save_mock):
        await dr.persist_on_time_state(hass, cfg, {"dev1": {}})

    saved_data = save_mock.call_args.args[2]
    assert saved_data[dr._ON_TIME_STORAGE_KEY] == {}


@pytest.mark.asyncio
async def test_on_time_state_idempotent_when_unchanged():
    hass = MagicMock()
    cfg = _entry([])
    storage = {
        dr._ON_TIME_STORAGE_KEY: {"dev1": {"on_time_day": "2026-07-03", "on_time_accum_sec": 60.0}}
    }
    save_mock = AsyncMock()

    with patch.object(dr, "_load_restore_data", new=AsyncMock(return_value=storage)), \
         patch.object(dr, "_save_restore_data", new=save_mock):
        await dr.persist_on_time_state(
            hass, cfg, {"dev1": {"on_time_day": date(2026, 7, 3), "on_time_accum_sec": 60.0}}
        )

    save_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_load_on_time_state_drops_malformed_entries():
    hass = MagicMock()
    cfg = _entry([])
    storage = {
        dr._ON_TIME_STORAGE_KEY: {
            "ok": {"on_time_day": "2026-07-03", "on_time_accum_sec": 120.0},
            "bad_date": {"on_time_day": "not-a-date", "on_time_accum_sec": 5.0},
            "missing_field": {"on_time_day": "2026-07-03"},
        }
    }
    with patch.object(dr, "_load_restore_data", new=AsyncMock(return_value=storage)):
        loaded = await dr.load_on_time_state(hass, cfg)

    assert list(loaded) == ["ok"]


# --- real storage always carries last_percent --------------------------------
# The entity listener persists percent AND _restore_on for every controlled entity, so the
# tests above (no last_percent) never exercised the path production actually takes.


def _climate_device(**extra):
    return {CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "climate.floor",
            "control_mode": "on_off", "hvac_mode": "heat_cool", **extra}


async def _restore(device, storage, current, *, force):
    hass = MagicMock()
    state = MagicMock()
    state.state = current
    hass.states.get.return_value = state
    set_power = AsyncMock()
    with patch.object(dr, "_load_restore_data", new_callable=AsyncMock, return_value=storage), \
         patch.object(dr, "set_power_for_entity", new=set_power):
        if force:
            await dr.restore_entity_state(hass, _entry([device]), "climate.floor"
                                          if device[CONF_DEVICE_ENTITY].startswith("climate")
                                          else device[CONF_DEVICE_ENTITY])
        else:
            await dr.restore_all_devices(hass, _entry([device]))
    return set_power


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [False, True], ids=["ha-restart", "back-from-unavailable"])
async def test_running_thermostat_is_left_alone(force):
    """Live regression (08.10): HA restarted with the floor thermostat running its weekly
    program (`auto`). One second after start the restore sent set_hvac_mode(heat_cool) —
    the thermostat dropped to a fixed manual 32 °C. It was already ON: there is nothing to
    restore, and re-commanding a thermostat changes its mode, not just its power."""
    storage = {"climate.floor": {"last_percent": 100, "_restore_on": True}}

    set_power = await _restore(_climate_device(), storage, "auto", force=force)

    set_power.assert_not_awaited()


@pytest.mark.asyncio
async def test_thermostat_that_came_back_off_is_switched_on():
    """The restore still does its job when the device really lost its state."""
    storage = {"climate.floor": {"last_percent": 100, "_restore_on": True}}

    set_power = await _restore(_climate_device(hvac_mode="auto"), storage, "off", force=True)

    set_power.assert_awaited_once_with(set_power.await_args.args[0], "climate.floor|auto", 100)


@pytest.mark.asyncio
async def test_on_off_switch_already_on_is_not_recommanded_on_restart():
    """Same hole for any on/off device: the percent branch skipped the state check."""
    device = {CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "switch.ac", "control_mode": "on_off"}
    storage = {"switch.ac": {"last_percent": 100, "_restore_on": True}}

    set_power = await _restore(device, storage, "on", force=False)

    set_power.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_off_device_restored_off_when_it_should_be_off():
    device = {CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "switch.ac", "control_mode": "on_off"}
    storage = {"switch.ac": {"last_percent": 0, "_restore_on": False}}

    set_power = await _restore(device, storage, "on", force=False)

    set_power.assert_awaited_once_with(set_power.await_args.args[0], "switch.ac", 0)


@pytest.mark.asyncio
async def test_dimmer_still_gets_its_level_back():
    """Proportional devices keep the percent restore — that is what it exists for."""
    device = {CONF_DEVICE_ID: "d1", CONF_DEVICE_ENTITY: "light.dimmer",
              "control_mode": "proportional"}
    storage = {"light.dimmer": {"last_percent": 40, "_restore_on": True}}

    set_power = await _restore(device, storage, "on", force=False)

    set_power.assert_awaited_once_with(set_power.await_args.args[0], "light.dimmer", 40)


# --- concurrent writers must not lose each other's updates -------------------

import asyncio  # noqa: E402
import copy  # noqa: E402


class _SlowStore:
    """Behaves like HA's Store across instances: each load reads the shared file, each save
    replaces it, and both yield to the event loop — exactly where the writers interleave."""

    file: dict = {}

    def __init__(self, *_a, **_k):
        pass

    async def async_load(self):
        await asyncio.sleep(0)
        return copy.deepcopy(_SlowStore.file) or None

    async def async_save(self, data):
        await asyncio.sleep(0)
        _SlowStore.file = copy.deepcopy(data)


@pytest.mark.asyncio
async def test_concurrent_persists_do_not_overwrite_each_other():
    """Live regression (13.10): a 30-min timed run started a minute before a HA restart was
    gone after it. Arming the run fires three writers at once — the relay state (entity
    listener), the manual overrides and the on-time total — each doing load → change its
    own key → save on a fresh Store. The last save won and the override was lost."""
    _SlowStore.file = {}
    hass = MagicMock()
    cfg = _entry([])
    since = datetime(2026, 10, 13, 12, 48, tzinfo=timezone.utc)
    overrides = {"d1": {"since": since, "state": True, "until": since, "ignore_battery": True,
                        "timer_minutes": 30}}
    on_time = {"d1": {"on_time_day": date(2026, 10, 13), "on_time_accum_sec": 60.0}}

    with patch.object(dr, "_get_store", new=lambda *_a: _SlowStore()):
        await asyncio.gather(
            dr.persist_device_state(hass, cfg, "switch.ac", percent=100, is_on=True),
            dr.persist_manual_overrides(hass, cfg, overrides),
            dr.persist_on_time_state(hass, cfg, on_time),
            dr.persist_grace_state(hass, cfg, "d1", since),
        )

    stored = _SlowStore.file
    assert stored.get("switch.ac", {}).get("_restore_on") is True
    assert "d1" in stored.get("_manual_overrides", {})
    assert "d1" in stored.get("_on_time_state", {})
    assert "d1" in stored.get("_grace_state", {})


# --- require_grid restore markers survive a restart ---------------------------

@pytest.mark.asyncio
async def test_grid_restore_markers_round_trip():
    """Live regression (21.10): two HA restarts during a blackout wiped the in-memory
    "we cut this" marker, so nothing was restored when the grid came back and the floor
    stayed off for three days. The markers (and any force-on frozen by the gate) now live
    in the restore store."""
    _SlowStore.file = {}
    hass = MagicMock()
    cfg = _entry([])
    at = datetime(2026, 10, 21, 5, 48, tzinfo=timezone.utc)
    forced_off = {"d1": {"at": at, "reason": "No grid (0 V < 200 V)", "prev_mode": "auto"}}
    frozen = {"d2": {"since": at, "state": True, "until": at, "ignore_battery": True,
                     "timer_minutes": 30}}

    with patch.object(dr, "_get_store", new=lambda *_a: _SlowStore()):
        await dr.persist_grid_restore(hass, cfg, forced_off, frozen)
        loaded_off, loaded_frozen = await dr.load_grid_restore(hass, cfg)

    assert loaded_off == forced_off
    assert loaded_frozen == frozen


@pytest.mark.asyncio
async def test_grid_restore_persist_keeps_other_keys():
    _SlowStore.file = {"_manual_overrides": {"x": {"since": None, "state": True}}}
    hass = MagicMock()
    with patch.object(dr, "_get_store", new=lambda *_a: _SlowStore()):
        await dr.persist_grid_restore(hass, _entry([]), {}, {})
    assert "_manual_overrides" in _SlowStore.file


@pytest.mark.asyncio
async def test_load_grid_restore_drops_malformed_entries():
    _SlowStore.file = {"_grid_restore": {
        "forced_off": {"ok": {"at": "2026-10-21T05:48:00+00:00", "reason": "r", "prev_mode": None},
                       "bad": {"at": "not-a-date"}},
        "frozen": {"bad": {"since": "nope", "state": True}},
    }}
    with patch.object(dr, "_get_store", new=lambda *_a: _SlowStore()):
        forced_off, frozen = await dr.load_grid_restore(MagicMock(), _entry([]))
    assert list(forced_off) == ["ok"]
    assert frozen == {}
