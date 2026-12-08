"""On/off decision and timing gates: hysteresis/debounce, max-on-time, startup reserve."""

import datetime as dt_stdlib

from .logger import log_debug
from .settings import COUNTER_DEBOUNCE_FRACTION
from .device_restore import persist_grace_state
from .device_timing import _close_on_time_session, _daily_on_time_sec
from ..const import (
    KEY_STARTUP_GRACE_PERIOD,
    DEFAULT_STARTUP_GRACE_PERIOD,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_DEVICE_MIN_EXPECTED_W,
    CONF_HYSTERESIS_W,
    DEFAULT_HYSTERESIS_W,
    CONF_DEVICE_DEBOUNCE_TIME,
    DEFAULT_DEBOUNCE_TIME,
    DEFAULT_DAILY_RESET_TIME,
    CONF_DEVICE_MAX_ON_TIME_PER_DAY,
)


def _apply_max_on_time_gate(
    device, device_id, is_active, prev_on, device_on_time_state, now, status_entry,
    reset_time=DEFAULT_DAILY_RESET_TIME,
) -> bool:
    """Block (and turn off) a device that has hit its daily on-time budget.

    ``max_on_time_per_day`` is in minutes; 0 disables the limit. Unlike the SOC
    gate this also forces a RUNNING device off once the budget is exhausted, mirroring
    schedule filtering. The accumulator resets on the ``reset_time`` logical-day boundary.
    """
    max_minutes = float(device.get(CONF_DEVICE_MAX_ON_TIME_PER_DAY, 0) or 0)
    if max_minutes <= 0:
        return is_active
    on_sec = _daily_on_time_sec(device_on_time_state, device_id, now, currently_on=prev_on,
                                reset_time=reset_time)
    if on_sec >= max_minutes * 60.0:
        status_entry["refusal_reasons"].append(
            f"Daily on-time limit reached: {on_sec / 60.0:.0f}min >= {max_minutes:.0f}min"
        )
        log_debug(
            f"[max_on_time] Blocking {device.get(CONF_DEVICE_NAME)}: "
            f"{on_sec / 60.0:.0f}min >= {max_minutes:.0f}min today"
        )
        if prev_on:
            # We force a running device off here, bypassing _apply_min_on_time's
            # turn-off branch — so close the session now, otherwise it would go
            # uncounted and the device could immediately restart.
            _close_on_time_session(device_on_time_state, device_id, now, reset_time)
        return False
    return is_active


def _calculate_device_state(
    device, excess_power, device_on_state, device_debounce_state, cfg, now
):
    """Calculate the desired state (on/off) for a device based on power, hysteresis, and debounce."""
    device_id = device.get(CONF_DEVICE_ID)
    device_name = device.get(CONF_DEVICE_NAME)

    min_expected_w = float(device.get(CONF_DEVICE_MIN_EXPECTED_W, 0) or 0)
    hysteresis_w = float(cfg.get(CONF_HYSTERESIS_W, DEFAULT_HYSTERESIS_W))

    on_threshold = min_expected_w
    off_threshold = max(0.0, min_expected_w - hysteresis_w)

    prev_on = bool(device_on_state.get(device_id, False))
    is_active_candidate = excess_power >= (off_threshold if prev_on else on_threshold)

    log_debug(f"Device {device_name}: excess_power={excess_power}, on_threshold={on_threshold}, off_threshold={off_threshold}, prev_on={prev_on}, is_active_candidate={is_active_candidate}")

    debounce_time_s = device.get(CONF_DEVICE_DEBOUNCE_TIME, DEFAULT_DEBOUNCE_TIME)

    if device_id not in device_debounce_state:
        log_debug(f"Device {device_name}: Initializing new debounce state")
        device_debounce_state[device_id] = {"candidate_state": None, "state_change_time": None, "counter_debounce_start": None}

    debounce_info = device_debounce_state[device_id]
    log_debug(f"Device {device_name}: Current debounce info: {debounce_info}")

    if debounce_time_s == 0:
        is_active = is_active_candidate
        device_on_state[device_id] = is_active
        log_debug(f"Device {device_name}: No debounce needed, setting state to {is_active}")
    else:
        is_active = prev_on

        if debounce_info["state_change_time"] is None:
            # No debounce active
            if is_active_candidate != prev_on:
                log_debug(f"Device {device_name}: Starting debounce timer {prev_on} -> {is_active_candidate}")
                debounce_info["candidate_state"] = is_active_candidate
                debounce_info["state_change_time"] = now
                debounce_info["counter_debounce_start"] = None
                device_debounce_state[device_id] = debounce_info
            device_on_state[device_id] = prev_on
        else:
            # Debounce is active
            debounce_elapsed = (now - debounce_info["state_change_time"]).total_seconds()

            if is_active_candidate == prev_on:
                # Signal reverted to original state — use counter-debounce to avoid
                # cancelling on brief power fluctuations (e.g., kettle cycling)
                if debounce_info.get("counter_debounce_start") is None:
                    log_debug(f"Device {device_name}: Signal reversed, starting counter-debounce")
                    debounce_info["counter_debounce_start"] = now
                else:
                    counter_elapsed = (now - debounce_info["counter_debounce_start"]).total_seconds()
                    log_debug(f"Device {device_name}: Counter-debounce elapsed={counter_elapsed:.1f}s / {debounce_time_s * COUNTER_DEBOUNCE_FRACTION:.1f}s")
                    if counter_elapsed >= debounce_time_s * COUNTER_DEBOUNCE_FRACTION:
                        log_debug(f"Device {device_name}: Cancelling debounce — sustained reversal for {counter_elapsed:.1f}s")
                        debounce_info["state_change_time"] = None
                        debounce_info["counter_debounce_start"] = None
                        device_debounce_state[device_id] = debounce_info
                device_on_state[device_id] = prev_on
            else:
                # Candidate still pointing toward debounce target — reset counter-debounce
                debounce_info["counter_debounce_start"] = None
                log_debug(f"Device {device_name}: debounce elapsed={debounce_elapsed:.1f}s / {debounce_time_s}s, candidate={debounce_info['candidate_state']} vs target={is_active_candidate}")

                if debounce_elapsed >= debounce_time_s:
                    is_active = is_active_candidate
                    device_on_state[device_id] = is_active
                    debounce_info["state_change_time"] = None
                    debounce_info["counter_debounce_start"] = None
                    device_debounce_state[device_id] = debounce_info
                    log_debug(f"Device {device_name}: Debounce complete: {prev_on} -> {is_active}")
                else:
                    log_debug(f"Device {device_name}: Still debouncing ({debounce_elapsed:.1f}s < {debounce_time_s}s)")
                    device_on_state[device_id] = prev_on

    log_debug(f"Device {device_name}: final decision: active={is_active}, candidate={is_active_candidate}")
    return is_active, is_active_candidate


def _startup_reserve_active(device_on_time_state, device_id, now) -> bool:
    """True while a just-turned-on device is still inside its startup-grace window.

    During this window a low actual-power reading is not yet trustworthy (the load
    hasn't ramped up), so we hold the declared budget instead of freeing it.
    """
    if now is None:
        return False
    startup_until = device_on_time_state.get(device_id, {}).get("startup_until")
    return startup_until is not None and now < startup_until


def _record_grace_deadline(hass, config_entry, device_on_time_state, device_id, now, startup_grace):
    """Set + persist the startup-grace deadline for a device that just turned on."""
    startup_until = now + dt_stdlib.timedelta(seconds=startup_grace)
    device_on_time_state.setdefault(device_id, {})["startup_until"] = startup_until
    log_debug(
        f"[grace] Startup grace period set for {device_id}: {startup_grace}s until {startup_until}"
    )
    hass.async_create_task(persist_grace_state(hass, config_entry, device_id, startup_until))



def _clear_grace_deadline(hass, config_entry, device_on_time_state, device_id):
    device_on_time_state.get(device_id, {}).pop("startup_until", None)
    hass.async_create_task(persist_grace_state(hass, config_entry, device_id, None))


def _apply_min_on_time(
    hass, config_entry, device, device_id, device_on_time_state, status_entry,
    is_active, prev_on_before_calc, now, min_on_time, reset_time=DEFAULT_DAILY_RESET_TIME,
):
    """Enforce min-on-time and close the on-time session on an off-transition.

    NOTE: the session/grace START is recorded at the END of ``_control_one_device``
    (only after every gate has confirmed the start survives), NOT here — recording it
    here would write ``last_on_time`` and a per-cycle-refreshed grace deadline for a
    device that the SOC/max gates then veto (phantom state + Store flash churn).
    """
    if not (prev_on_before_calc and not is_active):
        return is_active

    last_on_time = device_on_time_state.get(device_id, {}).get("last_on_time")
    if min_on_time > 0 and last_on_time:
        elapsed = (now - last_on_time).total_seconds()
        if elapsed < min_on_time:
            status_entry["refusal_reasons"].append(
                f"Minimum on-time not yet elapsed: {elapsed:.1f}s < {min_on_time}s"
            )
            log_debug(f"[min_on_time] Keeping {device_id} ON (min_on_time not elapsed)")
            return True

    # Off-transition: close the session and clear the (persisted) grace deadline.
    _close_on_time_session(device_on_time_state, device_id, now, reset_time)
    device_on_time_state.setdefault(device_id, {}).pop("startup_until", None)
    hass.async_create_task(persist_grace_state(hass, config_entry, device_id, None))
    status_entry["last_off_time"] = now
    return is_active


def _apply_startup_grace(
    hass, config_entry, device, device_id, device_on_time_state, status_entry,
    is_active, prev_on_before_calc, now,
):
    """Honor an active startup-grace deadline by keeping the device ON. Returns ``is_active``."""
    startup_grace = float(device.get(KEY_STARTUP_GRACE_PERIOD, DEFAULT_STARTUP_GRACE_PERIOD))
    if startup_grace <= 0 or is_active or not prev_on_before_calc:
        return is_active

    startup_until = device_on_time_state.get(device_id, {}).get("startup_until")
    if not startup_until:
        return is_active

    # Stored as string when reloaded from persistent storage.
    if isinstance(startup_until, str):
        startup_until = dt_stdlib.datetime.fromisoformat(startup_until)
    if now < startup_until:
        remaining_grace = (startup_until - now).total_seconds()
        elapsed_grace = startup_grace - remaining_grace
        log_debug(
            f"[grace] Keeping {device_id} ON during startup grace "
            f"({elapsed_grace:.1f}s elapsed, {remaining_grace:.1f}s remaining)"
        )
        status_entry["refusal_reasons"].append(
            f"Startup grace period: {remaining_grace:.0f}s remaining"
        )
        return True
    _clear_grace_deadline(hass, config_entry, device_on_time_state, device_id)
    log_debug(f"[grace] Startup grace period expired for {device_id}")
    return is_active
