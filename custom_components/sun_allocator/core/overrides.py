"""Manual / timed override lifecycle: the single owner of two ``entry_data`` dicts.

* ``entry_data[ED_MANUAL_OVERRIDES]`` — ``device_id -> {"since", "state", "until"?, ...}``:
  a user's sticky manual ON/OFF or a timed force-on (``until`` / ``ignore_battery`` /
  ``timer_minutes``).
* ``entry_data[ED_GRID_FROZEN_OVERRIDES]`` — the force-ons the require-grid gate took out of
  the manual dict for the length of a blackout, handed back by ``thaw_frozen``.

Every other module goes through these functions; ``core/device_restore.py`` only
(de)serialises the plain dict values it is handed. Several functions look alike but differ in
whether they create the dict lazily (``setdefault``) or leave a missing one missing — that is
deliberate, so callers keep the exact behaviour they had when they touched the dicts.
"""

from __future__ import annotations

from datetime import timedelta

from .entry_keys import ED_GRID_FROZEN_OVERRIDES, ED_MANUAL_OVERRIDES


# --- pure helpers on a single override ------------------------------------------------------

def is_timed_override(override) -> bool:
    """True when a manual override carries a timed-run deadline."""
    return bool(override) and override.get("until") is not None


def is_expired(override, now) -> bool:
    """True when a timed override's deadline has passed (→ release to auto)."""
    return is_timed_override(override) and now >= override["until"]


def timed_run_remaining_min(override, now) -> int:
    """Whole minutes left on an active timed run (ceil), else 0."""
    if not is_timed_override(override):
        return 0
    remaining = (override["until"] - now).total_seconds()
    if remaining <= 0:
        return 0
    return int(-(-remaining // 60))  # ceil division


# --- manual overrides: read ------------------------------------------------------------------

def ensure_manual(entry_data: dict) -> dict:
    """Create the manual-override dict if missing and return it (lazy ``setdefault``)."""
    return entry_data.setdefault(ED_MANUAL_OVERRIDES, {})


def manual_overrides(entry_data: dict) -> dict:
    """The live manual-override dict, or a throwaway ``{}`` when none exists yet."""
    return entry_data.get(ED_MANUAL_OVERRIDES, {})


def get_override(entry_data: dict, device_id):
    """A device's override entry, or None. Never creates the dict."""
    return entry_data.get(ED_MANUAL_OVERRIDES, {}).get(device_id)


def get_override_creating(entry_data: dict, device_id):
    """Like ``get_override`` but creates the dict first (the allocator's per-cycle read)."""
    return ensure_manual(entry_data).get(device_id)


def has_override(entry_data: dict, device_id) -> bool:
    """True when the device has an override entry; creates the dict if missing."""
    return device_id in ensure_manual(entry_data)


# --- manual overrides: write -----------------------------------------------------------------

def set_manual(entry_data: dict, device_id, state: bool, now) -> None:
    """Record a sticky manual ON/OFF choice (``since`` re-stamped, no timed fields)."""
    ensure_manual(entry_data)[device_id] = {"since": now, "state": state}


def set_timed_run(entry_data: dict, device_id, now, minutes: int) -> None:
    """Arm a timed force-on: ON until ``now + minutes``, battery protection bypassed."""
    ensure_manual(entry_data)[device_id] = {
        "since": now,
        "state": True,
        "until": now + timedelta(minutes=int(minutes)),
        "ignore_battery": True,
        "timer_minutes": int(minutes),
    }


def install_override(entry_data: dict, device_id, override) -> None:
    """Store an already-built override entry (thaw / restore path)."""
    ensure_manual(entry_data)[device_id] = override


def pop_override(entry_data: dict, device_id):
    """Remove and return a device's override; creates the dict if missing."""
    return ensure_manual(entry_data).pop(device_id, None)


def discard_override(entry_data: dict, device_id) -> None:
    """Remove a device's override without creating the dict (flap-guard fresh start)."""
    entry_data.get(ED_MANUAL_OVERRIDES, {}).pop(device_id, None)


def clear_device_overrides(entry_data: dict, device_id) -> None:
    """Drop one device's override if the dict exists (auto-control re-toggle)."""
    d = entry_data.get(ED_MANUAL_OVERRIDES)
    if isinstance(d, dict):
        d.pop(device_id, None)


def clear_all(entry_data: dict) -> None:
    """Drop every manual override, including the dict itself (watchdog fail-safe)."""
    entry_data.pop(ED_MANUAL_OVERRIDES, None)


def prune_unknown_devices(entry_data: dict, valid_ids) -> None:
    """Drop overrides of devices that are no longer configured."""
    d = entry_data.get(ED_MANUAL_OVERRIDES)
    if isinstance(d, dict):
        for stale in [k for k in d if k not in valid_ids]:
            d.pop(stale, None)


def restore_manual(entry_data: dict, loaded: dict) -> None:
    """Replace the manual dict with the one loaded from storage after a restart."""
    entry_data[ED_MANUAL_OVERRIDES] = loaded


# --- grid freeze / thaw ----------------------------------------------------------------------

def freeze_for_grid(entry_data: dict, device_id) -> None:
    """Move a device's manual/timed force-on aside for the blackout (kept, not dropped).

    The manual dict is always popped (and created if missing); the frozen copy is stored only
    when there was an override and the device id is truthy.
    """
    frozen = ensure_manual(entry_data).pop(device_id, None)
    if frozen is not None and device_id:
        entry_data.setdefault(ED_GRID_FROZEN_OVERRIDES, {})[device_id] = frozen


def frozen_overrides(entry_data: dict) -> dict:
    """The frozen-override dict, or a throwaway ``{}`` when none exists."""
    return entry_data.get(ED_GRID_FROZEN_OVERRIDES, {})


def has_frozen(entry_data: dict, device_id) -> bool:
    return device_id in entry_data.get(ED_GRID_FROZEN_OVERRIDES, {})


def pop_frozen(entry_data: dict, device_id):
    """Remove and return a device's frozen override (None if absent). Never creates the dict."""
    return entry_data.get(ED_GRID_FROZEN_OVERRIDES, {}).pop(device_id, None)


def restore_frozen(entry_data: dict, loaded: dict) -> None:
    """Merge frozen overrides loaded from storage after a restart."""
    entry_data.setdefault(ED_GRID_FROZEN_OVERRIDES, {}).update(loaded)


def thaw_frozen(entry_data: dict, device_id, frozen, now) -> str:
    """Hand a popped frozen override back as the live manual override.

    Returns ``"superseded"`` (the user chose again since the blackout — theirs wins, nothing
    stored), ``"expired"`` (a timed run whose deadline passed during the outage — dropped) or
    ``"restored"`` (stored as the manual override).
    """
    if has_override(entry_data, device_id):
        return "superseded"
    until = frozen.get("until")
    if until is not None and until <= now:
        return "expired"
    install_override(entry_data, device_id, frozen)
    return "restored"
