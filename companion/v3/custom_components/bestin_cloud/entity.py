"""Add new channels as they appear, and keep missing channels unavailable."""

from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import BestinCoordinator


def register(entry, add, kinds, factory):
    coordinator = entry.runtime_data
    known = set()

    @callback
    def discover():
        new = []
        for key, device in coordinator.data.items():
            if key not in known and device.kind in kinds:
                known.add(key)
                new.append(factory(coordinator, device))
        if new:
            add(new)

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


class BestinEntity(CoordinatorEntity[BestinCoordinator]):
    def __init__(self, coordinator, device):
        super().__init__(coordinator, device.key)
        self.key = device.key
        self._initial = device
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{self.key}"
        self._attr_name = " ".join(
            filter(None, ("Bestin", device.room, device.kind, device.unit))
        )

    @property
    def available(self):
        return super().available and self.key in self.coordinator.data

    @property
    def device(self):
        return self.coordinator.data.get(self.key, self._initial)

    @property
    def extra_state_attributes(self):
        return self.device.attributes
