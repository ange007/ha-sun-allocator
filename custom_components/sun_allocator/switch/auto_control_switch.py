"""Auto-control runtime switch entity for SunAllocator devices."""

from __future__ import annotations
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.entity import DeviceInfo

from ..core.entry_keys import (
    ED_AUTO_CONTROL_SWITCHES,
    ED_COMMAND_RETRIES,
    ED_DEVICE_ON_STATE,
    ED_LAST_CONTROLLED_AT,
    ED_SKIP_RELOAD,
    ED_UNSUB_AUTO_CONTROL,
)
from ..const import (
    DOMAIN,
    CONF_DEVICE_ID,
    CONF_DEVICES,
    CONF_AUTO_CONTROL_ENABLED,
    CONF_DEVICE_TURN_OFF_ON_AUTO_CONTROL_DISABLE,
)
from ..core.entity_control import turn_off_entity, device_relay
from ..core.overrides import clear_device_overrides
from ..sensor.utils import get_device_info


class SunAllocatorDeviceAutoControlSwitch(SwitchEntity):
    """Runtime toggle for auto-control of a single device.

    State is driven by config_entry data (``CONF_AUTO_CONTROL_ENABLED``).
    Toggling persists to the config entry without triggering a reload (via the
    ``_skip_reload`` flag consumed by the entry update listener).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "auto_control"
    _attr_icon = "mdi:auto-fix"
    _attr_should_poll = False

    def __init__(self, hass, entry_id: str, device_config: dict[str, Any]) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._device_id = device_config.get(CONF_DEVICE_ID)
        self._device_config = device_config
        self._attr_unique_id = f"{entry_id}_{self._device_id}_auto_control"
        self._is_on = bool(device_config.get(CONF_AUTO_CONTROL_ENABLED, True))

    @property
    def device_info(self) -> DeviceInfo:
        return get_device_info(self._hass, self._device_config, self._entry_id)

    @property
    def is_on(self) -> bool:
        return self._is_on

    def _entry_data(self) -> dict | None:
        """Return entry_data dict or None if not available."""
        return self._hass.data.get(DOMAIN, {}).get(self._entry_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        entry_data = self._entry_data()
        if entry_data is not None:
            entry_data.setdefault(ED_AUTO_CONTROL_SWITCHES, {})[self._device_id] = self

    async def async_will_remove_from_hass(self) -> None:
        entry_data = self._entry_data()
        if entry_data is not None:
            entry_data.get(ED_AUTO_CONTROL_SWITCHES, {}).pop(self._device_id, None)

    def sync_state(self, is_on: bool) -> None:
        """Sync state from config flow without persisting back to the config entry."""
        self._is_on = is_on
        self.async_write_ha_state()

    async def _persist_to_config(self, is_on: bool) -> None:
        """Persist new auto_control state to the config entry without reloading it."""
        config_entry = self._hass.config_entries.async_get_entry(self._entry_id)
        if config_entry is None:
            return
        devices = list(config_entry.data.get(CONF_DEVICES, []))
        changed = False
        for i, dev in enumerate(devices):
            if dev.get(CONF_DEVICE_ID) == self._device_id:
                if dev.get(CONF_AUTO_CONTROL_ENABLED) != is_on:
                    devices[i] = {**dev, CONF_AUTO_CONTROL_ENABLED: is_on}
                    changed = True
                break
        if changed:
            entry_data = self._entry_data() or {}
            entry_data[ED_SKIP_RELOAD] = True
            self._hass.config_entries.async_update_entry(
                config_entry, data={**config_entry.data, CONF_DEVICES: devices}
            )

    async def _reeval(self) -> None:
        """Kick an immediate allocation run so an enable/disable takes effect at once,
        not only on the next natural excess change (which may be far off — e.g. at night
        when the excess sensor is a steady 0 W, leaving the toggle without effect for
        minutes/hours)."""
        entry_data = self._entry_data()
        config_entry = self._hass.config_entries.async_get_entry(self._entry_id)
        if entry_data is None or config_entry is None:
            return
        from ..core.timed_run import _trigger_reeval

        await _trigger_reeval(self._hass, config_entry, entry_data)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._is_on = True
        entry_data = self._entry_data()
        if entry_data:
            # Clean slate so re-entering auto-control is a FRESH evaluation, never misread
            # as a user toggle: an autonomous state change WHILE auto was disabled (e.g. a
            # climate thermostat cycling off) would otherwise stick a phantom manual
            # override via _detect_external_change on the first cycle back, leaving the
            # device permanently in `manual_override` and never auto-controlled again.
            clear_device_overrides(entry_data, self._device_id)
            for key in (
                ED_DEVICE_ON_STATE, ED_LAST_CONTROLLED_AT, ED_COMMAND_RETRIES,
            ):
                d = entry_data.get(key)
                if isinstance(d, dict):
                    d.pop(self._device_id, None)
        self.async_write_ha_state()
        await self._persist_to_config(True)

        # If auto-control infrastructure was not set up at startup (no devices
        # had auto_control_enabled=True), set it up now so the excess sensor
        # listener, probe timer, and watchdog timer exist for future cycles.
        entry_data = self._entry_data()
        config_entry = self._hass.config_entries.async_get_entry(self._entry_id)
        if entry_data and config_entry and not entry_data.get(ED_UNSUB_AUTO_CONTROL):
            from .. import setup_auto_control
            await setup_auto_control(self._hass, config_entry)

        await self._reeval()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._is_on = False
        self.async_write_ha_state()
        await self._persist_to_config(False)
        config_entry = self._hass.config_entries.async_get_entry(self._entry_id)
        if config_entry:
            dev_cfg = next(
                (d for d in config_entry.data.get(CONF_DEVICES, []) if d.get(CONF_DEVICE_ID) == self._device_id),
                self._device_config,
            )
            if dev_cfg.get(CONF_DEVICE_TURN_OFF_ON_AUTO_CONTROL_DISABLE, False):
                relay_entity, _ = device_relay(dev_cfg)
                if relay_entity:
                    await turn_off_entity(self._hass, relay_entity, dev_cfg.get("device_name", ""))
        await self._reeval()
