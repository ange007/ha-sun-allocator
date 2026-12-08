"""Input sensors that disappear must surface as a Repairs issue, not fail silently.

Live case (Nov 2026): a firmware change on the inverter's ESPHome node removed
sensor.pv1_voltage. The MPPT method then reported "Invalid voltage or Vmp" for ten
days, the excess stayed at 0 and nothing was ever allocated, with no warning anywhere.
"""

from unittest.mock import MagicMock

import pytest

from custom_components.sun_allocator.core import input_health as ih
from custom_components.sun_allocator.const import DOMAIN

ENTRY = "entry1"

CONFIG = {
    "mppt_inputs": [{"pv_power": "sensor.pv1_power", "pv_voltage": "sensor.pv1_voltage"}],
    "consumption": "sensor.load",
    "battery_power": "sensor.batt",
    "battery_soc_sensor": "sensor.soc",
    "grid_voltage_sensor": "sensor.grid",
    "temperature_sensor": "sensor.temp",
}


class _St:
    def __init__(self, state):
        self.state = state


class _FakeIssues:
    """Stand-in for homeassistant.helpers.issue_registry."""

    IssueSeverity = MagicMock()

    def __init__(self):
        self.issues = {}

    def async_get(self, hass):
        return self

    def async_create_issue(self, hass, domain, issue_id, **kw):
        self.issues[(domain, issue_id)] = kw

    def async_delete_issue(self, hass, domain, issue_id):
        self.issues.pop((domain, issue_id), None)


@pytest.fixture
def reg(monkeypatch):
    fake = _FakeIssues()
    monkeypatch.setattr(ih, "ir", fake)
    return fake


def _hass(states):
    hass = MagicMock()
    hass.states.get.side_effect = lambda eid: (
        _St(states[eid]) if eid in states else None
    )
    return hass


HEALTHY = {e: "1" for e in (
    "sensor.pv1_power", "sensor.pv1_voltage", "sensor.load", "sensor.batt",
    "sensor.soc", "sensor.grid",
)}


def _iid(entity_id):
    return ih.issue_id_for(ENTRY, entity_id)


def test_configured_inputs_lists_every_sensor_read():
    roles = dict((e, r) for r, e in ih.configured_inputs(CONFIG))
    assert roles == {
        "sensor.pv1_power": "PV power",
        "sensor.pv1_voltage": "PV voltage",
        "sensor.load": "Consumption",
        "sensor.batt": "Battery power",
        "sensor.soc": "Battery SOC",
        "sensor.grid": "Grid voltage",
    }  # temperature only with compensation enabled
    cfg = dict(CONFIG, temperature_compensation_enabled=True)
    assert ("Temperature", "sensor.temp") in ih.configured_inputs(cfg)


def test_multi_mppt_roles_are_numbered():
    cfg = {"mppt_inputs": [{"pv_voltage": "sensor.a"}, {"pv_voltage": "sensor.b"}]}
    assert ih.configured_inputs(cfg) == [
        ("PV voltage (MPPT 1)", "sensor.a"),
        ("PV voltage (MPPT 2)", "sensor.b"),
    ]


def test_deleted_entity_raises_issue_after_grace(reg):
    states = dict(HEALTHY)
    del states["sensor.pv1_voltage"]
    hass, ed = _hass(states), {}

    assert ih.check_inputs(hass, ENTRY, ed, CONFIG, 1000.0) == {}
    assert reg.issues == {}  # a slow start after a restart is not a fault

    flagged = ih.check_inputs(hass, ENTRY, ed, CONFIG, 1000.0 + ih.INPUT_MISSING_ALERT_S)
    assert flagged == {"sensor.pv1_voltage": ("PV voltage", ih.KIND_MISSING)}
    issue = reg.issues[(DOMAIN, _iid("sensor.pv1_voltage"))]
    assert issue["translation_key"] == "input_sensor_missing"
    assert issue["translation_placeholders"]["entity_id"] == "sensor.pv1_voltage"
    assert issue["is_fixable"] is False


def test_night_unavailable_is_not_flagged_but_a_dead_day_is(reg):
    states = dict(HEALTHY, **{"sensor.pv1_power": "unavailable"})
    hass, ed = _hass(states), {}
    ih.check_inputs(hass, ENTRY, ed, CONFIG, 0.0)
    assert ih.check_inputs(hass, ENTRY, ed, CONFIG, 14 * 3600.0) == {}
    assert reg.issues == {}
    flagged = ih.check_inputs(hass, ENTRY, ed, CONFIG, ih.INPUT_UNAVAILABLE_ALERT_S)
    assert flagged == {"sensor.pv1_power": ("PV power", ih.KIND_UNAVAILABLE)}


def test_recovery_clears_issue_and_restarts_the_clock(reg):
    states = dict(HEALTHY)
    del states["sensor.pv1_voltage"]
    hass, ed = _hass(states), {}
    ih.check_inputs(hass, ENTRY, ed, CONFIG, 0.0)
    ih.check_inputs(hass, ENTRY, ed, CONFIG, ih.INPUT_MISSING_ALERT_S)
    assert (DOMAIN, _iid("sensor.pv1_voltage")) in reg.issues

    states["sensor.pv1_voltage"] = "350.0"
    ih.check_inputs(hass, ENTRY, ed, CONFIG, ih.INPUT_MISSING_ALERT_S + 60)
    assert reg.issues == {}
    assert ed["_input_health"] == {}


def test_issue_survives_restart_while_still_missing(reg):
    """After a HA restart the tracker is empty; an existing issue for a sensor that
    is still gone must not flicker away and come back 15 minutes later."""
    states = dict(HEALTHY)
    del states["sensor.pv1_voltage"]
    reg.issues[(DOMAIN, _iid("sensor.pv1_voltage"))] = {}
    ih.check_inputs(_hass(states), ENTRY, {}, CONFIG, 0.0)
    assert (DOMAIN, _iid("sensor.pv1_voltage")) in reg.issues


def test_issue_for_entity_no_longer_configured_is_removed(reg):
    reg.issues[(DOMAIN, _iid("sensor.old_voltage"))] = {}
    reg.issues[(DOMAIN, ih.issue_id_for("other_entry", "sensor.x"))] = {}
    reg.issues[("other_domain", _iid("sensor.y"))] = {}
    ih.check_inputs(_hass(HEALTHY), ENTRY, {}, CONFIG, 0.0)
    assert (DOMAIN, _iid("sensor.old_voltage")) not in reg.issues
    # other entries and other integrations are left alone
    assert (DOMAIN, ih.issue_id_for("other_entry", "sensor.x")) in reg.issues
    assert ("other_domain", _iid("sensor.y")) in reg.issues


def test_simulation_mode_skips_the_check(reg):
    hass, ed = _hass({}), {}
    cfg = dict(CONFIG, sim_enabled=True)
    ih.check_inputs(hass, ENTRY, ed, cfg, 0.0)
    assert ih.check_inputs(hass, ENTRY, ed, cfg, ih.INPUT_UNAVAILABLE_ALERT_S) == {}
    assert reg.issues == {}


def test_warning_logged_once_per_outage(reg, monkeypatch):
    calls = []
    monkeypatch.setattr(ih, "log_warning", lambda *a, **k: calls.append(a))
    states = dict(HEALTHY)
    del states["sensor.pv1_voltage"]
    hass, ed = _hass(states), {}
    for t in range(0, 3 * ih.INPUT_MISSING_ALERT_S, 60):
        ih.check_inputs(hass, ENTRY, ed, CONFIG, float(t))
    assert len(calls) == 1


def test_unavailable_issue_uses_its_own_text(reg):
    states = dict(HEALTHY, **{"sensor.batt": "unavailable"})
    hass, ed = _hass(states), {}
    ih.check_inputs(hass, ENTRY, ed, CONFIG, 0.0)
    ih.check_inputs(hass, ENTRY, ed, CONFIG, ih.INPUT_UNAVAILABLE_ALERT_S)
    issue = reg.issues[(DOMAIN, _iid("sensor.batt"))]
    assert issue["translation_key"] == "input_sensor_unavailable"


@pytest.mark.parametrize("lang", ["en", "uk"])
def test_issue_texts_exist_for_every_kind(lang):
    import json
    import pathlib

    path = (pathlib.Path(ih.__file__).parents[1] / "translations" / f"{lang}.json")
    issues = json.loads(path.read_text(encoding="utf-8"))["issues"]
    for kind in (ih.KIND_MISSING, ih.KIND_UNAVAILABLE):
        text = issues[f"input_sensor_{kind}"]
        assert "{entity_id}" in text["title"]
        assert "{role}" in text["description"]
