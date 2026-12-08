"""Schedule and usability filter: skip (and switch off) devices that must not run now."""

from homeassistant.const import STATE_UNKNOWN, STATE_UNAVAILABLE
from homeassistant.exceptions import TemplateError
from homeassistant.helpers.template import Template

from .constants_internal import SUPPORTED_DOMAINS
from .entity_control import is_entity_on, turn_off_entity, device_relay
from .logger import log_debug, log_warning
from .schedule import is_device_in_schedule
from ..const import CONF_DEVICE_NAME, CONF_DEVICE_CHECK_USABLE_TEMPLATE


async def _filter_device(hass, device, now):
    """Filter out devices that are unavailable, unsupported, or outside of their schedule."""
    device_name = device.get(CONF_DEVICE_NAME)
    relay_entity, _ = device_relay(device)

    service_domain = (
        relay_entity.split(".")[0] if relay_entity and "." in relay_entity else None
    )

    if not relay_entity or service_domain not in SUPPORTED_DOMAINS:
        log_warning(f"Device '{device_name}' skipped: Unsupported or missing entity_id: {relay_entity}")
        return "Unsupported or missing entity_id"

    relay_state_obj = hass.states.get(relay_entity)
    if relay_state_obj is None or relay_state_obj.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        log_debug(f"Device '{device_name}' skipped: Entity {relay_entity} not found or unavailable.")
        return "Entity unavailable or not found"

    if not is_device_in_schedule(device, now, hass):
        log_debug(f"Device '{device_name}' skipped: Outside of schedule.")
        if is_entity_on(service_domain, relay_state_obj):
            await turn_off_entity(hass, relay_entity, device_name)
        return "Outside of schedule"

    usable_template = device.get(CONF_DEVICE_CHECK_USABLE_TEMPLATE)
    if usable_template:
        try:
            usable = Template(usable_template, hass).async_render(parse_result=True)
        except TemplateError as exc:
            # Broken template → fail-open (don't block a device over a typo), but warn.
            log_warning(
                f"Device '{device_name}': check_usable template error, treating as "
                f"usable: {exc}"
            )
            usable = True
        if not usable:
            log_debug(f"Device '{device_name}' skipped: check_usable template is falsy.")
            if is_entity_on(service_domain, relay_state_obj):
                await turn_off_entity(hass, relay_entity, device_name)
            return "Not usable (template)"

    return None
