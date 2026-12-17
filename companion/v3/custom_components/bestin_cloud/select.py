"""Single elevator-call control.

Replaces the two call buttons with one select: choosing a direction places the
call, then the option returns to idle (the call is momentary). Enabled in the
registry by default by owner decision; the service gate, concurrency refusal,
shared 10s cooldown and non-retry still apply.
"""

from typing import ClassVar

from homeassistant.components.select import SelectEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import BestinCoordinator

IDLE = "idle"
DIRECTIONS = ("up", "down")


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([ElevatorSelect(entry.runtime_data)])


class ElevatorSelect(CoordinatorEntity[BestinCoordinator], SelectEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "elevator"
    _attr_icon = "mdi:elevator"
    _attr_options: ClassVar = [IDLE, *DIRECTIONS]
    _attr_current_option = IDLE

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_elevator"

    @property
    def available(self):
        return super().available and self.coordinator.auth.elevator_enabled

    async def async_select_option(self, option):
        try:
            if option in DIRECTIONS:
                await self.coordinator.call_elevator(option)
        finally:
            # Momentary control: always fall back to idle, even on failure.
            self._attr_current_option = IDLE
            self.async_write_ha_state()
