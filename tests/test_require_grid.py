"""Tests for the per-device `require_grid` safety gate.

A device that opted in must NOT run while the grid is down — a heavy load (floor heating)
would otherwise drain the battery during a blackout. The gate is deliberately harder than
the schedule/SOC gates: it also beats a manual force-on and a timed run, because a timed
run bypasses battery protection by design.

Unlike the manual-bypass check (`_grid_available`, which fails CLOSED), this gate BLOCKS a
load, so an unreadable sensor holds the last verdict for the grace window and only a
sustained loss counts as a blackout.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.sun_allocator.const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_ENTITY,
    CONF_DEVICE_NAME,
    CONF_DEVICE_MIN_EXPECTED_W,
    CONF_DEVICE_MAX_EXPECTED_W,
    CONF_DEVICE_MIN_ON_TIME,
    CONF_DEVICE_DEBOUNCE_TIME,
    CONF_DEVICE_SCHEDULE_MODE,
    CONF_DEVICE_REQUIRE_GRID,
    SCHEDULE_MODE_DISABLED,
    CONF_POWER_ALLOCATION,
    CONF_GRID_VOLTAGE_SENSOR,
    CONF_GRID_MIN_VOLTAGE,
    KEY_STARTUP_GRACE_PERIOD,
    UNAVAILABLE_CLEAR_GRACE_S,
    GRID_RESTORE_SETTLE_S,
)
from custom_components.sun_allocator.core import power_processor as pp
from custom_components.sun_allocator.core import device_state as ds
from custom_components.sun_allocator.core import grid_gate as gg
from custom_components.sun_allocator.sensor.utils import (
    build_device_status,
    build_device_reason,
    DEVICE_STATUS_NO_GRID,
    DEVICE_STATUS_AUTO_CONTROL_OFF,
    DEVICE_STATUS_OPTIONS,
)

NOW = datetime(2026, 9, 9, 21, 0, 0, tzinfo=timezone.utc)


# --- _grid_ok_for_require ---------------------------------------------------

def _hass_grid(state_value):
    hass = MagicMock()
    st = None if state_value is None else MagicMock(state=state_value)
    hass.states.get.return_value = st
    return hass


def test_gate_disabled_without_a_grid_sensor():
    # You cannot require what you cannot measure → gate open.
    ok, reason = pp._grid_ok_for_require(_hass_grid("0"), {}, {}, NOW)
    assert ok is True and reason == ""


def test_grid_present_opens_gate():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v"}
    ok, reason = pp._grid_ok_for_require(_hass_grid("231"), cfg, {}, NOW)
    assert ok is True and reason == ""


def test_grid_below_threshold_closes_gate():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    ok, reason = pp._grid_ok_for_require(_hass_grid("12"), cfg, {}, NOW)
    assert ok is False
    assert "No grid" in reason


def test_unreadable_sensor_holds_then_closes():
    """A blip must not shed the load; a sustained sensor loss counts as a blackout."""
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v"}
    entry_data: dict = {}

    # First unreadable cycle → stamped and held open.
    ok, _ = pp._grid_ok_for_require(_hass_grid("unavailable"), cfg, entry_data, NOW)
    assert ok is True
    assert entry_data["grid_unknown_since"] == NOW

    # Still inside the grace window → still held open.
    ok, _ = pp._grid_ok_for_require(
        _hass_grid("unavailable"), cfg, entry_data,
        NOW + timedelta(seconds=UNAVAILABLE_CLEAR_GRACE_S - 1),
    )
    assert ok is True

    # Past the grace window → treated as a blackout.
    ok, reason = pp._grid_ok_for_require(
        _hass_grid("unavailable"), cfg, entry_data,
        NOW + timedelta(seconds=UNAVAILABLE_CLEAR_GRACE_S + 1),
    )
    assert ok is False
    assert "unavailable" in reason.lower()


def test_readable_again_clears_the_hold_stamp():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v"}
    entry_data = {"grid_unknown_since": NOW}
    ok, _ = pp._grid_ok_for_require(_hass_grid("230"), cfg, entry_data, NOW)
    assert ok is True
    assert "grid_unknown_since" not in entry_data


def test_unparsable_reading_is_treated_as_unreadable():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v"}
    entry_data: dict = {}
    ok, _ = pp._grid_ok_for_require(_hass_grid("nonsense"), cfg, entry_data, NOW)
    assert ok is True                                # held (blip)
    assert entry_data["grid_unknown_since"] == NOW   # ...and the clock started


# --- the gate inside _control_one_device ------------------------------------

class _State:
    def __init__(self, state):
        self.state = state
        self.last_changed = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _Hass:
    def __init__(self, relay_state="on"):
        self._relay = _State(relay_state)
        self.services = MagicMock()

    class _States:
        def __init__(self, outer):
            self._outer = outer

        def get(self, _eid):
            return self._outer._relay

    @property
    def states(self):
        return _Hass._States(self)

    def async_create_task(self, coro):
        try:
            coro.close()
        except (AttributeError, TypeError):
            pass


def _device(**extra):
    d = {
        CONF_DEVICE_ID: "d1",
        CONF_DEVICE_NAME: "Floor",
        CONF_DEVICE_ENTITY: "climate.floor",
        CONF_DEVICE_MIN_EXPECTED_W: 300.0,
        CONF_DEVICE_MAX_EXPECTED_W: 320.0,
        CONF_DEVICE_MIN_ON_TIME: 0,
        CONF_DEVICE_DEBOUNCE_TIME: 0,
        CONF_DEVICE_SCHEDULE_MODE: SCHEDULE_MODE_DISABLED,
        KEY_STARTUP_GRACE_PERIOD: 90,
    }
    d.update(extra)
    return d


def _entry_data(*, manual=None, on_time=None):
    return {
        "device_status": {"d1": {
            "refusal_reasons": [], "min_expected_w": 300.0, "max_expected_w": 320.0,
            CONF_DEVICE_MIN_ON_TIME: 0, "allow_probe": True,
        }},
        "device_on_state": {"d1": True},
        "device_debounce_state": {},
        "device_on_time_state": on_time or {"d1": {"last_on_time": NOW - timedelta(minutes=5)}},
        "manual_overrides": manual or {},
        "command_retries": {},
        "last_controlled_at": {},
        "battery_stop_gate_state": {},
        "battery_soc_gate_state": {},
        "device_filter_reasons": {},
        CONF_POWER_ALLOCATION: {},
    }


async def _run(hass, device, entry_data, **kw):
    return await pp._control_one_device(
        hass, MagicMock(), device,
        cfg={}, entry_data=entry_data, now=NOW, strategy="fill_one_by_one",
        proportional_allocations={}, remaining_power=1000.0, battery_soc=None,
        battery_soc_configured=False, **kw,
    )


@pytest.mark.asyncio
async def test_no_grid_forces_off_a_require_grid_device(monkeypatch):
    turn_off = AsyncMock()
    monkeypatch.setattr(pp, "turn_off_entity", turn_off)
    monkeypatch.setattr(pp, "turn_on_entity", AsyncMock())
    monkeypatch.setattr(ds, "persist_grace_state", MagicMock())
    device = _device(**{CONF_DEVICE_REQUIRE_GRID: True})
    entry_data = _entry_data()

    used = await _run(_Hass("on"), device, entry_data, grid_gate=(False, "No grid (12 V < 200 V)"))

    assert used == 0.0
    turn_off.assert_awaited_once()
    assert entry_data["device_on_state"]["d1"] is False
    assert "No grid (12 V < 200 V)" in entry_data["device_status"]["d1"]["refusal_reasons"]
    # The on-time session is closed so the runtime total stays honest.
    assert entry_data["device_on_time_state"]["d1"].get("last_on_time") is None


@pytest.mark.asyncio
async def test_no_grid_beats_a_manual_forced_on(monkeypatch):
    """The whole point: a timed run bypasses battery protection, so the grid gate must
    outrank a manual/timed override or a blackout would drain the battery."""
    turn_off = AsyncMock()
    monkeypatch.setattr(pp, "turn_off_entity", turn_off)
    monkeypatch.setattr(pp, "turn_on_entity", AsyncMock())
    monkeypatch.setattr(ds, "persist_grace_state", MagicMock())
    device = _device(**{CONF_DEVICE_REQUIRE_GRID: True})
    entry_data = _entry_data(manual={"d1": {
        "since": NOW, "state": True,
        "until": NOW + timedelta(minutes=60), "ignore_battery": True, "timer_minutes": 60,
    }})

    used = await _run(_Hass("on"), device, entry_data, grid_gate=(False, "No grid"))

    assert used == 0.0
    turn_off.assert_awaited_once()
    assert "d1" not in entry_data["manual_overrides"]   # forced override released
    assert entry_data["device_on_state"]["d1"] is False


@pytest.mark.asyncio
async def test_device_without_require_grid_is_unaffected(monkeypatch):
    """Opt-in only: a device that did not ask for the gate keeps running without grid."""
    turn_off = AsyncMock()
    monkeypatch.setattr(pp, "turn_off_entity", turn_off)
    monkeypatch.setattr(pp, "turn_on_entity", AsyncMock())
    monkeypatch.setattr(ds, "persist_grace_state", MagicMock())
    device = _device()  # require_grid absent → defaults to False
    entry_data = _entry_data(manual={"d1": {"since": NOW, "state": True}})

    await _run(_Hass("on"), device, entry_data, grid_gate=(False, "No grid"))

    # Not shed by the grid gate: the manual override survives.
    assert "d1" in entry_data["manual_overrides"]


@pytest.mark.asyncio
async def test_no_grid_does_not_recommand_an_already_off_device(monkeypatch):
    """Idempotency: a blackout lasts hours and the loop runs every cycle. Only the
    ON->OFF transition may command the relay, otherwise we spam the Tuya/ESPHome link
    and the logbook for the whole outage."""
    turn_off = AsyncMock()
    monkeypatch.setattr(pp, "turn_off_entity", turn_off)
    monkeypatch.setattr(pp, "turn_on_entity", AsyncMock())
    monkeypatch.setattr(ds, "persist_grace_state", MagicMock())
    device = _device(**{CONF_DEVICE_REQUIRE_GRID: True})
    entry_data = _entry_data()
    entry_data["device_on_state"]["d1"] = False

    used = await _run(_Hass("off"), device, entry_data, grid_gate=(False, "No grid"))

    assert used == 0.0
    turn_off.assert_not_awaited()
    # Still refused, still reported — only the redundant command is suppressed.
    assert "No grid" in entry_data["device_status"]["d1"]["refusal_reasons"]
    assert entry_data[CONF_POWER_ALLOCATION]["d1"] == 0.0


# --- standalone sweep (auto-control disabled) -------------------------------

def _sweep_hass(relay_state):
    hass = MagicMock()
    st = None if relay_state is None else _State(relay_state)
    hass.states.get.return_value = st
    return hass


def _sweep_dev(**extra):
    d = {
        CONF_DEVICE_ID: "d1",
        CONF_DEVICE_NAME: "Floor",
        CONF_DEVICE_ENTITY: "switch.floor",
        CONF_DEVICE_REQUIRE_GRID: True,
        "auto_control_enabled": False,   # the vendor-app-driven setup
    }
    d.update(extra)
    return d


async def _sweep(hass, devices, grid_gate, entry_data=None, now=NOW):
    """Call the sweep with a fresh entry_data unless the test supplies its own."""
    return await pp._sweep_require_grid_offline(
        hass, entry_data if entry_data is not None else {}, devices, grid_gate, now,
    )


@pytest.mark.asyncio
async def test_sweep_cuts_vendor_driven_device_without_grid(monkeypatch):
    """auto-control OFF + require_grid ON: the integration does not manage the device, but
    it MUST still cut it in a blackout (the in-loop gate never sees this device)."""
    turn_off = AsyncMock()
    monkeypatch.setattr(gg, "turn_off_entity", turn_off)

    await _sweep(_sweep_hass("on"), [_sweep_dev()], (False, "No grid"))

    turn_off.assert_awaited_once()


@pytest.mark.asyncio
async def test_sweep_noop_when_grid_present(monkeypatch):
    turn_off = AsyncMock()
    monkeypatch.setattr(gg, "turn_off_entity", turn_off)
    await _sweep(_sweep_hass("on"), [_sweep_dev()], (True, ""))
    turn_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_skips_auto_controlled_device(monkeypatch):
    """Auto-control-enabled devices are the in-loop gate's job — don't command twice."""
    turn_off = AsyncMock()
    monkeypatch.setattr(gg, "turn_off_entity", turn_off)
    dev = _sweep_dev(**{"auto_control_enabled": True})
    await _sweep(_sweep_hass("on"), [dev], (False, "No grid"))
    turn_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_skips_device_that_did_not_opt_in(monkeypatch):
    turn_off = AsyncMock()
    monkeypatch.setattr(gg, "turn_off_entity", turn_off)
    dev = _sweep_dev(**{CONF_DEVICE_REQUIRE_GRID: False})
    await _sweep(_sweep_hass("on"), [dev], (False, "No grid"))
    turn_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_leaves_entry_data_untouched_when_nobody_opted_in(monkeypatch):
    """Installs that never enable require_grid must not grow any of its bookkeeping —
    the feature has to be inert, not merely harmless."""
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data: dict = {}
    dev = _sweep_dev(**{CONF_DEVICE_REQUIRE_GRID: False})

    await _sweep(_sweep_hass("on"), [dev], (True, ""), entry_data=entry_data)
    await _sweep(_sweep_hass("on"), [dev], (False, "No grid"), entry_data=entry_data)

    assert entry_data == {}


@pytest.mark.asyncio
async def test_sweep_is_idempotent_when_already_off(monkeypatch):
    """Only an entity actually reading ON is switched off — no per-cycle command spam."""
    turn_off = AsyncMock()
    monkeypatch.setattr(gg, "turn_off_entity", turn_off)
    await _sweep(_sweep_hass("off"), [_sweep_dev()], (False, "No grid"))
    turn_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_skips_unavailable_entity(monkeypatch):
    turn_off = AsyncMock()
    monkeypatch.setattr(gg, "turn_off_entity", turn_off)
    await _sweep(_sweep_hass("unavailable"), [_sweep_dev()], (False, "No grid"))
    turn_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_sweep_marks_the_device_it_cut(monkeypatch):
    """The marker is what makes the restore symmetric — we only ever undo our OWN cut."""
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = {}
    await _sweep(_sweep_hass("on"), [_sweep_dev()], (False, "No grid (12 V < 200 V)"),
                 entry_data=entry_data)
    marker = entry_data["grid_forced_off"]["d1"]
    assert marker["at"] == NOW
    # Carried so the device_status sensor can say WHY, not just "off".
    assert marker["reason"] == "No grid (12 V < 200 V)"


# --- symmetric restore after the grid comes back ----------------------------

def _cut_entry_data(at=NOW, reason="No grid"):
    return {"grid_forced_off": {"d1": {
        "at": at, "reason": reason,
    }}}


@pytest.mark.asyncio
async def test_restore_switches_the_device_back_on_after_settle(monkeypatch):
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = _cut_entry_data()
    later = NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1)
    entry_data["grid_ok_since"] = NOW

    await _sweep(_sweep_hass("off"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=later)

    turn_on.assert_awaited_once()
    assert "d1" not in entry_data["grid_forced_off"]


@pytest.mark.asyncio
async def test_restore_waits_out_the_settle_window(monkeypatch):
    """Mains rarely come back on one clean edge. Restoring on the first good reading would
    flap a heavy relay, so nothing happens until the grid has held for the full window."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = _cut_entry_data()

    await _sweep(_sweep_hass("off"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S - 10))

    turn_on.assert_not_awaited()
    # Marker survives: the restore is only deferred, not cancelled.
    assert "d1" in entry_data["grid_forced_off"]


@pytest.mark.asyncio
async def test_settle_clock_restarts_on_a_flicker(monkeypatch):
    """A dropout mid-window resets the clock — otherwise a mains that blinks on/off every
    minute would still accumulate to a "settled" verdict."""
    entry_data = _cut_entry_data()
    assert pp._grid_settled(entry_data, (True, ""), NOW) is False          # clock starts
    assert pp._grid_settled(entry_data, (False, "No grid"), NOW + timedelta(seconds=60)) is False
    assert "grid_ok_since" not in entry_data                                # cleared
    # Back again: the full window is required from THIS moment, not from the first attempt.
    restart = NOW + timedelta(seconds=90)
    assert pp._grid_settled(entry_data, (True, ""), restart) is False
    assert pp._grid_settled(
        entry_data, (True, ""), restart + timedelta(seconds=GRID_RESTORE_SETTLE_S)
    ) is True


@pytest.mark.asyncio
async def test_restore_happens_even_when_the_outage_crosses_the_day_boundary(monkeypatch):
    """Live regression (21.10): cut at 05:48, grid back at 18:59. A "same logical day" rule
    (reset at 06:00) refused the restore, and the floor sat off for three days. Undoing our
    own cut is always right for the device it was cut from: a thermostat goes back into its
    own program, and a stale MANUAL intent is retired by the manual path's own rollover."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    cut = datetime(2026, 10, 21, 5, 48, tzinfo=timezone.utc)
    entry_data = _cut_entry_data(at=cut)
    back = datetime(2026, 10, 21, 18, 59, tzinfo=timezone.utc)
    entry_data["grid_ok_since"] = back

    await _sweep(_sweep_hass("off"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=back + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    turn_on.assert_awaited_once()
    assert "d1" not in entry_data["grid_forced_off"]


@pytest.mark.asyncio
async def test_restore_skipped_when_someone_already_turned_it_on(monkeypatch):
    """The vendor app or the user got there first — our cut is void, hands off."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = _cut_entry_data()
    entry_data["grid_ok_since"] = NOW

    await _sweep(_sweep_hass("on"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    turn_on.assert_not_awaited()
    assert "d1" not in entry_data["grid_forced_off"]


@pytest.mark.asyncio
async def test_no_restore_without_a_marker(monkeypatch):
    """A device that is merely off — nobody cut it — is never touched. This is the line
    between undoing our own action and taking over control of an opted-out device."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = {"grid_ok_since": NOW}

    await _sweep(_sweep_hass("off"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    turn_on.assert_not_awaited()


# --- frozen manual override (auto-control ON) -------------------------------

@pytest.mark.asyncio
async def test_gate_freezes_the_manual_override_instead_of_dropping_it(monkeypatch):
    """Dropping it made the user's force-on vanish for good: grid back, device silently on
    auto instead of the state they chose."""
    monkeypatch.setattr(pp, "turn_off_entity", AsyncMock())
    monkeypatch.setattr(pp, "turn_on_entity", AsyncMock())
    monkeypatch.setattr(ds, "persist_grace_state", MagicMock())
    override = {"since": NOW, "state": True, "until": NOW + timedelta(minutes=60),
                "ignore_battery": True, "timer_minutes": 60}
    entry_data = _entry_data(manual={"d1": override})

    await _run(_Hass("on"), _device(**{CONF_DEVICE_REQUIRE_GRID: True}), entry_data,
               grid_gate=(False, "No grid"))

    assert "d1" not in entry_data["manual_overrides"]
    assert entry_data["grid_frozen_overrides"]["d1"] == override


def _thaw(entry_data, now, grid_gate=(True, "")):
    pp._thaw_grid_frozen_override(entry_data, "d1", now, grid_gate)


@pytest.mark.asyncio
async def test_thaw_returns_the_force_on_once_the_grid_settles():
    override = {"since": NOW, "state": True, "until": NOW + timedelta(hours=4)}
    entry_data = _cut_entry_data()
    entry_data["grid_frozen_overrides"] = {"d1": override}
    entry_data["grid_ok_since"] = NOW

    _thaw(entry_data, NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    assert entry_data["manual_overrides"]["d1"] == override
    assert "d1" not in entry_data["grid_frozen_overrides"]


@pytest.mark.asyncio
async def test_thaw_does_not_overrule_a_newer_user_choice():
    """The user made a fresh decision after the blackout — theirs wins, ours is dropped."""
    fresh = {"since": NOW + timedelta(hours=1), "state": False}
    entry_data = _cut_entry_data()
    entry_data["grid_frozen_overrides"] = {"d1": {"since": NOW, "state": True}}
    entry_data["manual_overrides"] = {"d1": fresh}
    entry_data["grid_ok_since"] = NOW

    _thaw(entry_data, NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    assert entry_data["manual_overrides"]["d1"] == fresh
    assert "d1" not in entry_data["grid_frozen_overrides"]


@pytest.mark.asyncio
async def test_thaw_drops_a_timed_run_that_expired_during_the_outage():
    """A 60-minute run that ran out during a 3-hour blackout must not be resurrected."""
    entry_data = _cut_entry_data()
    entry_data["grid_frozen_overrides"] = {
        "d1": {"since": NOW, "state": True, "until": NOW + timedelta(minutes=10)}
    }
    entry_data["grid_ok_since"] = NOW

    _thaw(entry_data, NOW + timedelta(hours=3))

    assert "d1" not in entry_data.get("manual_overrides", {})
    assert "d1" not in entry_data["grid_frozen_overrides"]


@pytest.mark.asyncio
async def test_thaw_waits_for_the_settle_window():
    override = {"since": NOW, "state": True}
    entry_data = _cut_entry_data()
    entry_data["grid_frozen_overrides"] = {"d1": override}

    _thaw(entry_data, NOW + timedelta(seconds=10))

    assert "d1" not in entry_data.get("manual_overrides", {})
    assert entry_data["grid_frozen_overrides"]["d1"] == override  # held, not lost


# --- the cut has to be VISIBLE ----------------------------------------------

def test_status_reports_no_grid_even_with_auto_control_off():
    """Without its own status a vendor-app-driven device cut by the gate just looks off, and
    the user has no way to tell a blackout cut from the device simply not running."""
    blocked = {"d1": "No grid (12 V < 200 V)"}
    status = build_device_status("d1", {}, 0.0, auto_control_on=False, grid_blocked=blocked)
    refusals = build_device_reason(
        "d1", {}, 0.0, auto_control_on=False, grid_blocked=blocked
    )["refusals"]

    assert status == DEVICE_STATUS_NO_GRID
    assert refusals == ["No grid (12 V < 200 V)"]


def test_status_reports_no_grid_for_an_auto_controlled_device():
    """It outranks every other verdict — including a manual override still on the books."""
    device_status = {"d1": {"manual_override": True, "refusal_reasons": ["No grid"]}}

    status = build_device_status(
        "d1", device_status, 0.0, auto_control_on=True, grid_blocked={"d1": "No grid"},
    )

    assert status == DEVICE_STATUS_NO_GRID


def test_status_unchanged_when_the_gate_is_not_holding_the_device():
    assert build_device_status("d1", {}, 0.0, auto_control_on=False, grid_blocked={}) == (
        DEVICE_STATUS_AUTO_CONTROL_OFF
    )


def test_no_grid_is_a_declared_enum_option():
    """Missing from the options list → HA rejects the state and the sensor goes unknown."""
    assert DEVICE_STATUS_NO_GRID in DEVICE_STATUS_OPTIONS


@pytest.mark.asyncio
async def test_sweep_clears_the_block_flag_as_soon_as_the_grid_is_back(monkeypatch):
    """The live block flag must NOT wait out the settle window — the gate has stopped
    objecting, so the UI should say so immediately even though the restore is still pending.
    """
    monkeypatch.setattr(gg, "turn_on_entity", AsyncMock())
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = _cut_entry_data()
    entry_data["grid_blocked"] = {"d1": "No grid"}

    await _sweep(_sweep_hass("off"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=5))

    assert "d1" not in entry_data["grid_blocked"]
    assert "d1" in entry_data["grid_forced_off"]  # restore still pending


@pytest.mark.asyncio
async def test_marker_is_retired_even_without_a_frozen_override():
    """An auto-controlled device cut by the gate with no manual override still leaves a
    marker. If nothing retired it, it would sit there and block every later restore."""
    entry_data = _cut_entry_data()
    entry_data["grid_ok_since"] = NOW

    _thaw(entry_data, NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    assert "d1" not in entry_data["grid_forced_off"]


# --- restore puts back the mode it cut, not a guessed one --------------------

def _climate_dev(**extra):
    return _sweep_dev(**{CONF_DEVICE_ENTITY: "climate.floor", "hvac_mode": "heat_cool", **extra})


@pytest.mark.asyncio
async def test_restore_brings_a_thermostat_back_in_the_mode_it_was_cut_from(monkeypatch):
    """Live regression (29.09): the floor thermostat ran its own weekly program in `auto`.
    The restore switched it on in `heat_cool` instead, which on Tuya means preset `manual`
    — the program never ran again and the floor sat at a fixed 32 °C for nine days.
    Undoing our cut must leave the device exactly as the user had it."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data: dict = {}

    await _sweep(_sweep_hass("auto"), [_climate_dev()], (False, "No grid"), entry_data=entry_data)
    entry_data["grid_ok_since"] = NOW
    await _sweep(_sweep_hass("off"), [_climate_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    turn_on.assert_awaited_once()
    assert turn_on.await_args.args[2] == "auto"


@pytest.mark.asyncio
async def test_restore_falls_back_to_the_configured_mode_without_a_recorded_one(monkeypatch):
    """A marker without a recorded mode (e.g. written by an older build) uses the mode the
    user picked in the device form rather than letting auto-detection guess."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data = _cut_entry_data()
    entry_data["grid_ok_since"] = NOW

    await _sweep(_sweep_hass("off"), [_climate_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    assert turn_on.await_args.args[2] == "heat_cool"


@pytest.mark.asyncio
async def test_switch_restore_is_unchanged(monkeypatch):
    """Plain switches have no mode — still a bare turn_on."""
    turn_on = AsyncMock()
    monkeypatch.setattr(gg, "turn_on_entity", turn_on)
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    entry_data: dict = {}

    await _sweep(_sweep_hass("on"), [_sweep_dev()], (False, "No grid"), entry_data=entry_data)
    entry_data["grid_ok_since"] = NOW
    await _sweep(_sweep_hass("off"), [_sweep_dev()], (True, ""), entry_data=entry_data,
                 now=NOW + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1))

    assert turn_on.await_args.args[2] is None


# --- an unreadable sensor holds the LAST verdict, not "present" ---------------

def test_unreadable_sensor_during_a_blackout_keeps_the_blackout_verdict():
    """Live regression (12–14.10): mid-blackout the voltage sensor drops to `unavailable`
    for 1–30 s. The grace window returned "grid present" instead of holding the last
    verdict, so for those seconds the gate opened — the status flipped to auto_control_off,
    and an auto-controlled require_grid device could have been switched on from the
    battery, only to be cut again moments later."""
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data: dict = {}

    ok, reason = pp._grid_ok_for_require(_hass_grid("0.0"), cfg, entry_data, NOW)
    assert ok is False

    ok, held = pp._grid_ok_for_require(
        _hass_grid("unavailable"), cfg, entry_data, NOW + timedelta(seconds=5)
    )
    assert ok is False
    assert held == reason


def test_unreadable_sensor_while_grid_present_keeps_it_present():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data: dict = {}

    pp._grid_ok_for_require(_hass_grid("231"), cfg, entry_data, NOW)
    ok, _ = pp._grid_ok_for_require(
        _hass_grid("unavailable"), cfg, entry_data, NOW + timedelta(seconds=5)
    )
    assert ok is True


def test_held_blackout_verdict_still_expires_into_sensor_unavailable():
    """After the grace window the verdict is "sensor unavailable" either way — holding the
    last reading must not extend forever."""
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data: dict = {}
    pp._grid_ok_for_require(_hass_grid("0.0"), cfg, entry_data, NOW)
    pp._grid_ok_for_require(_hass_grid("unavailable"), cfg, entry_data, NOW + timedelta(seconds=1))

    ok, reason = pp._grid_ok_for_require(
        _hass_grid("unavailable"), cfg, entry_data,
        NOW + timedelta(seconds=UNAVAILABLE_CLEAR_GRACE_S + 2),
    )
    assert ok is False
    assert "unavailable" in reason.lower()


@pytest.mark.asyncio
async def test_sensor_blip_mid_blackout_does_not_clear_the_no_grid_status(monkeypatch):
    """End to end through the sweep: the status must stay no_grid through the blip."""
    monkeypatch.setattr(gg, "turn_off_entity", AsyncMock())
    monkeypatch.setattr(gg, "turn_on_entity", AsyncMock())
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data: dict = {}

    gate = pp._grid_ok_for_require(_hass_grid("0.0"), cfg, entry_data, NOW)
    await _sweep(_sweep_hass("on"), [_sweep_dev()], gate, entry_data=entry_data)
    assert "d1" in entry_data["grid_blocked"]

    t = NOW + timedelta(seconds=10)
    gate = pp._grid_ok_for_require(_hass_grid("unavailable"), cfg, entry_data, t)
    await _sweep(_sweep_hass("off"), [_sweep_dev()], gate, entry_data=entry_data, now=t)

    assert "d1" in entry_data["grid_blocked"]
    assert "grid_ok_since" not in entry_data   # the settle clock must not start on a blip


# --- markers are persisted at the end of a cycle and loaded at setup ----------

@pytest.mark.asyncio
async def test_markers_are_persisted_only_when_they_change(monkeypatch):
    persist = AsyncMock()
    monkeypatch.setattr(gg, "persist_grid_restore", persist)
    hass = MagicMock()
    hass.async_create_task = lambda coro: coro  # hand the coroutine back so we can await it
    entry_data = _cut_entry_data()

    task = pp._persist_grid_restore_if_changed(hass, MagicMock(), entry_data)
    await task
    assert persist.await_count == 1
    assert pp._persist_grid_restore_if_changed(hass, MagicMock(), entry_data) is None  # unchanged

    entry_data["grid_forced_off"].pop("d1")
    await pp._persist_grid_restore_if_changed(hass, MagicMock(), entry_data)
    assert persist.await_count == 2


# --- hysteresis + a longer settle after a sensor-outage cut --------------------

from custom_components.sun_allocator.const import (  # noqa: E402
    GRID_HYSTERESIS_V,
    GRID_SENSOR_STABLE_S,
)


def test_gate_needs_min_plus_hysteresis_to_reopen():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data: dict = {}
    assert pp._grid_ok_for_require(_hass_grid("12"), cfg, entry_data, NOW)[0] is False
    ok, reason = pp._grid_ok_for_require(_hass_grid("205"), cfg, entry_data, NOW)
    assert ok is False and f"{200 + GRID_HYSTERESIS_V:.0f}" in reason
    assert pp._grid_ok_for_require(_hass_grid("211"), cfg, entry_data, NOW)[0] is True
    # Once present, a dip to 201 V keeps it present.
    assert pp._grid_ok_for_require(_hass_grid("201"), cfg, entry_data, NOW)[0] is True


def test_cut_for_an_unreadable_sensor_needs_a_long_stable_reading_to_restore():
    """Live (20.10): the sensor dropped out for 2–19 min at a time over three hours while
    the grid was up (224–244 V whenever readable). Cut after the grace, back after 2 min of
    readings, cut again… ~20 relay cycles. After a sensor-outage cut the restore now needs
    GRID_SENSOR_STABLE_S of continuous, present readings."""
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data: dict = {}
    pp._grid_ok_for_require(_hass_grid("231"), cfg, entry_data, NOW)
    pp._grid_ok_for_require(_hass_grid("unavailable"), cfg, entry_data, NOW + timedelta(seconds=1))
    t = NOW + timedelta(seconds=UNAVAILABLE_CLEAR_GRACE_S + 5)
    assert pp._grid_ok_for_require(_hass_grid("unavailable"), cfg, entry_data, t)[0] is False
    pp._grid_settled(entry_data, (False, "Grid sensor unavailable"), t)

    back = t + timedelta(seconds=60)
    gate = pp._grid_ok_for_require(_hass_grid("231"), cfg, entry_data, back)
    assert gate[0] is True
    assert pp._grid_settled(entry_data, gate, back) is False
    assert pp._grid_settled(entry_data, gate, back + timedelta(seconds=GRID_RESTORE_SETTLE_S + 5)) is False
    assert pp._grid_settled(entry_data, gate, back + timedelta(seconds=GRID_SENSOR_STABLE_S + 1)) is True


def test_a_real_blackout_restores_after_the_normal_settle():
    cfg = {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}
    entry_data = {"grid_settle_needed": GRID_SENSOR_STABLE_S}   # left over from a sensor outage
    gate = pp._grid_ok_for_require(_hass_grid("0"), cfg, entry_data, NOW)
    pp._grid_settled(entry_data, gate, NOW)
    back = NOW + timedelta(minutes=30)
    gate = pp._grid_ok_for_require(_hass_grid("231"), cfg, entry_data, back)
    pp._grid_settled(entry_data, gate, back)
    assert pp._grid_settled(entry_data, gate, back + timedelta(seconds=GRID_RESTORE_SETTLE_S + 1)) is True


# --- a weak but steady grid still comes back, after a bounded wait --------------

from custom_components.sun_allocator.const import GRID_WEAK_RETURN_S  # noqa: E402


def _weak_cfg():
    return {CONF_GRID_VOLTAGE_SENSOR: "sensor.grid_v", CONF_GRID_MIN_VOLTAGE: 200}


def test_weak_steady_grid_is_called_back_after_the_weak_return_window():
    """A rural / end-of-line mains can sit at 200–209 V for hours. Pure hysteresis would
    keep a require_grid device off all that time; holding >= the threshold for
    GRID_WEAK_RETURN_S is enough to call it back."""
    entry_data: dict = {}
    pp._grid_ok_for_require(_hass_grid("12"), _weak_cfg(), entry_data, NOW)
    t0 = NOW + timedelta(minutes=5)
    assert pp._grid_ok_for_require(_hass_grid("205"), _weak_cfg(), entry_data, t0)[0] is False
    almost = t0 + timedelta(seconds=GRID_WEAK_RETURN_S - 1)
    assert pp._grid_ok_for_require(_hass_grid("205"), _weak_cfg(), entry_data, almost)[0] is False
    after = t0 + timedelta(seconds=GRID_WEAK_RETURN_S + 1)
    gate = pp._grid_ok_for_require(_hass_grid("204"), _weak_cfg(), entry_data, after)
    assert gate[0] is True
    # That window already WAS continuous presence — no extra settle on top.
    assert pp._grid_settled(entry_data, gate, after) is True


def test_a_dip_below_the_threshold_restarts_the_weak_return_window():
    entry_data: dict = {}
    pp._grid_ok_for_require(_hass_grid("12"), _weak_cfg(), entry_data, NOW)
    pp._grid_ok_for_require(_hass_grid("205"), _weak_cfg(), entry_data, NOW)
    pp._grid_ok_for_require(_hass_grid("199"), _weak_cfg(), entry_data, NOW + timedelta(seconds=300))
    pp._grid_ok_for_require(_hass_grid("205"), _weak_cfg(), entry_data, NOW + timedelta(seconds=400))
    gate = pp._grid_ok_for_require(
        _hass_grid("205"), _weak_cfg(), entry_data, NOW + timedelta(seconds=GRID_WEAK_RETURN_S + 1)
    )
    assert gate[0] is False
