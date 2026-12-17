"""Outlet telemetry. No confirmed switching command."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import HomeAssistantError

from .entity import BestinEntity, register


async def async_setup_entry(hass, entry, async_add_entities):
    register(entry, async_add_entities, {"outlet"}, BestinOutlet)


class BestinOutlet(BestinEntity, SwitchEntity):
    @property
    def is_on(self):
        return self.device.state == "on"

    async def async_turn_on(self, **kwargs):
        raise HomeAssistantError("Read-only outlet")

    async def async_turn_off(self, **kwargs):
        raise HomeAssistantError("Read-only outlet")
