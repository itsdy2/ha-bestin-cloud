"""Binary lighting. Dimming and color are observations only."""

from typing import ClassVar

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.exceptions import HomeAssistantError

from .entity import BestinEntity, register


async def async_setup_entry(hass, entry, async_add_entities):
    register(
        entry, async_add_entities, {"light", "smartlight", "livinglight"}, BestinLight
    )


class BestinLight(BestinEntity, LightEntity):
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes: ClassVar = {ColorMode.ONOFF}

    @property
    def is_on(self):
        return self.device.state == "on"

    async def async_turn_on(self, **kwargs):
        if kwargs:
            raise HomeAssistantError("Only on/off supported")
        await self.coordinator.send(self.key, True)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.send(self.key, False)
