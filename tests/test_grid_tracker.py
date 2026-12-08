"""The grid-sensor listener must react to a CHANGE OF VERDICT, not to every reading.

A grid-voltage sensor ticks every few seconds (231.2 → 231.4 → …). Running the allocator
on each reading would multiply the loop rate roughly tenfold and quietly shift every
timing-sensitive behaviour — debounce, probe dwell, retry throttle — for anyone who merely
has the sensor configured for the 1.3.1 manual bypass and never asked for require_grid.
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.sun_allocator import setup_auto_control
from custom_components.sun_allocator.const import (
    DOMAIN,
    CONF_DEVICES,
    CONF_GRID_VOLTAGE_SENSOR,
    CONF_GRID_MIN_VOLTAGE,
    GRID_RESTORE_SETTLE_S,
)

QPEP = "custom_components.sun_allocator._queue_process_excess_power"
LATER = "custom_components.sun_allocator.async_call_later"
TRACK = "custom_components.sun_allocator.async_track_state_change_event"
LOAD = "custom_components.sun_allocator.load_grid_restore"


class _St:
    def __init__(self, state):
        self.state = state


def _event(old, new):
    ev = MagicMock()
    ev.data = {
        "old_state": None if old is None else _St(old),
        "new_state": None if new is None else _St(new),
    }
    return ev


@asynccontextmanager
async def _wired():
    """Install the grid listener and keep both patches live while tests drive it.

    The settle one-shot is armed inside the handler, not during setup, so
    ``async_call_later`` has to stay patched past ``setup_auto_control``.
    """
    hass = MagicMock()
    entry_data = {"unsub_grid_tracker": None, "unsub_grid_settle": None,
                  "unsub_grid_initial": None}
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {
        CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v",
        CONF_GRID_MIN_VOLTAGE: 200,
        CONF_DEVICES: [],          # no auto-control devices → early return right after
    }
    hass.data = {DOMAIN: {"e1": entry_data}}

    handlers = {}

    def _track(_hass, _entities, cb):
        handlers["grid"] = cb
        return lambda: None

    with patch(TRACK, _track), patch(LATER) as later, \
            patch(QPEP, new_callable=AsyncMock) as run, \
            patch(LOAD, new=AsyncMock(return_value=({}, {}))):
        await setup_auto_control(hass, entry)
        later.reset_mock()         # drop the startup evaluation one-shot
        yield handlers["grid"], later, run, entry_data


@pytest.mark.asyncio
async def test_jitter_within_the_same_verdict_does_not_run_the_allocator():
    async with _wired() as (handler, _later, run, _data):
        await handler(_event("231.2", "231.4"))
        await handler(_event("231.4", "229.8"))
        await handler(_event("229.8", "233.0"))
        run.assert_not_awaited()


@pytest.mark.asyncio
async def test_dropping_below_the_threshold_runs_the_allocator():
    async with _wired() as (handler, _later, run, _data):
        await handler(_event("231.0", "12.0"))
        run.assert_awaited_once()


@pytest.mark.asyncio
async def test_staying_below_the_threshold_does_not_re_run():
    """A blackout is not one event — the sensor keeps reporting 0/12/5 V for hours."""
    async with _wired() as (handler, _later, run, _data):
        await handler(_event("12.0", "0.0"))
        await handler(_event("0.0", "5.0"))
        run.assert_not_awaited()


@pytest.mark.asyncio
async def test_grid_returning_schedules_the_settle_recheck():
    """For a vendor-driven install this listener is the only thing that ever runs the loop
    (probe/watchdog timers live past the no-auto-control early return), so the delayed
    restore needs its own one-shot or the device would stay off until the next blackout."""
    async with _wired() as (handler, later, _run, entry_data):
        await handler(_event("12.0", "231.0"))

        assert later.call_count == 1
        assert later.call_args.args[1] >= GRID_RESTORE_SETTLE_S
        assert entry_data["unsub_grid_settle"] is not None


@pytest.mark.asyncio
async def test_grid_going_away_cancels_a_pending_settle_recheck():
    """Mains flickering back then dying again must not leave a restore armed."""
    async with _wired() as (handler, later, _run, entry_data):
        cancel = MagicMock()
        later.return_value = cancel
        await handler(_event("12.0", "231.0"))   # arms the one-shot
        await handler(_event("231.0", "12.0"))   # …and it must be cancelled

        cancel.assert_called_once()
        assert entry_data["unsub_grid_settle"] is None


@pytest.mark.asyncio
async def test_unreadable_sensor_is_not_treated_as_a_blackout():
    """None is its own verdict: the gate applies its own grace to an unreadable sensor, so
    folding it into "absent" here would shed the load on a blip."""
    async with _wired() as (handler, _later, run, _data):
        await handler(_event("unavailable", "unknown"))
        run.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_listener_without_a_grid_sensor():
    """Existing installs without the sensor must be untouched — no listener, no one-shot."""
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {CONF_DEVICES: []}
    hass.data = {DOMAIN: {"e1": {}}}

    with patch(TRACK) as track, patch(LATER) as later, \
            patch(LOAD, new=AsyncMock(return_value=({}, {}))):
        await setup_auto_control(hass, entry)

    track.assert_not_called()
    later.assert_not_called()


# --- restore markers are loaded at setup, once --------------------------------

@pytest.mark.asyncio
async def test_markers_are_loaded_even_with_no_auto_control_devices():
    """The floor is vendor-driven (auto-control off), so setup returns early — the stored
    markers must be loaded before that, or a restart during a blackout still loses them."""
    from datetime import datetime, timezone
    at = datetime(2026, 10, 21, 5, 48, tzinfo=timezone.utc)
    stored_off = {"d1": {"at": at, "reason": "No grid", "prev_mode": "auto"}}
    hass = MagicMock()
    entry_data = {}
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {CONF_DEVICES: []}
    hass.data = {DOMAIN: {"e1": entry_data}}

    with patch("custom_components.sun_allocator.load_grid_restore",
               new=AsyncMock(return_value=(stored_off, {}))) as load:
        await setup_auto_control(hass, entry)
        entry_data["grid_forced_off"]["d2"] = {"at": at, "reason": "newer", "prev_mode": None}
        await setup_auto_control(hass, entry)   # re-run (e.g. auto-control switched on)

    assert load.await_count == 1                 # once per entry lifetime
    assert set(entry_data["grid_forced_off"]) == {"d1", "d2"}   # newer in-memory kept


# --- tracker follows the same hysteresis and settle as the gate ----------------

from custom_components.sun_allocator.const import (  # noqa: E402
    GRID_SENSOR_STABLE_S,
    UNAVAILABLE_CLEAR_GRACE_S,
)


@pytest.mark.asyncio
async def test_weak_return_below_hysteresis_does_not_run_then_full_return_does():
    """If the tracker used a plain threshold, 201 V would already be its "present" and
    the later rise to 211 V — the one the gate actually reopens on — would not be a change
    for it: a vendor-driven device would never be restored."""
    async with _wired() as (handler, later, run, _data):
        await handler(_event("231", "12"))      # gone
        run.reset_mock()
        await handler(_event("12", "205"))      # weak: still gone for the gate —
        assert run.await_count == 1             # one run only, to start the weak-return clock
        await handler(_event("205", "208"))     # more of the same band: no extra run
        assert run.await_count == 1
        await handler(_event("208", "211"))     # back by hysteresis → the restore run
        assert run.await_count == 2
        assert later.call_count >= 1


@pytest.mark.asyncio
async def test_settle_recheck_waits_for_the_longer_window_after_a_sensor_outage():
    async with _wired() as (handler, later, _run, entry_data):
        await handler(_event("231", "12"))
        entry_data["grid_settle_needed"] = GRID_SENSOR_STABLE_S
        later.reset_mock()
        await handler(_event("12", "231"))
        assert later.call_args.args[1] >= GRID_SENSOR_STABLE_S


@pytest.mark.asyncio
async def test_sensor_going_unreadable_schedules_a_check_after_the_grace():
    """With auto-control off nothing else runs the loop, so without this the gate would
    never notice the sensor is gone — and never apply its fail-closed cut."""
    async with _wired() as (handler, later, run, _data):
        await handler(_event("231", "unavailable"))
        run.assert_not_awaited()
        assert later.call_count == 1
        assert later.call_args.args[1] >= UNAVAILABLE_CLEAR_GRACE_S


from custom_components.sun_allocator.const import GRID_WEAK_RETURN_S  # noqa: E402


@pytest.mark.asyncio
async def test_entering_the_weak_band_stamps_and_schedules_the_weak_return_check():
    """With auto-control off nothing else runs the loop: entering 200–209 V must run it
    once (so the gate starts its clock) and arm a check for when the window ends —
    otherwise a weak grid would never bring the device back."""
    async with _wired() as (handler, later, run, _data):
        await handler(_event("231", "12"))
        run.reset_mock()
        later.reset_mock()
        await handler(_event("12", "205"))
        run.assert_awaited_once()
        assert later.call_args.args[1] >= GRID_WEAK_RETURN_S
        await handler(_event("205", "206"))     # still in the band: nothing new
        assert run.await_count == 1 and later.call_count == 1
        await handler(_event("206", "198"))     # dipped out
        await handler(_event("198", "204"))     # back in: re-armed
        assert later.call_count == 2
