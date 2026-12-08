"""Device restore and persist logic for Sun Allocator."""

from __future__ import annotations

import asyncio
import functools
from datetime import date, datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .logger import log_info, log_debug
from .entity_control import set_power_for_entity, set_mode_for_entity, device_relay, is_entity_on

from ..const import (
    CONF_DEVICE_CONTROL_MODE,
    CONTROL_MODE_PROPORTIONAL,
    DOMAIN,
    DOMAIN_CLIMATE,
    CONF_DEVICES,
    CONF_DEVICE_ID,
    CONF_ESPHOME_MODE_SELECT_ENTITY,
)

STORAGE_VERSION = 1

# Reserved (non-entity-id) key inside the per-entry restore dict for cross-entity state
# such as device_id-keyed startup grace deadlines.
_GRACE_STORAGE_KEY = "_grace_state"
# Reserved key for the sticky manual-control overrides so they survive a HA restart
# (otherwise a manual_active/manual_off choice is lost on every restart).
_MANUAL_STORAGE_KEY = "_manual_overrides"
# Reserved key for today's accumulated on-time per device (the runtime sensor and the
# max_on_time_per_day gate), so a restart mid-day doesn't reset the daily total to 0.
_ON_TIME_STORAGE_KEY = "_on_time_state"
# require_grid restore state: devices the gate cut + force-ons it froze for the blackout.
_GRID_STORAGE_KEY = "_grid_restore"


def _get_store(hass, config_entry) -> Store:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_{config_entry.entry_id}_restore")


async def _load_restore_data(hass, config_entry) -> dict:
    store = _get_store(hass, config_entry)
    data = await store.async_load()
    return data or {}


async def _save_restore_data(hass, config_entry, data: dict):
    store = _get_store(hass, config_entry)
    await store.async_save(data)


# One lock per (event loop, config entry). Every writer below does load → change its own
# key → save on a fresh Store, with awaits in between. Run concurrently — and they are: a
# single relay change fires the entity listener while the cycle that caused it persists
# overrides, on-time and grace in background tasks — the last save silently discarded the
# others' changes. That is how a timed run armed a minute before a restart came back gone.
_RESTORE_LOCKS: dict = {}


def _restore_lock(config_entry) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), config_entry.entry_id)
    lock = _RESTORE_LOCKS.get(key)
    if lock is None:
        lock = _RESTORE_LOCKS[key] = asyncio.Lock()
    return lock


def _serialized(func):
    """Run a restore-storage writer under the per-entry lock (args: hass, config_entry, …)."""

    @functools.wraps(func)
    async def wrapper(hass, config_entry, *args, **kwargs):
        async with _restore_lock(config_entry):
            return await func(hass, config_entry, *args, **kwargs)

    return wrapper


@_serialized
async def persist_device_state(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    entity_id: str,
    percent: float | None = None,
    is_on: bool | None = None,
) -> None:
    """Persist the device state to storage (NOT config_entry.data)."""
    restore_data = await _load_restore_data(hass, config_entry)
    device_data = restore_data.get(entity_id, {})
    changed = False

    if percent is not None and device_data.get("last_percent") != percent:
        device_data["last_percent"] = percent
        changed = True

    if is_on is not None and device_data.get("_restore_on") != is_on:
        device_data["_restore_on"] = is_on
        changed = True

    if changed:
        restore_data[entity_id] = device_data
        log_debug("--- DEVICE RESTORE ---: Saving state for %s: %s", entity_id, device_data)
        await _save_restore_data(hass, config_entry, restore_data)


@_serialized
async def persist_grace_state(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    device_id: str,
    startup_until: datetime | None,
) -> None:
    """Persist the startup-grace deadline for a device so it survives a HA restart.

    ``startup_until`` accepts a ``datetime`` (preferred) or ``None`` to clear.
    Idempotent — a no-op when the stored value already matches.
    """
    if not device_id:
        return
    iso = startup_until.isoformat() if isinstance(startup_until, datetime) else None
    restore_data = await _load_restore_data(hass, config_entry)
    grace = dict(restore_data.get(_GRACE_STORAGE_KEY, {}))
    if iso is None:
        if device_id not in grace:
            return
        grace.pop(device_id, None)
    else:
        if grace.get(device_id) == iso:
            return
        grace[device_id] = iso
    restore_data[_GRACE_STORAGE_KEY] = grace
    log_debug("--- GRACE RESTORE ---: device=%s until=%s", device_id, iso)
    await _save_restore_data(hass, config_entry, restore_data)


async def load_grace_state(hass: HomeAssistant, config_entry: ConfigEntry) -> dict[str, datetime]:
    """Return ``{device_id: datetime}`` for all persisted grace deadlines.

    Malformed or expired-by-format entries are silently dropped; callers should
    additionally check ``deadline > now`` before applying.
    """
    restore_data = await _load_restore_data(hass, config_entry)
    raw = restore_data.get(_GRACE_STORAGE_KEY, {}) or {}
    out: dict[str, datetime] = {}
    for device_id, iso in raw.items():
        try:
            out[device_id] = datetime.fromisoformat(iso)
        except (TypeError, ValueError):
            log_debug("[grace] dropping malformed entry %s=%r", device_id, iso)
    return out


def serialize_override(ov: dict) -> dict:
    """A manual / timed override as JSON-safe data — the one definition of its stored shape."""
    since = ov.get("since")
    until = ov.get("until")
    return {
        "since": since.isoformat() if isinstance(since, datetime) else None,
        "state": bool(ov.get("state")),
        "until": until.isoformat() if isinstance(until, datetime) else None,
        "ignore_battery": bool(ov.get("ignore_battery")),
        "timer_minutes": ov.get("timer_minutes"),
    }


def deserialize_override(raw) -> dict | None:
    """Inverse of :func:`serialize_override`; None when the entry is malformed."""
    try:
        entry = {"since": datetime.fromisoformat(raw["since"]), "state": bool(raw["state"])}
    except (TypeError, ValueError, KeyError):
        return None
    # Timed-run fields are optional (older stored overrides won't have them).
    until_iso = raw.get("until")
    if until_iso:
        try:
            entry["until"] = datetime.fromisoformat(until_iso)
            entry["ignore_battery"] = bool(raw.get("ignore_battery"))
            if raw.get("timer_minutes") is not None:
                entry["timer_minutes"] = int(raw["timer_minutes"])
        except (TypeError, ValueError):
            pass  # keep the base manual_on, drop the unparsable timer fields
    return entry


@_serialized
async def persist_manual_overrides(
    hass: HomeAssistant, config_entry: ConfigEntry, overrides: dict
) -> None:
    """Persist the sticky manual-control overrides so they survive a HA restart.

    ``overrides`` is ``entry_data["manual_overrides"]`` = ``{device_id: {"since": datetime,
    "state": bool}}``. The ``since`` datetime is stored as ISO text. Idempotent — a no-op
    when the serialized form already matches what is stored.
    """
    serial = {did: serialize_override(ov) for did, ov in (overrides or {}).items()}
    restore_data = await _load_restore_data(hass, config_entry)
    if restore_data.get(_MANUAL_STORAGE_KEY) == serial:
        return
    restore_data[_MANUAL_STORAGE_KEY] = serial
    log_debug("--- MANUAL RESTORE ---: saving %d override(s)", len(serial))
    await _save_restore_data(hass, config_entry, restore_data)


async def load_manual_overrides(hass: HomeAssistant, config_entry: ConfigEntry) -> dict:
    """Return ``{device_id: {"since": datetime, "state": bool}}`` from storage.

    Malformed entries are dropped. Callers apply the daily-rollover check themselves.
    """
    restore_data = await _load_restore_data(hass, config_entry)
    raw = restore_data.get(_MANUAL_STORAGE_KEY, {}) or {}
    out: dict = {}
    for did, ov in raw.items():
        entry = deserialize_override(ov)
        if entry is None:
            log_debug("[manual] dropping malformed override %s=%r", did, ov)
            continue
        out[did] = entry
    return out


@_serialized
async def persist_grid_restore(
    hass: HomeAssistant, config_entry: ConfigEntry, forced_off: dict, frozen: dict
) -> None:
    """Persist the require_grid gate's restore state so it survives a HA restart.

    ``forced_off`` = devices the gate cut (``{"at", "reason", "prev_mode"}``); ``frozen`` =
    manual/timed force-ons parked for the blackout. Kept only in memory, a restart during a
    blackout wiped them and the floor heating was never switched back on.
    """
    serial = {
        "forced_off": {
            did: {
                "at": m["at"].isoformat() if isinstance(m.get("at"), datetime) else None,
                "reason": m.get("reason"),
                "prev_mode": m.get("prev_mode"),
            }
            for did, m in (forced_off or {}).items()
        },
        "frozen": {did: serialize_override(ov) for did, ov in (frozen or {}).items()},
    }
    restore_data = await _load_restore_data(hass, config_entry)
    if restore_data.get(_GRID_STORAGE_KEY) == serial:
        return
    restore_data[_GRID_STORAGE_KEY] = serial
    await _save_restore_data(hass, config_entry, restore_data)


async def load_grid_restore(hass: HomeAssistant, config_entry: ConfigEntry) -> tuple[dict, dict]:
    """Return ``(forced_off, frozen)`` from storage; malformed entries are dropped."""
    restore_data = await _load_restore_data(hass, config_entry)
    raw = restore_data.get(_GRID_STORAGE_KEY, {}) or {}
    forced_off: dict = {}
    for did, m in (raw.get("forced_off") or {}).items():
        try:
            forced_off[did] = {
                "at": datetime.fromisoformat(m["at"]),
                "reason": m.get("reason"),
                "prev_mode": m.get("prev_mode"),
            }
        except (TypeError, ValueError, KeyError):
            log_debug("[require_grid] dropping malformed restore marker %s=%r", did, m)
    frozen: dict = {}
    for did, ov in (raw.get("frozen") or {}).items():
        entry = deserialize_override(ov)
        if entry is not None:
            frozen[did] = entry
    return forced_off, frozen


@_serialized
async def persist_on_time_state(hass: HomeAssistant, config_entry: ConfigEntry, on_time_state: dict) -> None:
    """Persist today's accumulated on-time per device (``on_time_day`` + ``on_time_accum_sec``)
    plus the start of any IN-PROGRESS session (``last_on_time``) so a HA restart mid-day
    doesn't reset the runtime sensor / ``max_on_time_per_day`` gate — including the time a
    device has been running continuously (which lives only in ``now - last_on_time`` until
    the session closes, so without this a long unbroken run is lost on restart).

    ``last_off_time``/``startup_until`` remain live bookkeeping a restart resets.
    ``last_on_time`` is restored only for a device still physically ON at restart, and only
    if it belongs to the same day (see ``_sync_initial_device_states``).
    """
    serial = {}
    for did, st in (on_time_state or {}).items():
        day = st.get("on_time_day")
        last_on = st.get("last_on_time")
        # on_time_day is only stamped on session CLOSE, so a device still in its first
        # ever (never-closed) session has day=None but an open last_on_time. Derive the day
        # from that start so the running session is still persisted (accum is 0 until close).
        if day is None:
            if isinstance(last_on, datetime):
                day = last_on.date()
            else:
                continue
        serial[did] = {
            "on_time_day": day.isoformat(),
            "on_time_accum_sec": float(st.get("on_time_accum_sec", 0.0) or 0.0),
        }
        # Only emit an in-progress session start when one is open — omitting it when absent
        # keeps the serialized form identical to pre-1.3.1 stores (idempotent, no churn).
        if isinstance(last_on, datetime):
            serial[did]["last_on_time"] = last_on.isoformat()
    restore_data = await _load_restore_data(hass, config_entry)
    if restore_data.get(_ON_TIME_STORAGE_KEY) == serial:
        return
    restore_data[_ON_TIME_STORAGE_KEY] = serial
    log_debug("--- ON-TIME RESTORE ---: saving %d device(s)", len(serial))
    await _save_restore_data(hass, config_entry, restore_data)


async def load_on_time_state(hass: HomeAssistant, config_entry: ConfigEntry) -> dict:
    """Return ``{device_id: {"on_time_day": date, "on_time_accum_sec": float,
    "last_on_time"?: datetime}}`` from storage.

    Malformed entries are dropped. A restored day older than "today" is harmless — the
    existing day-rollover check in ``_daily_on_time_sec``/``_accumulate_daily_on_time``
    resets it on first use. ``last_on_time`` is optional (absent in pre-1.3.1 stores) and
    is only *applied* by ``_sync_initial_device_states`` when the device is still ON.
    """
    restore_data = await _load_restore_data(hass, config_entry)
    raw = restore_data.get(_ON_TIME_STORAGE_KEY, {}) or {}
    out: dict = {}
    for did, st in raw.items():
        try:
            entry = {
                "on_time_day": date.fromisoformat(st["on_time_day"]),
                "on_time_accum_sec": float(st["on_time_accum_sec"]),
            }
        except (TypeError, ValueError, KeyError):
            log_debug("[on_time] dropping malformed entry %s=%r", did, st)
            continue
        last_on_iso = st.get("last_on_time")
        if last_on_iso:
            try:
                entry["last_on_time"] = datetime.fromisoformat(last_on_iso)
            except (TypeError, ValueError):
                pass  # keep the daily total, drop the unparsable session start
        out[did] = entry
    return out


@_serialized
async def persist_mode_state(
    hass: HomeAssistant, config_entry: ConfigEntry, entity_id: str, mode: str
) -> None:
    """Persist the mode state to storage (NOT config_entry.data)."""
    restore_data = await _load_restore_data(hass, config_entry)
    device_data = restore_data.get(entity_id, {})

    if device_data.get("last_mode") != mode:
        device_data["last_mode"] = mode
        restore_data[entity_id] = device_data
        log_debug("--- MODE RESTORE ---: Saving mode for %s: %s", entity_id, mode)
        await _save_restore_data(hass, config_entry, restore_data)


def _build_climate_target(base_entity: str, hvac_suffix: str | None) -> str:
    """Append the hvac mode suffix back to a climate entity for set_power_for_entity."""
    if hvac_suffix and base_entity.startswith(DOMAIN_CLIMATE + "."):
        return f"{base_entity}|{hvac_suffix}"
    return base_entity


def _is_proportional(device) -> bool:
    """Same rule as the v1.3.0 control_mode migration, so a device that somehow still lacks
    the key (it runs before anything reads config, but storage is user-editable) is
    classified the way the migration would have classified it."""
    mode = device.get(CONF_DEVICE_CONTROL_MODE)
    if mode is not None:
        return mode == CONTROL_MODE_PROPORTIONAL
    return bool(device.get(CONF_ESPHOME_MODE_SELECT_ENTITY))


async def _restore_relay(hass, device, restore_data, *, force: bool):
    """Apply the persisted state for a single device's relay entity.

    ``force`` skips the "already at desired state" check (used when an entity
    just came back from unavailable and we always want to assert the target).
    """
    base_entity, hvac_suffix = device_relay(device)
    if not base_entity:
        return False

    entity_data = restore_data.get(base_entity, {})
    percent = entity_data.get("last_percent")
    is_on = entity_data.get("_restore_on")
    target = _build_climate_target(base_entity, hvac_suffix)
    domain = base_entity.split(".")[0]
    state = hass.states.get(base_entity)

    # The level is only meaningful for proportional devices. The listener persists a
    # percent for EVERY entity (0/100 for relays and thermostats), and taking this branch for
    # them skipped the state check below — so every HA start re-commanded devices that were
    # already on. For a thermostat that is not harmless: "on" is sent as a set_hvac_mode,
    # which knocked a Tuya floor thermostat off its weekly program on every restart.
    if percent is not None and _is_proportional(device):
        log_info(f"[Restore] Setting percent {percent} for {target}")
        await set_power_for_entity(hass, target, percent)
        return True
    if is_on is None and percent is not None:
        is_on = percent > 0

    if is_on is None:
        if force:
            log_info(f"[Restore] No saved state for {base_entity}")
        return False

    currently_on = is_entity_on(domain, state) if state is not None else False

    # ``force`` re-asserts a target the device may have lost while unavailable. A thermostat
    # that came back already in the wanted on/off state has lost nothing, and re-sending
    # would only overwrite whatever mode it is running in.
    if is_on == currently_on and (not force or domain == DOMAIN_CLIMATE):
        return False

    log_info(f"[Restore] Setting {'ON' if is_on else 'OFF'} for {target}")
    await set_power_for_entity(hass, target, 100 if is_on else 0)
    return True


async def _restore_mode(hass, device, restore_data, *, force: bool):
    """Apply the persisted ESPHome mode for a single device's mode_select entity."""
    mode_select_entity = device.get(CONF_ESPHOME_MODE_SELECT_ENTITY)
    if not mode_select_entity:
        return False

    last_mode = restore_data.get(mode_select_entity, {}).get("last_mode")
    if not last_mode:
        return False

    state = hass.states.get(mode_select_entity)
    if not force and state and state.state == last_mode:
        return False

    log_info(f"[Restore] Setting mode {last_mode} for {mode_select_entity}")
    await set_mode_for_entity(hass, mode_select_entity, last_mode)
    return True


async def restore_entity_state(
    hass: HomeAssistant, config_entry: ConfigEntry, entity_id: str
) -> None:
    """Restore the persisted state for a single entity that just became available."""
    restore_data = await _load_restore_data(hass, config_entry)
    for device in config_entry.data.get(CONF_DEVICES, []):
        base_entity, _ = device_relay(device)
        if base_entity == entity_id:
            await _restore_relay(hass, device, restore_data, force=True)
        if device.get(CONF_ESPHOME_MODE_SELECT_ENTITY) == entity_id:
            await _restore_mode(hass, device, restore_data, force=True)


async def restore_all_devices(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Restore all devices after Home Assistant restart."""
    restore_data = await _load_restore_data(hass, config_entry)
    devices = config_entry.data.get(CONF_DEVICES, [])
    log_info("Found %d devices to check for restore state", len(devices))
    restored_any = False

    for device in devices:
        device_id = device.get(CONF_DEVICE_ID)
        log_info(f"Checking restore state for device_id: {device_id}")

        if await _restore_mode(hass, device, restore_data, force=False):
            restored_any = True
        if await _restore_relay(hass, device, restore_data, force=False):
            restored_any = True

    if not restored_any:
        log_info("No device states needed to be restored after restart.")
