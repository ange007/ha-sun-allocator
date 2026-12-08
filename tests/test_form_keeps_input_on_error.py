"""A step re-shown after a validation error must keep what the user just typed.

HA's frontend resets every field to the schema default whenever a step is returned —
including the re-show after an error. Our steps built that schema from the STORED config,
so each retry silently reverted the user's edits: fix the broken template, hit an error on
another field, and the template is back to the old broken text. It looked as if the value
"would not save".
"""

from unittest.mock import MagicMock

import pytest
import voluptuous as vol

from custom_components.sun_allocator.config.advanced_config import AdvancedConfigMixin
from custom_components.sun_allocator.config.device_config import DeviceConfigMixin
from custom_components.sun_allocator.config.temperature_config import TemperatureConfigMixin
from custom_components.sun_allocator.const import (
    CONF_DEVICE_CHECK_USABLE_TEMPLATE,
    CONF_DEVICE_CONTROL_MODE,
    CONF_DEVICE_DEBOUNCE_TIME,
    CONF_DEVICE_ENTITY,
    CONF_DEVICE_NAME,
    CONF_DEVICE_PRIORITY,
    CONF_HYSTERESIS_W,
    CONF_TEMPERATURE_SENSOR,
    CONF_TEMP_COEFFICIENT_VOC,
    CONF_START_TIME,
    NONE_OPTION,
)

STORED_TEMPLATE = "{{ states('sensor.old')|float > 22.0 }}"
TYPED_TEMPLATE = "{{ states('sensor.new')|float(0) > 22.0 }}"


class _Capture:
    """Minimal stand-in for the HA flow base: records what the step would render."""

    def __init__(self):
        self.hass = MagicMock()
        self.shown = None

    def async_show_form(self, *, step_id, data_schema, errors=None, **_kw):
        self.shown = {"step_id": step_id, "schema": data_schema, "errors": errors or {}}
        return self.shown

    def rendered_defaults(self):
        """The values the user sees: each field's default, read straight off the schema
        markers (no validation — a TemplateSelector refuses to validate outside HA's loop)."""
        out = {}
        for marker in self.shown["schema"].schema:
            default = getattr(marker, "default", vol.UNDEFINED)
            if default is not vol.UNDEFINED:
                out[str(marker)] = default()
        return out


class _DeviceFlow(_Capture, DeviceConfigMixin):
    def __init__(self, device):
        super().__init__()
        self._device_config = dict(device)
        self._devices = [self._device_config]
        self._action = "edit"
        self._device_index = 0

    def _get_entry_data(self):
        return None

    def _global_sharing_soc(self):
        return 0.0

    def _global_protection_soc(self):
        return 0.0

    def _proportional_select_for(self, hass, entity_id):
        return None


def _device():
    return {
        "device_id": "d1",
        CONF_DEVICE_NAME: "AC",
        CONF_DEVICE_ENTITY: "switch.konditsioner_switch",
        CONF_DEVICE_CONTROL_MODE: "on_off",
        CONF_DEVICE_PRIORITY: "50",
        CONF_DEVICE_CHECK_USABLE_TEMPLATE: STORED_TEMPLATE,
        CONF_DEVICE_DEBOUNCE_TIME: 30,
    }


@pytest.mark.asyncio
async def test_device_advanced_keeps_typed_template_after_error():
    """The reported case: the corrected template must survive a failed submit."""
    flow = _DeviceFlow(_device())
    flow._validate_advanced_settings = lambda _ui: {
        CONF_DEVICE_CHECK_USABLE_TEMPLATE: "invalid_check_usable_template"
    }
    submitted = {CONF_DEVICE_CHECK_USABLE_TEMPLATE: TYPED_TEMPLATE, CONF_DEVICE_DEBOUNCE_TIME: 45}

    await flow.async_step_device_advanced(submitted)

    assert flow.shown["errors"]
    shown = flow.rendered_defaults()
    assert shown[CONF_DEVICE_CHECK_USABLE_TEMPLATE] == TYPED_TEMPLATE
    assert float(shown[CONF_DEVICE_DEBOUNCE_TIME]) == 45
    # Nothing is committed while the step is still failing.
    assert flow._device_config[CONF_DEVICE_CHECK_USABLE_TEMPLATE] == STORED_TEMPLATE


@pytest.mark.asyncio
async def test_device_name_step_keeps_the_newly_picked_entity_after_error():
    """Picking the replacement entity and failing on the name must not snap back to the
    dead entity — and the picker value must not get its mode suffix appended twice."""
    flow = _DeviceFlow(_device())
    flow._get_device_entities = lambda _h: {"all_entities": [
        (NONE_OPTION, NONE_OPTION, ""),
        ("switch.konditsioner_switch_1|on_off", "AC switch 1", "AC switch 1"),
    ]}
    flow._validate_device_name = lambda _ui: {CONF_DEVICE_NAME: "name_required"}

    await flow.async_step_device_name_type(
        {CONF_DEVICE_NAME: "", CONF_DEVICE_ENTITY: "switch.konditsioner_switch_1|on_off"}
    )

    assert flow.rendered_defaults()[CONF_DEVICE_ENTITY] == "switch.konditsioner_switch_1|on_off"


@pytest.mark.asyncio
async def test_device_basic_keeps_typed_values_after_error():
    flow = _DeviceFlow(_device())
    flow._validate_basic_settings = lambda _ui: {CONF_DEVICE_PRIORITY: "invalid_priority"}

    await flow.async_step_device_basic_settings({CONF_DEVICE_PRIORITY: "100"})

    assert flow.rendered_defaults()[CONF_DEVICE_PRIORITY] == "100"


@pytest.mark.asyncio
async def test_device_schedule_keeps_typed_values_after_error():
    flow = _DeviceFlow({**_device(), CONF_START_TIME: "07:00"})
    flow._validate_schedule_config = lambda _ui: {CONF_START_TIME: "invalid_time_format"}

    await flow.async_step_device_schedule({CONF_START_TIME: "08:30"})

    assert flow.rendered_defaults()[CONF_START_TIME] == "08:30"


@pytest.mark.asyncio
async def test_first_display_still_shows_stored_values():
    """No submit yet → exactly the stored config, as before."""
    flow = _DeviceFlow(_device())
    await flow.async_step_device_advanced(None)
    assert flow.rendered_defaults()[CONF_DEVICE_CHECK_USABLE_TEMPLATE] == STORED_TEMPLATE


class _HubFlow(_Capture, AdvancedConfigMixin, TemperatureConfigMixin):
    def __init__(self):
        super().__init__()
        self._solar_config = {
            CONF_HYSTERESIS_W: 50.0,
            CONF_TEMPERATURE_SENSOR: "sensor.outdoor",
            CONF_TEMP_COEFFICIENT_VOC: -0.28,
        }


@pytest.mark.asyncio
async def test_advanced_settings_keep_typed_values_after_error():
    flow = _HubFlow()
    flow._validate_advanced_config = lambda _ui: {CONF_HYSTERESIS_W: "invalid"}

    await flow.async_step_advanced_settings({CONF_HYSTERESIS_W: 120.0})

    assert float(flow.rendered_defaults()[CONF_HYSTERESIS_W]) == 120.0


@pytest.mark.asyncio
async def test_temperature_settings_keep_typed_values_after_error():
    flow = _HubFlow()
    flow._validate_temperature_config = lambda _ui: {CONF_TEMP_COEFFICIENT_VOC: "invalid"}

    await flow.async_step_temperature_compensation(
        {CONF_TEMPERATURE_SENSOR: "sensor.roof", CONF_TEMP_COEFFICIENT_VOC: -0.31}
    )

    shown = flow.rendered_defaults()
    assert shown[CONF_TEMPERATURE_SENSOR] == "sensor.roof"
    assert float(shown[CONF_TEMP_COEFFICIENT_VOC]) == -0.31


# --- hub-level steps living on the options flow itself ----------------------

from custom_components.sun_allocator.config import SunAllocatorOptionsFlowHandler  # noqa: E402
from custom_components.sun_allocator.const import (  # noqa: E402
    CONF_MPPT_COUNT,
    CONF_MPPT_INPUTS,
    CONF_PANEL_COUNT,
    CONF_PV_POWER,
    CONF_PV_VOLTAGE,
    CONF_CONSUMPTION,
)


def _options_flow(solar):
    flow = SunAllocatorOptionsFlowHandler(MagicMock())
    flow.hass = MagicMock()
    flow._solar_config = dict(solar)
    return flow


def _marker_defaults(result):
    out = {}
    for marker in result["data_schema"].schema:
        default = getattr(marker, "default", vol.UNDEFINED)
        if default is not vol.UNDEFINED:
            out[str(marker)] = default()
    return out


MPPT_A = {CONF_PV_POWER: "sensor.pv1_power", CONF_PV_VOLTAGE: "sensor.pv1_voltage",
          "vmp": 41.5, "imp": 13.2, "voc": 49.6, "isc": 13.9, CONF_PANEL_COUNT: 4,
          "panel_configuration": "series"}
MPPT_B = {**MPPT_A, CONF_PV_POWER: "sensor.pv2_power", CONF_PV_VOLTAGE: "sensor.pv2_voltage"}


@pytest.mark.asyncio
async def test_mppt_step_keeps_typed_values_after_a_duplicate_sensor_error():
    """Second tracker, the user picks tracker 1's power sensor by mistake and also edits
    the panel count: after the error only the sensor needs fixing — the count stays."""
    flow = _options_flow({CONF_MPPT_COUNT: 2, CONF_MPPT_INPUTS: [MPPT_A]})
    flow._existing_mppt_inputs = [MPPT_A, MPPT_B]

    submitted = {**MPPT_B, CONF_PV_POWER: "sensor.pv1_power", CONF_PANEL_COUNT: 6}
    result = await flow.async_step_mppt_input(submitted)

    assert result["errors"] == {CONF_PV_POWER: "duplicate_mppt_sensor"}
    shown = _marker_defaults(result)
    assert int(shown[CONF_PANEL_COUNT]) == 6
    assert shown[CONF_PV_POWER] == "sensor.pv1_power"


@pytest.mark.asyncio
async def test_hub_settings_keep_typed_values_after_error():
    flow = _options_flow({CONF_MPPT_COUNT: 1, CONF_CONSUMPTION: "sensor.load_old",
                          CONF_MPPT_INPUTS: [MPPT_A]})

    result = await flow.async_step_settings(
        {CONF_MPPT_COUNT: "9", CONF_CONSUMPTION: "sensor.load_new",
         "advanced_settings_enabled": True}
    )

    assert result["errors"] == {CONF_MPPT_COUNT: "invalid_mppt_count"}
    shown = _marker_defaults(result)
    assert shown[CONF_CONSUMPTION] == "sensor.load_new"
    assert shown["advanced_settings_enabled"] is True


# --- nothing observable changes until the device is actually saved ----------

from custom_components.sun_allocator.const import CONF_AUTO_CONTROL_ENABLED  # noqa: E402


class _SyncFlow(_DeviceFlow):
    def __init__(self, device, switch):
        super().__init__(device)
        self._entry = {"auto_control_switches": {"d1": switch}}
        self.config_entry = MagicMock(data={"devices": self._devices})
        self.hass.config_entries.async_update_entry = MagicMock()

    def _get_entry_data(self):
        return self._entry

    async def async_step_manage_devices(self, user_input=None):
        return {"type": "menu"}


@pytest.mark.asyncio
async def test_auto_control_switch_is_not_synced_before_the_device_is_saved():
    """Abandoning the flow after the Basic step (e.g. stuck on an Advanced-step error) must
    not leave the switch showing a state the config entry — which the allocator reads —
    never received."""
    switch = MagicMock(is_on=False)
    flow = _SyncFlow({**_device(), CONF_AUTO_CONTROL_ENABLED: False}, switch)
    flow._validate_basic_settings = lambda _ui: {}
    flow._validate_advanced_settings = lambda _ui: {
        CONF_DEVICE_CHECK_USABLE_TEMPLATE: "invalid_check_usable_template"
    }

    await flow.async_step_device_basic_settings({CONF_AUTO_CONTROL_ENABLED: True})
    await flow.async_step_device_advanced({CONF_DEVICE_CHECK_USABLE_TEMPLATE: "{{ bad"})

    switch.sync_state.assert_not_called()


@pytest.mark.asyncio
async def test_auto_control_switch_is_synced_once_the_device_is_saved():
    switch = MagicMock(is_on=False)
    flow = _SyncFlow({**_device(), CONF_AUTO_CONTROL_ENABLED: False,
                      "schedule_mode": "disabled"}, switch)
    flow._validate_basic_settings = lambda _ui: {}
    flow._validate_advanced_settings = lambda _ui: {}

    await flow.async_step_device_basic_settings({CONF_AUTO_CONTROL_ENABLED: True})
    await flow.async_step_device_advanced({CONF_DEVICE_DEBOUNCE_TIME: 30})

    flow.hass.config_entries.async_update_entry.assert_called_once()
    switch.sync_state.assert_called_once_with(True)
