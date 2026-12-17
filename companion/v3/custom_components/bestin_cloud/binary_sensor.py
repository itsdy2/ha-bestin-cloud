"""Contacts, motion and door status, with no lock services."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)

from .codec import CONTACTS
from .entity import BestinEntity, register


async def async_setup_entry(hass, entry, async_add_entities):
    register(entry, async_add_entities, {"doorlock", *CONTACTS}, BestinContact)


class BestinContact(BestinEntity, BinarySensorEntity):
    @property
    def device_class(self):
        if self.device.kind.startswith("motion_"):
            return BinarySensorDeviceClass.MOTION
        if self.device.state in {"locked", "unlocked"}:
            return BinarySensorDeviceClass.LOCK
        return BinarySensorDeviceClass.OPENING

    @property
    def is_on(self):
        if self.device.state == "normal":
            return None
        return self.device.state in {"on", "open", "unlocked"}
