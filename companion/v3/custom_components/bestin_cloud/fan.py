"""Single-unit ventilation with three discrete speeds."""

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.percentage import (
    ordered_list_item_to_percentage,
    percentage_to_ordered_list_item,
)

from .codec import VENT_SPEEDS
from .entity import BestinEntity, register

_SPEEDS = list(VENT_SPEEDS)


async def async_setup_entry(hass, entry, async_add_entities):
    register(entry, async_add_entities, {"ventil"}, BestinFan)


class BestinFan(BestinEntity, FanEntity):
    _attr_speed_count = len(_SPEEDS)

    @property
    def supported_features(self):
        if not self.device.feature_id:
            return FanEntityFeature(0)
        return (
            FanEntityFeature.TURN_ON
            | FanEntityFeature.TURN_OFF
            | FanEntityFeature.SET_SPEED
        )

    @property
    def is_on(self):
        return self.device.state != "off"

    @property
    def percentage(self):
        state = self.device.state
        if state == "off":
            return 0
        if state in _SPEEDS:
            return ordered_list_item_to_percentage(_SPEEDS, state)
        return None

    @property
    def extra_state_attributes(self):
        return {**self.device.attributes, "level": self.device.state}

    async def async_turn_on(self, percentage=None, preset_mode=None, **kwargs):
        if preset_mode is not None or kwargs:
            raise HomeAssistantError("Only ventilation power and speed are supported")
        if percentage is None:
            await self.coordinator.send(self.key, True)
        else:
            await self.async_set_percentage(percentage)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.send(self.key, False)

    async def async_set_percentage(self, percentage):
        if type(percentage) is not int or not 0 <= percentage <= 100:
            raise HomeAssistantError("Invalid ventilation speed")
        if percentage == 0:
            await self.async_turn_off()
            return
        speed = percentage_to_ordered_list_item(_SPEEDS, percentage)
        await self.coordinator.send(self.key, True, speed=speed)
