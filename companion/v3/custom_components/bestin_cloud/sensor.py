"""Read-only current-month usage by utility."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfMass, UnitOfVolume
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import EnergyCoordinator
from .energy import KINDS

METRICS = {
    "electricity": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR),
    "water": (SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS),
    "gas": (SensorDeviceClass.GAS, UnitOfVolume.CUBIC_METERS),
    "hot_water": (SensorDeviceClass.WATER, UnitOfVolume.CUBIC_METERS),
    "heating": (None, None),
    "carbon": (None, UnitOfMass.KILOGRAMS),
}


async def async_setup_entry(hass, entry, async_add_entities):
    devices = entry.runtime_data
    energy = devices.energy
    known = set()
    count = energy.auth.energy_count

    @callback
    def discover():
        nonlocal count
        count = energy.auth.energy_count
        new = []
        for kind in KINDS[:count]:
            if kind not in known:
                new.append(MonthlyUsage(energy, kind))
                known.add(kind)
        if new:
            async_add_entities(new)

    @callback
    def check_count():
        if count != energy.auth.energy_count:
            energy.async_set_updated_data(
                {
                    key: value
                    for key, value in energy.data.items()
                    if key in KINDS[: energy.auth.energy_count]
                }
            )

    entry.async_on_unload(energy.async_add_listener(discover))
    entry.async_on_unload(devices.async_add_listener(check_count))
    discover()


class MonthlyUsage(CoordinatorEntity[EnergyCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, kind):
        super().__init__(coordinator, kind)
        self.kind = kind
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_monthly_{kind}"
        self._attr_translation_key = f"monthly_{kind}"
        self._attr_device_class, self._attr_native_unit_of_measurement = METRICS[kind]
        self._attr_state_class = (
            SensorStateClass.TOTAL if self._attr_device_class else None
        )

    @property
    def available(self):
        return super().available and self.kind in self.coordinator.data

    @property
    def native_value(self):
        reading = self.coordinator.data.get(self.kind)
        return reading.usage if reading else None

    @property
    def last_reset(self):
        reading = self.coordinator.data.get(self.kind)
        return reading.month if reading and self.state_class else None

    @property
    def extra_state_attributes(self):
        reading = self.coordinator.data.get(self.kind)
        if not reading:
            return {}
        return {"billing_month": reading.month.strftime("%Y-%m"), **reading.attributes}
