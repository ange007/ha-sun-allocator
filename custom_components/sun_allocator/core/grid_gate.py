"""Require-grid gate: grid-presence verdict, settle clock and restore bookkeeping."""

from .entry_keys import (
    ED_GRID_RESTORE_PERSISTED,
    ED_GRID_BLOCKED,
    ED_GRID_FORCED_OFF,
    ED_GRID_LAST_VERDICT,
    ED_GRID_OK_SINCE,
    ED_GRID_SETTLE_NEEDED,
    ED_GRID_UNKNOWN_SINCE,
    ED_GRID_WEAK_SINCE,
)
from .logger import log_debug, log_warning
from .overrides import frozen_overrides, has_frozen, pop_frozen, thaw_frozen
from .device_restore import persist_grid_restore, serialize_override
from .entity_control import is_entity_on, turn_on_entity, turn_off_entity, device_relay
from .grid import grid_min_voltage, grid_return_voltage, grid_volts, volts_present
from homeassistant.const import STATE_UNKNOWN, STATE_UNAVAILABLE
from ..const import (
    CONF_AUTO_CONTROL_ENABLED,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_DEVICE_REQUIRE_GRID,
    DEFAULT_DEVICE_REQUIRE_GRID,
    CONF_GRID_VOLTAGE_SENSOR,
    UNAVAILABLE_CLEAR_GRACE_S,
    GRID_RESTORE_SETTLE_S,
    GRID_SENSOR_STABLE_S,
    GRID_WEAK_RETURN_S,
)


def _grid_ok_for_require(hass, cfg, entry_data, now) -> tuple[bool, str]:
    """Grid presence for the per-device ``require_grid`` safety gate → ``(ok, reason)``.

    Deliberately NOT the same call as ``_grid_available``: that one relaxes battery
    protection and so must fail CLOSED (no reading → no bypass). This gate *blocks a load*,
    so a sensor blip must not cut the heating — a brief unreadable sensor HOLDS the last
    verdict for ``UNAVAILABLE_CLEAR_GRACE_S``, and only a sustained loss is treated as a
    blackout. With no grid sensor configured the gate is disabled (you cannot require what
    you cannot measure).
    """
    sensor = cfg.get(CONF_GRID_VOLTAGE_SENSOR)
    if not sensor:
        return True, ""

    volts = grid_volts(hass.states.get(sensor))
    if volts is None:
        since = entry_data.get(ED_GRID_UNKNOWN_SINCE)
        if since is None:
            since = now
            entry_data[ED_GRID_UNKNOWN_SINCE] = since
        if (now - since).total_seconds() < UNAVAILABLE_CLEAR_GRACE_S:
            # Transient blip: hold the LAST verdict. Returning "present" here (as this used
            # to) opened the gate for the length of every sensor blip in the middle of a
            # blackout — inverters drop the reading for a few seconds while on battery.
            # Nothing known yet (fresh start) → don't shed the load.
            last = entry_data.get(ED_GRID_LAST_VERDICT)
            return tuple(last) if last else (True, "")
        # Sustained sensor loss → fail closed, but remember WHY: a sensor that keeps dropping
        # out must not be trusted again after a mere couple of minutes of readings.
        entry_data[ED_GRID_SETTLE_NEEDED] = GRID_SENSOR_STABLE_S
        return False, "Grid sensor unavailable"

    entry_data.pop(ED_GRID_UNKNOWN_SINCE, None)
    min_v = grid_min_voltage(cfg)
    last = entry_data.get(ED_GRID_LAST_VERDICT)
    was_present = last[0] if last else None
    if volts < min_v:
        entry_data.pop(ED_GRID_WEAK_SINCE, None)
    if volts_present(volts, min_v, was_present):
        entry_data.pop(ED_GRID_WEAK_SINCE, None)
        verdict = (True, "")
    elif volts >= min_v:
        # Above the threshold but below the return voltage. Hysteresis keeps a mains that
        # hovers around the threshold from flapping the device — but a weak grid can sit
        # here for hours, so holding >= the threshold for GRID_WEAK_RETURN_S also counts
        # as back. That window WAS continuous presence, so it seeds the settle clock too.
        weak_since = entry_data.setdefault(ED_GRID_WEAK_SINCE, now)
        if (now - weak_since).total_seconds() >= GRID_WEAK_RETURN_S:
            entry_data.pop(ED_GRID_WEAK_SINCE, None)
            entry_data[ED_GRID_OK_SINCE] = weak_since
            verdict = (True, "")
        else:
            verdict = (
                False, f"Grid unstable ({volts:.0f} V < {grid_return_voltage(min_v):.0f} V)"
            )
    else:
        verdict = (False, f"No grid ({volts:.0f} V < {min_v:.0f} V)")
        entry_data[ED_GRID_SETTLE_NEEDED] = GRID_RESTORE_SETTLE_S  # a real reading, normal settle
    entry_data[ED_GRID_LAST_VERDICT] = verdict
    return verdict


def _grid_settled(entry_data, grid_gate, now) -> bool:
    """True once the grid has been continuously present for ``GRID_RESTORE_SETTLE_S``.

    Mains coming back is rarely one clean edge — it flickers. Restoring on the first good
    reading would flap a heavy relay, so the clock restarts on every dropout.
    """
    if not grid_gate[0]:
        entry_data.pop(ED_GRID_OK_SINCE, None)
        return False
    since = entry_data.setdefault(ED_GRID_OK_SINCE, now)
    needed = entry_data.get(ED_GRID_SETTLE_NEEDED, GRID_RESTORE_SETTLE_S)
    return (now - since).total_seconds() >= needed


def _set_grid_blocked(entry_data, device_id, reason) -> None:
    """Flag that the gate is holding this device down RIGHT NOW (drives the UI status).

    Deliberately separate from the ``grid_forced_off`` restore marker: the marker outlives
    the blackout (it is what the settle-delayed restore keys off), so using it for the status
    would leave devices reading ``no_grid`` for minutes after the mains were back.
    """
    if device_id:
        entry_data.setdefault(ED_GRID_BLOCKED, {})[device_id] = reason or "No grid"


def _clear_grid_blocked(entry_data, device_id) -> None:
    """Drop the live block flag the moment the gate stops objecting."""
    if device_id:
        entry_data.get(ED_GRID_BLOCKED, {}).pop(device_id, None)


def _mark_grid_forced_off(entry_data, device_id, now, reason="", prev_mode=None) -> None:
    """Remember that WE cut this device, so the restore stays symmetric.

    No time limit on the restore: a "same logical day" rule left the floor off for three
    days after a blackout that merely started before the 06:00 boundary. Undoing our own
    cut is right whenever it happens — a thermostat goes back into its own program, and a
    stale manual intent is retired by the manual path's own daily rollover.
    ``prev_mode`` is the climate hvac_mode it was running in: restoring into any other
    mode changes the user's device — a Tuya thermostat taken from ``auto`` (its weekly
    program) to ``heat_cool`` flips to a fixed manual setpoint and the program never runs
    again.
    """
    if not device_id:
        return
    entry_data.setdefault(ED_GRID_FORCED_OFF, {})[device_id] = {
        "at": now,
        "reason": reason or "No grid",
        "prev_mode": prev_mode,
    }


def _may_restore_after_grid(entry_data, device_id) -> dict | None:
    """Pop our cut-marker and return it (None when this device was not cut by us)."""
    return entry_data.get(ED_GRID_FORCED_OFF, {}).pop(device_id, None)


def _thaw_grid_frozen_override(entry_data, device_id, now, grid_gate) -> None:
    """Put back the manual/timed force-on the grid gate froze, once the grid has settled.

    The auto-control case needs nothing else: with the gate open the device goes through
    normal evaluation again on this very cycle. Only the user's explicit choice has to be
    handed back, because the gate is what took it away.

    Also retires the restore marker once the grid has settled, even when there was no frozen
    override — otherwise a marker left by a plain auto-controlled device would never be
    cleared and would go on blocking future restores.
    """
    if not device_id:
        return
    if not has_frozen(entry_data, device_id) and device_id not in entry_data.get(ED_GRID_FORCED_OFF, {}):
        return
    if not _grid_settled(entry_data, grid_gate, now):
        return
    frozen = pop_frozen(entry_data, device_id)
    if not _may_restore_after_grid(entry_data, device_id) or frozen is None:
        return
    outcome = thaw_frozen(entry_data, device_id, frozen, now)
    if outcome == "superseded":
        return  # the user has chosen again since the blackout — do not overrule them
    until = frozen.get("until")
    if outcome == "expired":
        log_debug(f"[require_grid] {device_id}: frozen timed run expired during the outage")
        return
    log_warning(
        f"[require_grid] {device_id}: grid back — restoring the "
        f"{'timed' if until else 'manual'} force-on the gate had frozen"
    )


def _persist_grid_restore_if_changed(hass, config_entry, entry_data):
    """Persist the gate's restore markers + frozen force-ons when they changed.

    Returns the scheduled task (or None when nothing changed). Cheap: compared on the
    serialized form, so a quiet cycle writes nothing.
    """
    forced_off = entry_data.get(ED_GRID_FORCED_OFF, {})
    frozen = frozen_overrides(entry_data)
    snapshot = (
        {did: (m.get("at"), m.get("reason"), m.get("prev_mode")) for did, m in forced_off.items()},
        {did: serialize_override(ov) for did, ov in frozen.items()},
    )
    if snapshot == entry_data.get(ED_GRID_RESTORE_PERSISTED):
        return None
    entry_data[ED_GRID_RESTORE_PERSISTED] = snapshot
    return hass.async_create_task(
        persist_grid_restore(hass, config_entry, dict(forced_off), dict(frozen))
    )


async def _sweep_require_grid_offline(hass, entry_data, devices, grid_gate, now):
    """Cut — and later restore — ``require_grid`` devices the allocation loop never visits.

    A device with auto-control DISABLED is skipped by ``_initialize_run``, so the in-loop
    gate in ``_control_one_device`` can't protect it. That is exactly the "I drive this from
    the vendor app, just cut it when the mains die" setup, so the safety gate has to work
    independently of auto-control. Auto-control-enabled devices are left to the in-loop gate
    (which also clears their state and blocks the auto logic) so the relay is not commanded
    twice.

    Restoring is NOT general control of an opted-out device — it strictly undoes our own
    cut, and only when all four hold: the marker is ours, the device is still off (nobody
    re-enabled it meanwhile), and the grid has settled.
    Idempotent in both directions: only an entity reading ON is switched off, only one
    reading OFF is switched on.
    """
    opted_in = [
        d for d in devices if d.get(CONF_DEVICE_REQUIRE_GRID, DEFAULT_DEVICE_REQUIRE_GRID)
    ]
    if not opted_in:
        return  # nobody asked for the gate → leave entry_data completely untouched
    settled = _grid_settled(entry_data, grid_gate, now)
    for dev in opted_in:
        if dev.get(CONF_AUTO_CONTROL_ENABLED, False):
            continue  # handled by the in-loop gate
        relay_entity, hvac_mode = device_relay(dev)
        if not relay_entity or "." not in relay_entity:
            continue
        state = hass.states.get(relay_entity)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            continue
        device_id = dev.get(CONF_DEVICE_ID)
        is_on = is_entity_on(relay_entity.split(".")[0], state)

        if not grid_gate[0]:
            _set_grid_blocked(entry_data, device_id, grid_gate[1] or "No grid")
            if is_on:
                log_warning(
                    f"[require_grid] {dev.get(CONF_DEVICE_NAME, relay_entity)}: "
                    f"{grid_gate[1] or 'no grid'} — forcing OFF (auto-control is disabled, "
                    f"this is the standalone safety gate)"
                )
                await turn_off_entity(hass, relay_entity, dev.get(CONF_DEVICE_NAME, ""))
                _mark_grid_forced_off(
                    entry_data, device_id, now, grid_gate[1] or "No grid",
                    prev_mode=state.state if relay_entity.startswith("climate.") else None,
                )
            continue

        _clear_grid_blocked(entry_data, device_id)
        if is_on:
            # Somebody (the vendor app, the user) already brought it back: our cut is void.
            entry_data.get(ED_GRID_FORCED_OFF, {}).pop(device_id, None)
            continue
        # Grid is back and the device is still off. Wait out the settle window before
        # touching anything, so a flickering mains cannot flap the relay — the marker is
        # deliberately left in place until then.
        if not settled or not device_id:
            continue
        marker = _may_restore_after_grid(entry_data, device_id)
        if marker:
            # Back into the mode it was cut from; else the mode picked in the device form;
            # only then let turn_on_entity auto-detect.
            mode = marker.get("prev_mode") or hvac_mode
            log_warning(
                f"[require_grid] {dev.get(CONF_DEVICE_NAME, relay_entity)}: grid back — "
                f"restoring the device this gate switched off"
                + (f" (mode {mode})" if mode else "")
            )
            await turn_on_entity(hass, relay_entity, mode, dev.get(CONF_DEVICE_NAME, ""))
