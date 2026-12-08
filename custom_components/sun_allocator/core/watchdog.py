"""Watchdog for Sun Allocator."""

from datetime import timedelta

import homeassistant.util.dt as dt_util
from homeassistant.const import (
    STATE_UNKNOWN,
    STATE_UNAVAILABLE,
)

from .entry_keys import (
    ED_DEVICE_ON_STATE,
    ED_EXCESS_SENSOR_ID,
    ED_PROBE_HEADROOM_W,
    ED_PROBE_STATE,
    ED_WATCHDOG_ALERTED,
    ED_WATCHDOG_LAST_SEEN,
)
from .overrides import clear_all as clear_all_overrides
from .logger import log_error, log_info, log_warning
from .settings import WATCHDOG_STALE_AFTER_MINUTES
from .entity_control import device_relay, turn_off_entity
from .constants_internal import SUPPORTED_DOMAINS

from ..const import (
    CONF_DEVICE_NAME,
)

# Backward-compatible alias for the watchdog's own usage.
SUPPORTED_OFF_DOMAINS = SUPPORTED_DOMAINS


async def _enforce_all_off(hass, config_entry, reason: str):
    """Enforce all devices are turned off."""
    # Reset internal state tracking so hysteresis thresholds recalculate correctly on recovery
    entry_data = hass.data.get(config_entry.domain, {}).get(config_entry.entry_id, {})
    device_on_state = entry_data.get(ED_DEVICE_ON_STATE, {})
    for _device_id in device_on_state:
        device_on_state[_device_id] = False
    # Also clear manual overrides — watchdog takes priority over everything
    clear_all_overrides(entry_data)
    # Stand the probe down: drop any discovered headroom so it cannot re-inflate
    # the budget and re-enable devices while the fail-safe OFF is in force.
    entry_data[ED_PROBE_HEADROOM_W] = 0.0
    entry_data.pop(ED_PROBE_STATE, None)

    devices_cfg = config_entry.data.get("devices", [])
    for dev in devices_cfg:
        entity_id, _ = device_relay(dev)
        if not entity_id:
            continue

        # Validate entity_id format
        if "." not in entity_id:
            log_warning(f"Invalid entity_id format: {entity_id}")
            continue

        domain = entity_id.split(".")[0]
        if not domain:
            log_warning(f"Empty domain in entity_id: {entity_id}")
            continue

        if domain not in SUPPORTED_OFF_DOMAINS:
            log_warning(f"Watchdog: unsupported domain '{domain}' for {entity_id}, skipping")
            continue

        # The shared command bounds each call with a timeout and logs failures itself.
        # Devices are switched off one after another, so an unbounded call (as the
        # watchdog's private copy used to make) let one hung relay stall the fail-safe
        # and leave every device after it ON.
        await turn_off_entity(hass, entity_id, dev.get(CONF_DEVICE_NAME, ""))

    log_error(f"SunAllocator watchdog: fail-safe OFF enforced ({reason})")


async def watchdog_check(hass, config_entry):
    """Fail-safe OFF when the excess-power pipeline has genuinely DIED.

    ``watchdog_last_seen`` is refreshed by the excess sensor's state-change handler, which
    HA fires only when the value MOVES. A live sensor holding a steady value — 0 W all
    night with the PV dark, or a deadbanded flat reading during curtailment — would freeze
    that timestamp and trip a false fail-safe (forcing every device, including manual ones,
    OFF) exactly when nothing is wrong. So first re-derive liveness from the sensor's ACTUAL
    state: a readable numeric value means the pipeline is alive → refresh and return. Only a
    genuinely ``unavailable``/``unknown``/missing sensor (the real "inverter/integration
    died" signal — the MUST inverter marks its sensors unavailable on comms loss, which
    propagates to the excess sensor) is allowed to accrue staleness toward the fail-safe.
    """
    entry_data = hass.data[config_entry.domain][config_entry.entry_id]

    excess_sensor_id = entry_data.get(ED_EXCESS_SENSOR_ID)
    if excess_sensor_id:
        st = hass.states.get(excess_sensor_id)
        if st is not None and st.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            try:
                float(st.state)
            except (ValueError, TypeError):
                pass  # non-numeric → not a healthy reading; fall through to staleness
            else:
                entry_data[ED_WATCHDOG_LAST_SEEN] = dt_util.utcnow()
                if entry_data.get(ED_WATCHDOG_ALERTED):
                    entry_data[ED_WATCHDOG_ALERTED] = False
                    log_info(
                        "SunAllocator watchdog: excess sensor live again; normal operation resumed"
                    )
                return

    last_seen = entry_data.get(ED_WATCHDOG_LAST_SEEN)
    alerted = entry_data.get(ED_WATCHDOG_ALERTED, False)
    watchdog_stale_after = timedelta(minutes=WATCHDOG_STALE_AFTER_MINUTES)

    if not last_seen:
        return
    stale_for = dt_util.utcnow() - last_seen
    if stale_for > watchdog_stale_after:
        if not alerted:
            entry_data[ED_WATCHDOG_ALERTED] = True
            await _enforce_all_off(
                hass,
                config_entry,
                f"excess sensor stale for {int(stale_for.total_seconds())}s",
            )
    elif alerted:
        entry_data[ED_WATCHDOG_ALERTED] = False
        log_info("SunAllocator watchdog: data fresh again; normal operation resumed")
