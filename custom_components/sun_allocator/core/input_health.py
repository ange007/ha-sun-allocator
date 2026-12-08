"""Watch the configured input sensors and raise a Repairs issue when one is gone.

A deleted input entity does not crash anything: the calculation reads 0 for it and
fails safe (for example a missing PV voltage turns every MPPT reading into
"Invalid voltage or Vmp" and the excess stays at 0). That is the right reaction,
but it is silent, so the integration can run for weeks without allocating
anything. This module makes it visible in Settings -> Repairs and in the log.

Two thresholds, because the two cases mean different things:
- the entity does not exist in HA at all: flagged after INPUT_MISSING_ALERT_S, long
  enough to cover a slow integration start after a HA restart;
- the entity exists but stays unavailable/unknown: flagged only after
  INPUT_UNAVAILABLE_ALERT_S, because some inverters (cloud integrations,
  microinverters) legitimately go unavailable for a whole night.

The issue is deleted as soon as the entity reports a value again, or when the
entity is no longer part of the configuration.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import issue_registry as ir

from .entry_keys import ED_INPUT_HEALTH
from ..const import (
    DOMAIN,
    CONF_MPPT_INPUTS,
    CONF_PV_POWER,
    CONF_PV_VOLTAGE,
    CONF_CONSUMPTION,
    CONF_BATTERY_POWER,
    CONF_BATTERY_SOC_SENSOR,
    CONF_GRID_VOLTAGE_SENSOR,
    CONF_PV_FORECAST_SENSOR,
    CONF_TEMPERATURE_COMPENSATION_ENABLED,
    CONF_TEMPERATURE_SENSOR,
    CONF_SIM_ENABLED,
)
from .logger import log_info, log_warning

INPUT_MISSING_ALERT_S = 15 * 60
INPUT_UNAVAILABLE_ALERT_S = 24 * 3600
INPUT_HEALTH_CHECK_PERIOD_S = 60


KIND_MISSING = "missing"
KIND_UNAVAILABLE = "unavailable"


def issue_prefix(entry_id: str) -> str:
    """Prefix of every input issue raised for one config entry."""
    return f"input_missing_{entry_id}_"


def issue_id_for(entry_id: str, entity_id: str) -> str:
    """Repairs issue id for one input entity of one config entry."""
    return f"{issue_prefix(entry_id)}{entity_id}"


def configured_inputs(config: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Return (role, entity_id) for every input sensor the configuration reads."""
    inputs: List[Tuple[str, str]] = []
    mppts = config.get(CONF_MPPT_INPUTS) or []
    for idx, mppt in enumerate(mppts, start=1):
        suffix = f" (MPPT {idx})" if len(mppts) > 1 else ""
        if mppt.get(CONF_PV_POWER):
            inputs.append((f"PV power{suffix}", mppt[CONF_PV_POWER]))
        if mppt.get(CONF_PV_VOLTAGE):
            inputs.append((f"PV voltage{suffix}", mppt[CONF_PV_VOLTAGE]))
    for key, role in (
        (CONF_CONSUMPTION, "Consumption"),
        (CONF_BATTERY_POWER, "Battery power"),
        (CONF_BATTERY_SOC_SENSOR, "Battery SOC"),
        (CONF_GRID_VOLTAGE_SENSOR, "Grid voltage"),
        (CONF_PV_FORECAST_SENSOR, "PV forecast"),
    ):
        if config.get(key):
            inputs.append((role, config[key]))
    if config.get(CONF_TEMPERATURE_COMPENSATION_ENABLED) and config.get(
        CONF_TEMPERATURE_SENSOR
    ):
        inputs.append(("Temperature", config[CONF_TEMPERATURE_SENSOR]))
    return inputs


def _input_kind(hass, entity_id: str):
    """KIND_MISSING / KIND_UNAVAILABLE, or None when the entity has a value."""
    state = hass.states.get(entity_id)
    if state is None:
        return KIND_MISSING
    if state.state in (None, STATE_UNKNOWN, STATE_UNAVAILABLE):
        return KIND_UNAVAILABLE
    return None


def _existing_issue_ids(hass, entry_id: str) -> List[str]:
    prefix = issue_prefix(entry_id)
    registry = ir.async_get(hass)
    return [
        issue_id
        for (domain, issue_id) in list(registry.issues)
        if domain == DOMAIN and issue_id.startswith(prefix)
    ]


def check_inputs(
    hass, entry_id: str, entry_data: Dict[str, Any], config: Dict[str, Any], now: float
) -> Dict[str, Tuple[str, str]]:
    """Update the per-entity tracker and the Repairs issues.

    `now` is a monotonic-ish timestamp in seconds (time.time()). Returns the inputs
    currently flagged as {entity_id: (role, kind)}.
    """
    if config.get(CONF_SIM_ENABLED):
        # Simulation replaces the readings; a missing real sensor is expected there.
        return {}

    tracker: Dict[str, Dict[str, Any]] = entry_data.setdefault(ED_INPUT_HEALTH, {})
    inputs = configured_inputs(config)
    configured = {entity_id for _, entity_id in inputs}
    flagged: Dict[str, Tuple[str, str]] = {}
    keep_issue: set = set()

    for role, entity_id in inputs:
        kind = _input_kind(hass, entity_id)
        if kind is None:
            tracker.pop(entity_id, None)
            continue
        rec = tracker.get(entity_id)
        if rec is None or rec.get("kind") != kind:
            rec = {"since": now, "kind": kind, "reported": False}
            tracker[entity_id] = rec
        # Still not healthy: an issue raised before (even before a restart) stays.
        keep_issue.add(issue_id_for(entry_id, entity_id))
        limit = INPUT_MISSING_ALERT_S if kind == KIND_MISSING else INPUT_UNAVAILABLE_ALERT_S
        if now - rec["since"] < limit:
            continue
        flagged[entity_id] = (role, kind)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id_for(entry_id, entity_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"input_sensor_{kind}",
            translation_placeholders={"entity_id": entity_id, "role": role},
        )
        if not rec["reported"]:
            rec["reported"] = True
            log_warning(
                "Input sensor '%s' (%s) %s for %.0f min. SunAllocator reads it as 0, "
                "so the excess calculation is unreliable until it is fixed or "
                "replaced in the configuration.",
                entity_id, role,
                "does not exist" if kind == KIND_MISSING else "is unavailable",
                (now - rec["since"]) / 60,
            )

    for entity_id in [e for e in tracker if e not in configured]:
        tracker.pop(entity_id, None)

    for issue_id in _existing_issue_ids(hass, entry_id):
        if issue_id not in keep_issue:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            log_info("Input sensor issue cleared: %s", issue_id[len(issue_prefix(entry_id)):])

    return flagged
