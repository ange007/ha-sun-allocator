"""Single entry points: each of these operations has exactly one implementation.

Every rule here exists because a duplicate drifted and broke production:

* Reading a device's entity / hvac mode — a May 2026 refactor taught most call sites to
  read the mode from an ``entity|mode`` suffix the form no longer writes, so the mode the
  user picked was silently ignored for months. ``device_relay`` is the only reader.
* "Is this entity on?" — a climate is on when it is not ``off``, not when it is ``on``.
  Inline copies of that rule are how a restore path came to re-command a running
  thermostat. ``is_entity_on`` is the only implementation.
* Kicking an off-cycle allocator run — ``_trigger_reeval`` is the only way; a copy in the
  grid tracker had already started to diverge.

The checks are textual on purpose: they guard the next edit, not just today's code.
"""

import re
from pathlib import Path

import pytest

PKG = Path(__file__).parent.parent / "custom_components" / "sun_allocator"


def _sources():
    for path in sorted(PKG.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path, path.read_text(encoding="utf-8")


def _offenders(pattern, allowed):
    rx = re.compile(pattern)
    out = []
    for path, text in _sources():
        rel = path.relative_to(PKG).as_posix()
        if rel in allowed:
            continue
        for no, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if rx.search(line):
                out.append(f"{rel}:{no}: {line.strip()}")
    return out


def test_device_entity_is_read_only_through_device_relay():
    offenders = _offenders(r"parse_relay_entity\(", {"core/entity_control.py"})
    assert not offenders, (
        "Read a device's entity/mode with device_relay(device), not parse_relay_entity:\n"
        + "\n".join(offenders)
    )


def test_no_hand_rolled_suffix_stripping_of_a_stored_device_entity():
    # Picker values (form input) legitimately carry a suffix and are parsed by the form
    # helpers; a STORED device entity must go through device_relay.
    allowed = {
        "core/entity_control.py",
        "utils.py",                      # clean_entity_id_and_mode — parses picker values
        "config/device_config_form.py",  # labels a picker value
    }
    offenders = _offenders(r'split\("\|"', allowed)
    assert not offenders, "Use device_relay(device) instead:\n" + "\n".join(offenders)


@pytest.mark.parametrize("pattern", [
    r'\.state\s*(==|!=)\s*(STATE_ON|STATE_OFF|"on"|"off")',
])
def test_on_off_semantics_live_only_in_is_entity_on(pattern):
    allowed = {
        "core/entity_control.py",
        "core/schedule.py",  # reads a schedule helper (input_boolean/schedule), not a device
    }
    offenders = _offenders(pattern, allowed)
    assert not offenders, (
        "Use is_entity_on(domain, state) — climate is on when it is not 'off':\n"
        + "\n".join(offenders)
    )


def test_offcycle_allocator_runs_go_through_trigger_reeval():
    # The re-run argument (last known total) is assembled in exactly one place. The
    # power_distribution sensor reads the same field only to display it.
    allowed = {"core/timed_run.py", "sensor/sensors/power_distribution.py"}
    offenders = _offenders(r'get\("total_power"', allowed)
    assert not offenders, (
        "Kick a re-run with _trigger_reeval(hass, config_entry, entry_data):\n"
        + "\n".join(offenders)
    )


def test_grid_sensor_is_interpreted_in_one_place():
    """Three readers (manual battery bypass, require_grid gate, grid listener) each parsed
    the voltage, the threshold and "unreadable" on their own — the gate's copy is where the
    mid-blackout sensor blip opened it. They may keep different VERDICTS (fail-closed vs
    hold-last vs change-only), but reading the sensor lives in core/grid.py."""
    allowed = {"core/grid.py"}
    offenders = _offenders(r"get\(CONF_GRID_MIN_VOLTAGE", allowed | {
        "config/solar_config.py", "config/solar_config_form.py",  # the settings form
    })
    assert not offenders, "Use core.grid helpers:\n" + "\n".join(offenders)


def test_device_commands_go_through_entity_control():
    """The watchdog's private OFF copy had no timeout: one hung relay stalled the fail-safe
    and left every device after it ON. Device commands live in core/entity_control.py;
    the only other service calls allowed are user-facing notifications."""
    offenders = []
    for path, text in _sources():
        rel = path.relative_to(PKG).as_posix()
        if rel == "core/entity_control.py":
            continue
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if "services.async_call(" not in line or line.lstrip().startswith("#"):
                continue
            window = " ".join(lines[i:i + 3])
            if "persistent_notification" in window:
                continue
            offenders.append(f"{rel}:{i + 1}: {line.strip()}")
    assert not offenders, (
        "Command devices via turn_on_entity / turn_off_entity / set_power_for_entity:\n"
        + "\n".join(offenders)
    )


def test_override_dicts_are_touched_only_through_core_overrides():
    # entry_data[ED_MANUAL_OVERRIDES] / [ED_GRID_FROZEN_OVERRIDES] are created, frozen,
    # thawed, expired and cleared by core/overrides.py. Spread over a dozen modules that
    # lifecycle is how 1.4.0 lost a force-on during a blackout. device_restore.py may hold
    # the dict only to (de)serialise it; entry_keys.py defines the key names.
    allowed = {"core/overrides.py", "core/device_restore.py", "core/entry_keys.py"}
    offenders = _offenders(
        r"ED_MANUAL_OVERRIDES|ED_GRID_FROZEN_OVERRIDES|[\"']manual_overrides[\"']"
        r"|[\"']grid_frozen_overrides[\"']",
        allowed,
    )
    assert not offenders, (
        "Use the functions in core/overrides.py, not the override dicts:\n" + "\n".join(offenders)
    )
