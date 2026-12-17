"""Local push-only communication diagnostics for the cloud gateway."""
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback

from .const import DOMAIN


class HealthSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub, key):
        self.health = hub.api.health
        self._attr_translation_key = key
        self._attr_unique_id = f"{hub.hub_id}_cloud_{key}"
        self._attr_device_info = {"identifiers": {(DOMAIN, str(hub.hub_id))}}
        if key == "last_success":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        else:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = ["pending", "ok", "failed"]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.health.listeners.add(self._update)
        self.async_on_remove(lambda: self.health.listeners.discard(self._update))

    @callback
    def _update(self):
        self.async_schedule_update_ha_state()

    @property
    def native_value(self):
        if self.translation_key == "last_success":
            return self.health.last_success
        if self.health.last_poll_ok is None:
            return "pending"
        return "ok" if self.health.last_poll_ok else "failed"

    @property
    def extra_state_attributes(self):
        return self.health.snapshot() if self.translation_key == "cloud_status" else None
