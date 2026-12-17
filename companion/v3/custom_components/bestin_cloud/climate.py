"""Heating only. A temperature change preserves the current power state."""

from typing import ClassVar

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError

from .entity import BestinEntity, register


async def async_setup_entry(hass, entry, async_add_entities):
    register(entry, async_add_entities, {"thermostat"}, BestinClimate)


class BestinClimate(BestinEntity, ClimateEntity):
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 5
    _attr_max_temp = 40
    _attr_hvac_modes: ClassVar = [HVACMode.OFF, HVACMode.HEAT]

    @property
    def target_temperature_step(self):
        return self.coordinator.temperature_step

    @property
    def supported_features(self):
        if not self.device.feature_id:
            return ClimateEntityFeature(0)
        return (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )

    @property
    def hvac_mode(self):
        return HVACMode.HEAT if self.device.state == "on" else HVACMode.OFF

    @property
    def hvac_action(self):
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self.device.active is None:
            return None
        return HVACAction.HEATING if self.device.active else HVACAction.IDLE

    @property
    def current_temperature(self):
        return self.device.current

    @property
    def target_temperature(self):
        return self.device.target

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode not in self.hvac_modes:
            raise HomeAssistantError("Unsupported HVAC mode")
        await self.coordinator.send(self.key, hvac_mode == HVACMode.HEAT)

    async def async_turn_on(self):
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self):
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs):
        mode = kwargs.get("hvac_mode")
        target = kwargs.get(ATTR_TEMPERATURE)
        if target is None or (mode is not None and mode not in self.hvac_modes):
            raise HomeAssistantError("Invalid heating request")
        await self.coordinator.send(
            self.key, None if mode is None else mode == HVACMode.HEAT, target
        )
