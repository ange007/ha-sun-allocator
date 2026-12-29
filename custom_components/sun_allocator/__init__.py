"""The Sun Allocator integration."""

import asyncio
import re
import time
from datetime import timedelta

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
import homeassistant.util.dt as dt_util
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_UNKNOWN,
    STATE_UNAVAILABLE,
)

from .core.entry_keys import (
    ED_CONFIG,
    ED_DESIRED_MODES,
    ED_DEVICE_ON_STATE,
    ED_DEVICE_ON_TIME_STATE,
    ED_DEVICE_STATUS,
    ED_EXCESS_SENSOR_ID,
    ED_GRID_FORCED_OFF,
    ED_GRID_RESTORE_LOADED,
    ED_GRID_SETTLE_NEEDED,
    ED_INITIAL_PASS_TASK,
    ED_PENDING_EXCESS,
    ED_PROBE_BATTERY_HEALTHY,
    ED_PROBE_BATTERY_LOST_SINCE,
    ED_PROBE_HEADROOM_W,
    ED_PROBE_STATE,
    ED_PROCESS_EXCESS_POWER,
    ED_PROCESS_LOCK,
    ED_SKIP_RELOAD,
    ED_UNAVAILABLE_SINCE,
    ED_UNSUB_AUTO_CONTROL,
    ED_UNSUB_GRID_INITIAL,
    ED_UNSUB_GRID_SETTLE,
    ED_UNSUB_GRID_TRACKER,
    ED_UNSUB_HA_START,
    ED_UNSUB_INPUT_HEALTH,
    ED_UNSUB_MODE_LISTENER,
    ED_UNSUB_PROBE_TIMER,
    ED_UNSUB_RESTORE_LISTENER,
    ED_UNSUB_UPDATE_LISTENER,
    ED_UNSUB_WATCHDOG_TIMER,
    ED_WATCHDOG_ALERTED,
    ED_WATCHDOG_LAST_SEEN,
)
from .core.entity_control import set_mode_for_entity, device_relay, is_entity_on
from .core.logger import log_info, log_debug, log_warning, log_error
from .core.settings import LOG_STARTUP_DEVICES
from .core.device_restore import (
    persist_device_state,
    restore_entity_state,
    restore_all_devices,
    load_grace_state,
    load_manual_overrides,
    load_on_time_state,
    load_grid_restore,
    _load_restore_data,
)
from .core.services import handle_set_relay_mode, handle_set_relay_power, rebuild_device_index
from .core.migrations import ConfigEntryMigrator
from .core.mode_select import mode_select_state_listener
from .core.power_processor import process_excess_power, _read_battery_soc
from .core.overrides import restore_frozen, restore_manual
from .core.watchdog import watchdog_check
from .core import probe
from .core.timed_run import _trigger_reeval
from .core.grid import grid_min_voltage, grid_present, grid_volts
from .core.input_health import check_inputs, INPUT_HEALTH_CHECK_PERIOD_S
from .sensor.utils import get_sensor_state_safely

from .const import (
    DOMAIN,
    SERVICE_SET_RELAY_MODE,
    SERVICE_SET_RELAY_POWER,
    RELAY_MODE_OFF,
    RELAY_MODE_ON,
    RELAY_MODE_PROPORTIONAL,
    CONF_ESPHOME_MODE_SELECT_ENTITY,
    CONF_DEVICE_ENTITY,
    CONF_AUTO_CONTROL_ENABLED,
    CONF_GRID_VOLTAGE_SENSOR,
    GRID_RESTORE_SETTLE_S,
    UNAVAILABLE_CLEAR_GRACE_S,
    GRID_WEAK_RETURN_S,
    CONF_DEVICES,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_DEVICE_PRIORITY,
    CONF_DEVICE_CONTROL_MODE,
    CONF_POWER_ALLOCATION,
    CONF_CALCULATION_METHOD,
    DEFAULT_CALCULATION_METHOD,
    CALC_METHOD_MPPT,
    CONF_BATTERY_POWER,
    CONF_BATTERY_POWER_REVERSED,
    CONF_BATTERY_SHARING_SOC,
    PROBE_DWELL_S,
    PROBE_MAX_HEADROOM_W,
    PROBE_FORECAST_APPROACH_FRACTION,
    CONF_PROBE_BATTERY_ASSIST_W,
    DEFAULT_PROBE_BATTERY_ASSIST_W,
    CONF_SIM_ENABLED,
    CONF_SIM_OVERRIDE_BATTERY_POWER,
    CONF_SIM_BATTERY_POWER,
    DEFAULT_SIM_BATTERY_POWER,
    CONF_SIM_OVERRIDE_BATTERY_SOC,
    CONF_SIM_BATTERY_SOC,
    DEFAULT_SIM_BATTERY_SOC,
    DOMAIN_LIGHT,
    DOMAIN_SWITCH,
    DOMAIN_INPUT_BOOLEAN,
    DOMAIN_AUTOMATION,
    DOMAIN_SCRIPT,
    DOMAIN_CLIMATE,
    MAX_BRIGHTNESS,
    MAX_PERCENTAGE,
)

def _call_unsubscribers(entry_data: dict, keys: list[str]) -> None:
    """Invoke and clear any unsubscribe callbacks stored under the given keys."""
    for key in keys:
        unsub = entry_data.get(key)
        if not unsub:
            continue
        try:
            unsub()
        except Exception as exc:  # noqa: BLE001 — defensive; HA unsub never raises in practice
            log_error("Unsubscribe %s failed: %s", key, exc)
        entry_data[key] = None


SET_RELAY_MODE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(CONF_DEVICE_ID): cv.string,
        vol.Required("mode"): vol.In(
            [RELAY_MODE_OFF, RELAY_MODE_ON, RELAY_MODE_PROPORTIONAL]
        ),
    }
)

SET_RELAY_POWER_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(CONF_DEVICE_ID): cv.string,
        vol.Required("power"): vol.All(vol.Coerce(float), vol.Range(min=0, max=100)),
    }
)


async def _setup_entity_state_listeners(hass, config_entry, entry_data):
    """Setup listeners for entity state changes to persist and restore state."""

    async def _entity_state_listener(event):
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        if not new_state:
            return
        # DIAGNOSTIC source-attribution: log every real state transition of a controlled
        # entity together with its HA context, so an unexplained on/off can be traced to
        # WHERE it came from:
        #   user_id set    → a HA user / the UI toggled it,
        #   parent_id set  → another HA automation/script triggered it,
        #   both None      → the integration merely REPORTED the device's own change
        #                    (i.e. the device/cloud itself did it — Tuya schedule, the
        #                    thermostat/socket protection, a device countdown, etc.).
        # DEBUG-level: a per-transition audit trail kept for future "why did X switch?"
        # diagnosis (enable ``custom_components.sun_allocator: debug`` to surface it).
        if old_state is not None and new_state.state != old_state.state:
            ctx = getattr(event, "context", None)
            log_debug(
                "[source] %s: %s -> %s | user_id=%s parent_id=%s context_id=%s",
                entity_id, old_state.state, new_state.state,
                getattr(ctx, "user_id", None), getattr(ctx, "parent_id", None),
                getattr(ctx, "id", None),
            )
        try:
            percent = None
            is_on = None
            domain = entity_id.split(".")[0]
            if domain == DOMAIN_LIGHT:
                br = int(new_state.attributes.get("brightness", 0))
                percent = (br / MAX_BRIGHTNESS) * MAX_PERCENTAGE if br > 0 else 0
                is_on = is_entity_on(domain, new_state)
            elif domain in [
                DOMAIN_SWITCH,
                DOMAIN_INPUT_BOOLEAN,
                DOMAIN_AUTOMATION,
                DOMAIN_SCRIPT,
                DOMAIN_CLIMATE,
            ]:
                is_on = is_entity_on(domain, new_state)
                percent = 100 if is_on else 0
            await persist_device_state(
                hass, config_entry, entity_id, percent=percent, is_on=is_on
            )
        except (TypeError, ValueError, OSError) as exc:
            log_debug(f"[Persist] Error persisting state for {entity_id}: {exc}")

        was_unavailable = (old_state is None) or (
            old_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)
        )
        now_available = new_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
        now_unavailable = new_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)

        if now_unavailable:
            # Flap protection: do NOT wipe device_on_state / manual_overrides on a
            # transient blip — a WiFi/Modbus hiccup would otherwise lose the user's
            # force-on and flap the relay. Only stamp when the outage began; the control
            # loop clears state exactly once the outage exceeds UNAVAILABLE_CLEAR_GRACE_S
            # (see _clear_stale_unavailable in core/power_processor.py).
            for dev in config_entry.data.get(CONF_DEVICES, []):
                dev_entity_id, _ = device_relay(dev)
                if dev_entity_id and dev_entity_id == entity_id:
                    dev_id = dev.get(CONF_DEVICE_ID)
                    if dev_id:
                        entry_data.setdefault(ED_UNAVAILABLE_SINCE, {}).setdefault(
                            dev_id, new_state.last_changed
                        )

        if was_unavailable and now_available:
            # Recovered within (or after) grace: drop the outage stamp so the loop
            # stops counting. State/override were held, so control resumes seamlessly.
            for dev in config_entry.data.get(CONF_DEVICES, []):
                dev_entity_id, _ = device_relay(dev)
                if dev_entity_id == entity_id:
                    entry_data.get(ED_UNAVAILABLE_SINCE, {}).pop(dev.get(CONF_DEVICE_ID), None)
            await restore_entity_state(hass, config_entry, entity_id)

    relay_entities = set()
    mode_entities = set()
    for dev in config_entry.data.get(CONF_DEVICES, []):
        relay_entity, _ = device_relay(dev)
        mode_select_entity = dev.get(CONF_ESPHOME_MODE_SELECT_ENTITY)
        if relay_entity:
            relay_entities.add(relay_entity)
        if mode_select_entity:
            mode_entities.add(mode_select_entity)

    all_entities = list(relay_entities | mode_entities)
    if all_entities:
        entry_data[ED_UNSUB_RESTORE_LISTENER] = async_track_state_change_event(
            hass, all_entities, _entity_state_listener
        )


async def _setup_esphome_mode_tracking(hass, config_entry, entry_data):
    """Setup tracking and resyncing of ESPHome modes."""
    valid_modes = {RELAY_MODE_OFF, RELAY_MODE_ON, RELAY_MODE_PROPORTIONAL}
    desired_modes = {}
    select_entity_ids = []
    devices = config_entry.data.get(CONF_DEVICES, [])

    for dev in devices:
        entity = dev.get(CONF_ESPHOME_MODE_SELECT_ENTITY)
        if entity:
            select_entity_ids.append(entity)
            state = hass.states.get(entity)
            if state and state.state in valid_modes:
                desired_modes[entity] = state.state

    entry_data[ED_DESIRED_MODES] = desired_modes

    # Fallback: load persisted last_mode from Storage
    restore_data = await _load_restore_data(hass, config_entry)
    for dev in devices:
        entity = dev.get(CONF_ESPHOME_MODE_SELECT_ENTITY)
        if entity and entity not in desired_modes:
            persisted = restore_data.get(entity, {}).get("last_mode")
            if persisted in valid_modes:
                desired_modes[entity] = persisted

    if select_entity_ids:
        entry_data[ED_UNSUB_MODE_LISTENER] = async_track_state_change_event(
            hass,
            select_entity_ids,
            lambda event: mode_select_state_listener(
                hass, config_entry, event, desired_modes, select_entity_ids
            ),
        )

    for _entity_id in select_entity_ids:
        _state = hass.states.get(_entity_id)
        _desired = desired_modes.get(_entity_id)
        if (
            _desired
            and _state
            and _state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
            and _state.state != _desired
        ):
            log_debug("Re-applying desired mode %s to %s", _desired, _entity_id)
            await set_mode_for_entity(hass, _entity_id, _desired)


async def _queue_process_excess_power(hass, config_entry, entry_data, excess_power):
    """Serialize allocator runs and coalesce overlapping triggers.

    The excess sensor can fire several state changes in quick succession (e.g. a
    PV ramp). Running ``process_excess_power`` for every one wastes work — each run
    is O(devices) — and only the latest value matters. So:

    - If no run is in progress, run now, then drain any value that arrived while we
      ran (looping until none is pending). The loop's body re-acquires the lock each
      iteration so a concurrently-arriving trigger is handled correctly.
    - If a run is already in progress, just record the latest value in
      ``_pending_excess`` and return; the active runner will pick it up. Rapid bursts
      thus collapse into a single trailing run on the most recent value.
    """
    lock = entry_data.setdefault(ED_PROCESS_LOCK, asyncio.Lock())
    if lock.locked():
        entry_data[ED_PENDING_EXCESS] = excess_power
        return

    next_excess = excess_power
    while True:
        async with lock:
            try:
                await process_excess_power(hass, config_entry, next_excess)
            except (ValueError, TypeError) as exc:
                log_error(f"Error processing excess power value: {exc}")
            except Exception as exc:
                log_error(f"Unexpected error in process_excess_power: {exc}")
        # No await between lock release and this pop → no trigger can interleave here.
        pending = entry_data.pop(ED_PENDING_EXCESS, None)
        if pending is None:
            return
        next_excess = pending


async def _initial_pass_with_retry(hass, config_entry, entry_data, excess_sensor_id):
    """Perform an initial pass to set the state of the devices."""
    for i in range(3):
        initial_state = hass.states.get(excess_sensor_id)
        log_debug(
            "--- INITIAL PASS (attempt %d) ---: id=%s, state=%s",
            i + 1,
            excess_sensor_id,
            initial_state,
        )
        if initial_state and initial_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            try:
                excess_power = float(initial_state.state)
                entry_data[ED_WATCHDOG_LAST_SEEN] = dt_util.utcnow()
                entry_data[ED_WATCHDOG_ALERTED] = False
                await _queue_process_excess_power(
                    hass, config_entry, entry_data, excess_power
                )
                log_info(
                    "Initial pass successful for %s: %sW",
                    initial_state.entity_id,
                    excess_power,
                )
                return
            except (ValueError, TypeError):
                log_debug(
                    "Excess sensor state not numeric yet for initial pass: %s",
                    initial_state.state,
                )
            except Exception as exc:
                log_error("Unexpected error during initial pass: %s", exc)
        await asyncio.sleep(0.1 * (i + 1))
    log_warning("Failed to perform initial pass after multiple retries.")


# Per-device entity unique_id tail: "<device_uuid>_<suffix>". Hub sensors
# (e.g. "<entry>_excess") never match, so reconciliation can't touch them.
_DEVICE_UID_TAIL_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"_(?:power_percent|power|status|auto_control|manual_switch|timed_run|runtime|timer_remaining)$"
)


def _fix_power_percent_entity_ids(hass: HomeAssistant, config_entry: ConfigType) -> None:
    """Rename *_power_2 entities whose unique_id ends with _power_percent.

    When 'Power (%)' and 'Power' slugify identically HA appends '_2' to the
    power-percent entity_id. Fixing the translation to 'Power Percent' prevents
    new collisions; this one-time pass cleans up existing ones.
    """
    registry = er.async_get(hass)
    prefix = f"{config_entry.entry_id}_"
    for entity in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        uid = entity.unique_id or ""
        if not uid.startswith(prefix) or not uid.endswith("_power_percent"):
            continue
        if not entity.entity_id.endswith("_power_2"):
            continue
        new_id = entity.entity_id[: -len("_power_2")] + "_power_percent"
        if registry.async_get(new_id):
            log_debug("Skip rename %s → %s: target already occupied", entity.entity_id, new_id)
            continue
        registry.async_update_entity(entity.entity_id, new_entity_id=new_id)
        log_info("Renamed entity %s → %s (power_percent slug fix)", entity.entity_id, new_id)


def _cleanup_orphan_device_entities(hass: HomeAssistant, config_entry: ConfigType) -> None:
    """Remove per-device entities whose device_id is no longer in the config.

    Per-device unique_ids are ``{entry_id}_{device_id}_{suffix}`` and stable, but
    nothing previously removed them when a device was deleted, leaving orphans in
    the entity registry. This runs on setup/reload (a device removal reloads the
    entry), and only touches entities matching the per-device uuid pattern whose
    device_id is absent from the current devices list.
    """
    registry = er.async_get(hass)
    current_ids = {
        d.get(CONF_DEVICE_ID)
        for d in config_entry.data.get(CONF_DEVICES, [])
        if d.get(CONF_DEVICE_ID)
    }
    prefix = f"{config_entry.entry_id}_"
    removed = []
    for entity in er.async_entries_for_config_entry(registry, config_entry.entry_id):
        uid = entity.unique_id or ""
        if not uid.startswith(prefix):
            continue
        tail = uid[len(prefix):]
        if not _DEVICE_UID_TAIL_RE.match(tail):
            continue
        device_id = tail[:36]  # uuid4 is exactly 36 chars; suffix follows after "_"
        if device_id not in current_ids:
            registry.async_remove(entity.entity_id)
            removed.append(entity.entity_id)
    if removed:
        log_info("Removed %d orphaned device entities: %s", len(removed), removed)


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigType):
    """Set up SunAllocator from a config entry."""
    log_info(
        "--- COMPONENT SETUP ---: Loading entry. Data: %s",
        config_entry.data,
    )
    # Apply data migrations from older integration versions before anything reads
    # config_entry.data. Each migration is documented in core/migrations.py.
    await ConfigEntryMigrator(hass, config_entry).run()

    hass.data.setdefault(DOMAIN, {})
    entry_data = {
        ED_CONFIG: config_entry.data,
        ED_UNSUB_UPDATE_LISTENER: None,
        ED_UNSUB_AUTO_CONTROL: None,
        ED_UNSUB_GRID_TRACKER: None,
        ED_UNSUB_GRID_SETTLE: None,
        ED_UNSUB_GRID_INITIAL: None,
        # Seeded here (not only in setup_auto_control) because setup_auto_control
        # returns early when no device has auto-control on, yet the control loop
        # writes entry_data[CONF_POWER_ALLOCATION][device_id] unconditionally.
        CONF_POWER_ALLOCATION: {},
    }
    hass.data[DOMAIN][config_entry.entry_id] = entry_data
    rebuild_device_index(hass)

    devices = config_entry.data.get(CONF_DEVICES, [])
    if LOG_STARTUP_DEVICES:
        if devices:
            log_info("[Startup] Loaded %d devices from config:", len(devices))
            for dev in devices:
                log_info(
                    "[Startup] Device: id=%s, name=%s, mode=%s, entity=%s",
                    dev.get(CONF_DEVICE_ID),
                    dev.get(CONF_DEVICE_NAME),
                    dev.get(CONF_DEVICE_CONTROL_MODE),
                    dev.get(CONF_DEVICE_ENTITY),
                )
        else:
            log_info("[Startup] No devices loaded from config.")

    async def _on_ha_started(_):
        await restore_all_devices(hass, config_entry)
        _entry_data = hass.data[DOMAIN][config_entry.entry_id]
        if not _entry_data.get(ED_UNSUB_AUTO_CONTROL):
            log_info("Retrying auto-control setup after HA started (sensor was not ready at initial setup)")
            await setup_auto_control(hass, config_entry)

    unsub_ha_start = hass.bus.async_listen_once("homeassistant_started", _on_ha_started)
    entry_data[ED_UNSUB_HA_START] = unsub_ha_start

    # Drop entities for devices that no longer exist (a device removal reloads the
    # entry) before re-creating the current ones.
    _cleanup_orphan_device_entities(hass, config_entry)
    _fix_power_percent_entity_ids(hass, config_entry)

    await _setup_entity_state_listeners(hass, config_entry, entry_data)
    await hass.config_entries.async_forward_entry_setups(config_entry, ["sensor", "switch", "number"])

    root = hass.data[DOMAIN]
    root.setdefault("_entry_count", 0)
    root.setdefault("_services_registered", False)
    if not root["_services_registered"]:

        async def _handle_set_relay_mode(call):
            await handle_set_relay_mode(hass, call)

        async def _handle_set_relay_power(call):
            await handle_set_relay_power(hass, call)

        hass.services.async_register(
            DOMAIN, SERVICE_SET_RELAY_MODE, _handle_set_relay_mode,
            schema=SET_RELAY_MODE_SCHEMA,
        )
        hass.services.async_register(
            DOMAIN, SERVICE_SET_RELAY_POWER, _handle_set_relay_power,
            schema=SET_RELAY_POWER_SCHEMA,
        )
        root["_services_registered"] = True

    root["_entry_count"] = int(root.get("_entry_count", 0)) + 1

    await _setup_esphome_mode_tracking(hass, config_entry, entry_data)
    await setup_auto_control(hass, config_entry)

    entry_data[ED_UNSUB_UPDATE_LISTENER] = config_entry.add_update_listener(
        update_listener
    )

    return True


async def setup_auto_control(hass: HomeAssistant, config_entry: ConfigType):
    """Set up automatic control of the relay based on excess power."""
    log_info("--- SETUP AUTO CONTROL ---")
    entry_data = hass.data[DOMAIN][config_entry.entry_id]

    _call_unsubscribers(
        entry_data,
        [ED_UNSUB_AUTO_CONTROL, ED_UNSUB_WATCHDOG_TIMER, ED_UNSUB_PROBE_TIMER,
         ED_UNSUB_GRID_TRACKER, ED_UNSUB_GRID_SETTLE, ED_UNSUB_GRID_INITIAL],
    )

    # require_grid restore state survives a restart: devices the gate cut, and force-ons it
    # froze for the blackout. Loaded before the no-auto-control early return (the typical
    # require_grid device is vendor-driven) and only once per entry lifetime — this function
    # re-runs (auto-control switched on, HA-started retry) and must not clobber markers the
    # running loop has written since.
    if not entry_data.get(ED_GRID_RESTORE_LOADED):
        entry_data[ED_GRID_RESTORE_LOADED] = True
        forced_off, frozen = await load_grid_restore(hass, config_entry)
        if forced_off or frozen:
            entry_data.setdefault(ED_GRID_FORCED_OFF, {}).update(forced_off)
            restore_frozen(entry_data, frozen)
            log_info(
                "[require_grid] restored %d cut marker(s) and %d frozen force-on(s) after restart",
                len(forced_off), len(frozen),
            )

    # Grid tracking is wired up REGARDLESS of auto-control (note the early return below):
    # the per-device require_grid safety gate must fire promptly on a blackout even when the
    # integration otherwise leaves every device alone (vendor-app control). Without this the
    # enforcement would wait for the next excess-sensor change, which can be many minutes.
    grid_sensor = config_entry.data.get(CONF_GRID_VOLTAGE_SENSOR)
    if grid_sensor:
        min_grid_v = grid_min_voltage(config_entry.data)

        # The tracker's own view of the verdict, with the SAME hysteresis as the gate. A plain
        # threshold here would call 201 V "back" while the gate waits for 210 V — the rise to
        # 210 V would then not be a change for the tracker and nothing would run the restore.
        verdict = {"present": None}

        async def _run_allocator(_now=None):
            await _trigger_reeval(hass, config_entry, entry_data)

        def _arm(delay):
            entry_data[ED_UNSUB_GRID_SETTLE] = async_call_later(hass, delay, _run_allocator)

        async def _watch_weak_band(state):
            # Still "gone" for the gate, but at/above the plain threshold: a weak grid the gate
            # calls back after GRID_WEAK_RETURN_S. On entering the band run the loop once (so
            # the gate starts that clock) and arm a check for when it ends — with auto-control
            # off nothing else would, and the device would never come back.
            volts = grid_volts(state)
            in_band = volts is not None and volts >= min_grid_v
            if in_band and not verdict.get("weak_armed"):
                verdict["weak_armed"] = True
                _call_unsubscribers(entry_data, [ED_UNSUB_GRID_SETTLE])
                await _run_allocator()
                _arm(GRID_WEAK_RETURN_S + 5)
            elif not in_band:
                verdict["weak_armed"] = False

        async def handle_grid_change(event):
            # Only a CHANGE OF VERDICT triggers a run. A grid-voltage sensor ticks every
            # few seconds (231.2 → 231.4 → …); running the whole allocator on each reading
            # would multiply the loop rate ~10x and quietly shift every timing-sensitive
            # behaviour (debounce, probe dwell, retry throttle) for anyone who merely has
            # the sensor configured for the 1.3.1 manual bypass.
            was = verdict["present"]
            if was is None:
                was = grid_present(event.data.get("old_state"), min_grid_v)
            new = grid_present(event.data.get("new_state"), min_grid_v, was_present=was)
            if new is None:
                # Unreadable: not a verdict of its own (the gate holds its last one through a
                # blip). But if it stays unreadable the gate fails closed after the grace —
                # and with auto-control off nothing else would run the loop to apply that.
                if was is not None:
                    _call_unsubscribers(entry_data, [ED_UNSUB_GRID_SETTLE])
                    _arm(UNAVAILABLE_CLEAR_GRACE_S + 5)
                verdict["present"] = was
                return
            if new == was:
                verdict["present"] = new
                if new is False:
                    await _watch_weak_band(event.data.get("new_state"))
                return
            verdict["present"] = new
            verdict["weak_armed"] = False
            _call_unsubscribers(entry_data, [ED_UNSUB_GRID_SETTLE])
            await _run_allocator()
            if new is True:
                # The restore is deliberately delayed (GRID_RESTORE_SETTLE_S, longer after a
                # sensor-outage cut), and for a vendor-driven install this listener is the
                # ONLY thing that ever runs the loop — the probe/watchdog timers live past the
                # early return below. Without this one-shot the device would stay off.
                _arm(entry_data.get(ED_GRID_SETTLE_NEEDED, GRID_RESTORE_SETTLE_S) + 5)

        entry_data[ED_UNSUB_GRID_TRACKER] = async_track_state_change_event(
            hass, [grid_sensor], handle_grid_change
        )
        # Evaluate once shortly after setup: a HA restart during a blackout would otherwise
        # leave a require_grid device running on battery until the mains happened to flip.
        entry_data[ED_UNSUB_GRID_INITIAL] = async_call_later(hass, 60, _run_allocator)
        log_info("Tracking grid sensor for the require_grid gate: %s", grid_sensor)

    # Raise a Repairs issue when a configured input sensor disappears. Runs even with
    # no auto-controlled device, since the sensors and the excess still depend on it.
    async def _input_health_tick(now):
        check_inputs(
            hass, config_entry.entry_id, entry_data, config_entry.data, time.time()
        )

    entry_data[ED_UNSUB_INPUT_HEALTH] = async_track_time_interval(
        hass, _input_health_tick, timedelta(seconds=INPUT_HEALTH_CHECK_PERIOD_S)
    )

    devices = config_entry.data.get(CONF_DEVICES, [])
    auto_control_devices = [
        dev for dev in devices if dev.get(CONF_AUTO_CONTROL_ENABLED, False)
    ]
    if not auto_control_devices:
        log_debug("No devices with auto-control enabled")
        return

    auto_control_devices.sort(
        key=lambda dev: int(dev.get(CONF_DEVICE_PRIORITY, 50)), reverse=True
    )
    log_debug(f"Setting up auto-control for {len(auto_control_devices)} devices")

    power_allocation = {}
    for device in auto_control_devices:
        device_id = device.get(CONF_DEVICE_ID)
        if device_id:
            power_allocation[device_id] = 0
    entry_data[CONF_POWER_ALLOCATION] = power_allocation

    # Seed device_on_time_state with persisted startup-grace deadlines so a HA
    # restart inside the grace window doesn't accidentally turn devices off.
    grace_state = await load_grace_state(hass, config_entry)
    now_utc = dt_util.utcnow()
    if grace_state:
        device_on_time_state = entry_data.setdefault(ED_DEVICE_ON_TIME_STATE, {})
        for device_id, deadline in grace_state.items():
            # dt_util.utcnow() is offset-aware; deadline is also offset-aware (saved
            # via dt_util.now() through power_processor's `now` argument). If a
            # legacy naive datetime sneaks in, treat it as expired and skip.
            if deadline.tzinfo is None or deadline <= now_utc:
                continue
            device_on_time_state.setdefault(device_id, {})["startup_until"] = deadline
            log_info(
                "[grace] Restored startup grace for %s until %s (%.0fs remaining)",
                device_id, deadline, (deadline - now_utc).total_seconds(),
            )

    # Restore sticky manual-control overrides so a HA restart doesn't drop a
    # manual_active/manual_off choice (the daily-rollover clear still applies at runtime).
    manual_overrides = await load_manual_overrides(hass, config_entry)
    if manual_overrides:
        restore_manual(entry_data, manual_overrides)
        log_info("[manual] Restored %d manual override(s) after restart", len(manual_overrides))

    # Restore today's accumulated on-time per device so a restart mid-day doesn't reset
    # the runtime sensor / max_on_time_per_day gate to 0. A device still physically running
    # across the restart gets a fresh in-progress session seeded on top of this total —
    # see _sync_initial_device_states.
    on_time_restored = await load_on_time_state(hass, config_entry)
    if on_time_restored:
        device_on_time_state = entry_data.setdefault(ED_DEVICE_ON_TIME_STATE, {})
        for device_id, st in on_time_restored.items():
            device_on_time_state.setdefault(device_id, {}).update(st)
        log_info("[on_time] Restored today's on-time total for %d device(s)", len(on_time_restored))

    watchdog_period = timedelta(seconds=60)
    entry_data[ED_WATCHDOG_LAST_SEEN] = dt_util.utcnow()
    entry_data[ED_WATCHDOG_ALERTED] = False

    async def _watchdog_timer_callback(now):
        await watchdog_check(hass, config_entry)

    entry_data[ED_UNSUB_WATCHDOG_TIMER] = async_track_time_interval(
        hass, _watchdog_timer_callback, watchdog_period
    )

    entry_data[ED_PROCESS_EXCESS_POWER] = process_excess_power

    entry_data.setdefault(ED_PROCESS_LOCK, asyncio.Lock())

    async def handle_state_change(event):
        new_state = event.data.get("new_state") if hasattr(event, "data") else None
        if not new_state or new_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return
        entry_data[ED_WATCHDOG_LAST_SEEN] = dt_util.utcnow()
        entry_data[ED_WATCHDOG_ALERTED] = False
        try:
            excess_power = float(new_state.state)
        except (ValueError, TypeError) as exc:
            log_error(f"Error processing excess power value: {exc}")
            return
        await _queue_process_excess_power(hass, config_entry, entry_data, excess_power)

    registry = er.async_get(hass)
    excess_sensor_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{config_entry.entry_id}_excess"
    )

    if not excess_sensor_id:
        log_warning(
            "Excess sensor not found in entity registry (looked for unique_id=%s_excess). "
            "Will retry after homeassistant_started event.",
            config_entry.entry_id,
        )
        return

    log_info("Tracking excess sensor: %s", excess_sensor_id)
    # Let the watchdog re-derive liveness straight from the sensor's own state (a flat
    # numeric value at night is alive, not stale) instead of only the change-driven timestamp.
    entry_data[ED_EXCESS_SENSOR_ID] = excess_sensor_id
    entry_data[ED_UNSUB_AUTO_CONTROL] = async_track_state_change_event(
        hass, [excess_sensor_id], handle_state_change
    )

    async def _probe_timer_callback(now):
        """Periodic probe tick (mppt_probe): grow/back-off the headroom budget by
        watching the battery, then re-allocate when it changes.

        Runs on its own timer because during curtailment the excess sensor is
        ~stable (deadbanded) and would not trigger the state-change path. Reads
        RAW battery/SOC sensors, not the excess sensor's (frozen) attributes.
        """
        cfg = config_entry.data

        # Respect the watchdog fail-safe: while the excess sensor is stale the
        # watchdog has forced everything OFF. The probe must NOT re-enable devices
        # — release the headroom and stand down until data is fresh again.
        if entry_data.get(ED_WATCHDOG_ALERTED):
            if entry_data.get(ED_PROBE_HEADROOM_W):
                entry_data[ED_PROBE_HEADROOM_W] = 0.0
            entry_data.pop(ED_PROBE_STATE, None)
            return

        method = cfg.get(CONF_CALCULATION_METHOD, DEFAULT_CALCULATION_METHOD)
        reversed_ = cfg.get(CONF_BATTERY_POWER_REVERSED, False)
        sim = cfg.get(CONF_SIM_ENABLED)
        net_charge = 0.0
        battery_readable = True
        if sim and cfg.get(CONF_SIM_OVERRIDE_BATTERY_POWER):
            # Mirror the excess sensor's simulation overrides so the probe's
            # feedback loop sees the same (simulated) world, not live hardware.
            net_charge = probe.battery_net_charge_w(
                float(cfg.get(CONF_SIM_BATTERY_POWER, DEFAULT_SIM_BATTERY_POWER)),
                reversed_,
            )
        else:
            bp_entity = cfg.get(CONF_BATTERY_POWER)
            if bp_entity:
                value, battery_readable = get_sensor_state_safely(
                    hass, bp_entity, "Battery Power"
                )
                if battery_readable:
                    net_charge = probe.battery_net_charge_w(value, reversed_)
        # Without a battery reading there is nothing to validate the headroom against.
        lost_before = entry_data.get(ED_PROBE_BATTERY_LOST_SINCE)
        battery_state, lost_since = probe.battery_reading_state(
            battery_readable, lost_before, now.timestamp(), UNAVAILABLE_CLEAR_GRACE_S
        )
        entry_data[ED_PROBE_BATTERY_LOST_SINCE] = lost_since
        if sim and cfg.get(CONF_SIM_OVERRIDE_BATTERY_SOC):
            soc = float(cfg.get(CONF_SIM_BATTERY_SOC, DEFAULT_SIM_BATTERY_SOC))
        else:
            soc = _read_battery_soc(hass, cfg)
        # Probe uses its OWN battery-assist tolerance (how much battery draw it
        # accepts to keep a probe-driven load running), kept separate from the
        # strict base excess guard so a self-modulating load (AC) runs steadily
        # instead of cycling on minor compressor-peak dips.
        assist_w = cfg.get(
            CONF_PROBE_BATTERY_ASSIST_W, DEFAULT_PROBE_BATTERY_ASSIST_W
        )
        # Read the excess sensor's diagnostic attributes:
        #  - pmax: nameplate Pmax → headroom ceiling (STABLE, auto-scales to any
        #    inverter; the probe can never get more solar than the array can make).
        #  - untapped (current_max_power − pv_power): the live curtailed-headroom
        #    estimate, used as the start-gate so the probe won't chase a load far
        #    bigger than the plausible surplus. Valid while a device is OFF.
        #  - forecast_untapped (max(0, forecast − pv)): when a PV-production
        #    forecast is configured, the probe's growth TARGET — it grows toward the
        #    forecast and the battery validates it, instead of probing blind.
        max_headroom = PROBE_MAX_HEADROOM_W
        untapped = None
        forecast_untapped = None
        ex_state = hass.states.get(excess_sensor_id)
        if ex_state is not None:
            try:
                max_headroom = float(ex_state.attributes.get("pmax"))
            except (TypeError, ValueError):
                pass
            try:
                cmax = float(ex_state.attributes.get("current_max_power"))
                pvp = float(ex_state.attributes.get("pv_power"))
                untapped = max(0.0, cmax - pvp)
            except (TypeError, ValueError):
                untapped = None
            try:
                forecast_untapped = float(ex_state.attributes.get("forecast_untapped_w"))
            except (TypeError, ValueError):
                forecast_untapped = None
        # Start-gate basis: under curtailment the MPPT `untapped` (cmp − pv) collapses
        # to near-zero — the very underestimate Phase D exists to bypass — which would
        # gate every large load out (a 700 W AC vs 3 × 43 W). When a forecast is present
        # use the larger of the two as the plausible-headroom basis so the start-gate
        # trusts the forecast (battery-validated downstream), not the curtailed estimate.
        gate_untapped = untapped
        if forecast_untapped is not None:
            gate_untapped = (
                forecast_untapped
                if untapped is None
                else max(untapped, forecast_untapped)
            )
        has_target = probe.growth_target_present(
            entry_data.get(ED_DEVICE_STATUS, {}).values(), untapped_w=gate_untapped
        )
        # A forecast both guides mppt_probe (sets the target) AND enables probe-style
        # growth in the cautious `mppt` method. The headroom feeds the speculative
        # extra_pool only (gated per device by allow_probe), so opt-out loads always
        # stay on the cautious excess — the forecast never lifts the published value.
        forecast_present = forecast_untapped is not None
        enabled = probe.is_probe_enabled(method) or (
            method == CALC_METHOD_MPPT and forecast_present
        )
        target = probe.forecast_target_w(forecast_untapped, max_headroom)
        # Watts of probe-eligible load already running: the probe floors its budget to
        # this so a device adopted from manual control (or held through an excess dip)
        # is never dropped to be rediscovered — the running load is the measured ceiling.
        floor_w = probe.running_controllable_floor_w(
            entry_data.get(ED_DEVICE_STATUS, {}), entry_data.get(ED_DEVICE_ON_STATE, {})
        )
        if battery_state == probe.BATTERY_READING_LOST and enabled:
            enabled = False
            if entry_data.get(ED_PROBE_HEADROOM_W):
                log_warning(
                    "[probe] battery power sensor unreadable for over %.0f s — releasing "
                    "%.0f W of probe headroom",
                    UNAVAILABLE_CLEAR_GRACE_S,
                    float(entry_data[ED_PROBE_HEADROOM_W]),
                )
        if battery_state == probe.BATTERY_READING_HOLD:
            new_state = entry_data.get(ED_PROBE_STATE) or probe.initial_state()
        else:
            new_state = probe.plan_headroom(
                enabled=enabled,
                has_target=has_target,
                battery_soc=soc,
                net_charge_w=net_charge,
                discharge_tolerance_w=assist_w,
                sharing_soc=cfg.get(CONF_BATTERY_SHARING_SOC, 0),
                state=entry_data.get(ED_PROBE_STATE),
                now_ts=now.timestamp(),
                max_headroom_w=max_headroom,
                target_w=target,
                approach_fraction=PROBE_FORECAST_APPROACH_FRACTION,
                floor_w=floor_w,
            )
        entry_data[ED_PROBE_STATE] = new_state
        prev = float(entry_data.get(ED_PROBE_HEADROOM_W, 0.0) or 0.0)
        entry_data[ED_PROBE_HEADROOM_W] = new_state["headroom_w"]
        # Cache battery health for the allocator's race-free floor (see
        # process_excess_power): a manual→auto transition allocates before the next
        # probe tick, so the allocator re-applies the running-load floor itself, but
        # only while the probe is active and the battery is not discharging.
        # Through a short dropout of the battery sensor the last verdict stands.
        if battery_state != probe.BATTERY_READING_HOLD:
            entry_data[ED_PROBE_BATTERY_HEALTHY] = (
                bool(enabled) and net_charge >= -assist_w
            )

        # Always re-run allocation on this periodic tick — NOT only when the headroom
        # changed. The excess sensor's write-deadband can leave excess stable for a
        # long time, and allocation is otherwise triggered only by an excess state
        # change; without a periodic run the device status freezes and stale refusals
        # (an entity that was unavailable at restart, a schedule window that opened)
        # never clear, and a load can stay on draining the battery. Re-running is
        # cheap: device commands are skipped when the entity is already in the
        # desired state. The watchdog-alerted early-return above still protects the
        # fail-safe.
        state = hass.states.get(excess_sensor_id)
        excess_val = 0.0
        if state and state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            try:
                excess_val = float(state.state)
            except (ValueError, TypeError):
                excess_val = 0.0
        if new_state["headroom_w"] != prev:
            log_debug(
                "[probe] headroom %.0f -> %.0f W (net=%.0f soc=%s tgt=%s has_target=%s)",
                prev, new_state["headroom_w"], net_charge, soc, target, has_target,
            )
        await _queue_process_excess_power(hass, config_entry, entry_data, excess_val)

    # Start the probe from a clean slate on every (re)setup so a stale headroom or
    # ceiling from a previous session/method can't inflate the first allocation.
    entry_data[ED_PROBE_HEADROOM_W] = 0.0
    entry_data.pop(ED_PROBE_STATE, None)
    entry_data.pop(ED_PROBE_BATTERY_LOST_SINCE, None)
    entry_data[ED_UNSUB_PROBE_TIMER] = async_track_time_interval(
        hass, _probe_timer_callback, timedelta(seconds=PROBE_DWELL_S)
    )

    entry_data[ED_INITIAL_PASS_TASK] = hass.async_create_task(
        _initial_pass_with_retry(hass, config_entry, entry_data, excess_sensor_id)
    )

    log_info(f"Auto-control set up for {len(auto_control_devices)} devices")


async def update_listener(hass: HomeAssistant, config_entry: ConfigType):
    """Handle options update."""
    entry_data = hass.data.get(DOMAIN, {}).get(config_entry.entry_id, {})
    # Keep cached config in sync with the latest entry data so the device index
    # rebuild and switch-sync paths see the new values without a reload.
    if isinstance(entry_data, dict):
        entry_data[ED_CONFIG] = config_entry.data
    rebuild_device_index(hass)
    if entry_data.pop(ED_SKIP_RELOAD, False):
        log_debug("--- UPDATE LISTENER ---: skipping reload (switch sync)")
        return
    log_debug("--- UPDATE LISTENER ---: Entry updated. Data: %s", config_entry.data)
    await hass.config_entries.async_reload(config_entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigType):
    """Unload a config entry."""
    await hass.config_entries.async_forward_entry_unload(config_entry, "sensor")
    await hass.config_entries.async_forward_entry_unload(config_entry, "switch")
    await hass.config_entries.async_forward_entry_unload(config_entry, "number")

    entry_data = hass.data[DOMAIN][config_entry.entry_id]

    _call_unsubscribers(
        entry_data,
        [
            ED_UNSUB_UPDATE_LISTENER,
            ED_UNSUB_AUTO_CONTROL,
            ED_UNSUB_MODE_LISTENER,
            ED_UNSUB_WATCHDOG_TIMER,
            ED_UNSUB_PROBE_TIMER,
            ED_UNSUB_GRID_TRACKER,
            ED_UNSUB_GRID_SETTLE,
            ED_UNSUB_GRID_INITIAL,
            ED_UNSUB_INPUT_HEALTH,
            ED_UNSUB_RESTORE_LISTENER,
            ED_UNSUB_HA_START,
        ],
    )
    if entry_data.get(ED_INITIAL_PASS_TASK):
        entry_data[ED_INITIAL_PASS_TASK].cancel()
        try:
            await entry_data[ED_INITIAL_PASS_TASK]
        except asyncio.CancelledError:
            pass

    root = hass.data.get(DOMAIN, {})
    root.pop(config_entry.entry_id, None)
    rebuild_device_index(hass)

    try:
        root["_entry_count"] = max(0, int(root.get("_entry_count", 1)) - 1)
    except (TypeError, ValueError):
        root["_entry_count"] = 0

    if root.get("_entry_count", 0) == 0 and root.get("_services_registered"):
        hass.services.async_remove(DOMAIN, SERVICE_SET_RELAY_MODE)
        hass.services.async_remove(DOMAIN, SERVICE_SET_RELAY_POWER)
        root["_services_registered"] = False

    return True
