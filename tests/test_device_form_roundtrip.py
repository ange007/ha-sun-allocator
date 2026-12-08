"""A saved device must always reopen in the edit form and save again unchanged.

The entity picker only lists entities that are live right now (on/off switches, climate
rows derived from the current ``hvac_modes``, dimmer rows only for dimmable lights). The
stored entity is used as the field default. If it is not among the options — the device
went ``unavailable``, its integration was replaced, a light lost its dimmer capability —
HA rejects the form with "value must be one of …" and the user cannot save the device at
all, not even to pick the replacement entity.
"""

import pytest
import voluptuous as vol

from custom_components.sun_allocator.config.device_config_form import (
    build_device_name_selection_schema,
)
from custom_components.sun_allocator.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_ENTITY,
    CONF_DEVICE_CONTROL_MODE,
    CONF_DEVICE_ENTITY_FRIENDLY_NAME,
    CONTROL_MODE_ON_OFF,
    CONTROL_MODE_PROPORTIONAL,
    NONE_OPTION,
)


def _entities(*values):
    rows = [(NONE_OPTION, NONE_OPTION, "")]
    rows += [(v, f"label {v}", "") for v in values]
    return {"all_entities": rows}


def _options(schema):
    for key, validator in schema.schema.items():
        if key == CONF_DEVICE_ENTITY:
            return [o["value"] for o in validator.config["options"]]
    raise AssertionError("entity field missing")


def _resave(schema, name="Dev"):
    """What HA does when the user just presses Submit on the edit form."""
    return schema({CONF_DEVICE_NAME: name})


@pytest.mark.parametrize(
    "stored, live_options, expected_value",
    [
        # xtend_tuya → tuya migration: the old switch is permanently unavailable, so the
        # on/off filter drops it from the list.
        (
            {CONF_DEVICE_ENTITY: "switch.konditsioner_switch",
             CONF_DEVICE_CONTROL_MODE: CONTROL_MODE_ON_OFF},
            ["switch.konditsioner_switch_1|on_off"],
            "switch.konditsioner_switch|on_off",
        ),
        # Climate offline: with no hvac_modes the picker falls back to a bare entity_id,
        # which never equals the stored "entity|hvac_mode".
        (
            {CONF_DEVICE_ENTITY: "climate.floor", "hvac_mode": "heat_cool"},
            ["climate.floor"],
            "climate.floor|heat_cool",
        ),
        # A dimmer that is currently not reported as dimmable only gets the (Switch) row.
        (
            {CONF_DEVICE_ENTITY: "light.dimmer",
             CONF_DEVICE_CONTROL_MODE: CONTROL_MODE_PROPORTIONAL},
            ["light.dimmer|on_off"],
            "light.dimmer|proportional",
        ),
    ],
    ids=["unavailable-switch", "unavailable-climate", "dimmer-lost-capability"],
)
def test_stored_entity_missing_from_live_list_still_resaves(stored, live_options, expected_value):
    schema = build_device_name_selection_schema(_entities(*live_options), stored)

    result = _resave(schema)

    assert result[CONF_DEVICE_ENTITY] == expected_value
    # The replacement is still offered — the user must be able to move to it.
    for value in live_options:
        assert value in _options(schema)


def test_live_stored_entity_is_not_duplicated():
    stored = {CONF_DEVICE_ENTITY: "switch.boiler", CONF_DEVICE_CONTROL_MODE: CONTROL_MODE_ON_OFF}
    schema = build_device_name_selection_schema(_entities("switch.boiler|on_off"), stored)

    assert _options(schema).count("switch.boiler|on_off") == 1
    assert _resave(schema)[CONF_DEVICE_ENTITY] == "switch.boiler|on_off"


def test_missing_entity_is_labelled_as_unavailable():
    """Otherwise the dead entity looks like a normal choice and the user will not realise
    they need to switch to the replacement."""
    stored = {
        CONF_DEVICE_ENTITY: "switch.konditsioner_switch",
        CONF_DEVICE_ENTITY_FRIENDLY_NAME: "Кондиціонер",
    }
    schema = build_device_name_selection_schema(_entities(), stored)
    validator = schema.schema[next(k for k in schema.schema if k == CONF_DEVICE_ENTITY)]
    row = next(o for o in validator.config["options"]
               if o["value"] == "switch.konditsioner_switch|on_off")

    assert "Кондиціонер" in row["label"]
    assert "unavailable" in row["label"].lower()


def test_new_device_default_still_none():
    schema = build_device_name_selection_schema(_entities("switch.a|on_off"), {})
    assert _resave(schema)[CONF_DEVICE_ENTITY] == NONE_OPTION


def test_value_outside_options_is_still_rejected():
    """The fix must not turn the picker into free text."""
    schema = build_device_name_selection_schema(_entities("switch.a|on_off"), {})
    with pytest.raises(vol.Invalid):
        schema({CONF_DEVICE_NAME: "x", CONF_DEVICE_ENTITY: "switch.nope|on_off"})


# --- save side: processing the submitted value -------------------------------

from unittest.mock import MagicMock  # noqa: E402

from custom_components.sun_allocator.config.device_config import DeviceConfigMixin  # noqa: E402


class _Flow(DeviceConfigMixin):
    def __init__(self, device_config):
        self.hass = MagicMock()
        self._device_config = dict(device_config)

    def _proportional_select_for(self, hass, entity_id):
        return None


def test_resaving_an_unavailable_entity_keeps_its_friendly_name():
    """The dead entity is not in the live list, so the lookup finds nothing — a plain
    re-save must not wipe the stored name (it is the device's model label in HA)."""
    flow = _Flow({
        CONF_DEVICE_ENTITY: "switch.konditsioner_switch",
        CONF_DEVICE_ENTITY_FRIENDLY_NAME: "Кондиціонер",
    })
    out = flow._process_device_input(
        {CONF_DEVICE_NAME: "AC", CONF_DEVICE_ENTITY: "switch.konditsioner_switch|on_off"},
        _entities("switch.konditsioner_switch_1|on_off"),
    )
    assert out[CONF_DEVICE_ENTITY] == "switch.konditsioner_switch"
    assert out[CONF_DEVICE_ENTITY_FRIENDLY_NAME] == "Кондиціонер"


def test_switching_to_the_replacement_does_not_carry_the_old_name():
    flow = _Flow({
        CONF_DEVICE_ENTITY: "switch.konditsioner_switch",
        CONF_DEVICE_ENTITY_FRIENDLY_NAME: "Кондиціонер",
    })
    entities = {"all_entities": [
        (NONE_OPTION, NONE_OPTION, ""),
        ("switch.konditsioner_switch_1|on_off", "label", "Кондиціонер Switch 1"),
    ]}
    out = flow._process_device_input(
        {CONF_DEVICE_NAME: "AC", CONF_DEVICE_ENTITY: "switch.konditsioner_switch_1|on_off"},
        entities,
    )
    assert out[CONF_DEVICE_ENTITY] == "switch.konditsioner_switch_1"
    assert out[CONF_DEVICE_ENTITY_FRIENDLY_NAME] == "Кондиціонер Switch 1"


def test_resaving_an_unavailable_climate_keeps_its_hvac_mode():
    flow = _Flow({CONF_DEVICE_ENTITY: "climate.floor", "hvac_mode": "heat_cool"})
    out = flow._process_device_input(
        {CONF_DEVICE_NAME: "Floor", CONF_DEVICE_ENTITY: "climate.floor|heat_cool"},
        _entities("climate.floor"),
    )
    assert out[CONF_DEVICE_ENTITY] == "climate.floor"
    assert out["hvac_mode"] == "heat_cool"
