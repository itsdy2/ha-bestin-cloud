"""Single source of state for polling, push invalidation and confirmed writes."""

import asyncio
import logging
import time
from datetime import datetime, timedelta

from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .cloud import CloudError, LoginRequired
from .codec import Device, DeviceCodec, InvalidData, feature_ids
from .energy import KST, Reading, decode_month, month_start, monthly_request

DOMAIN = "bestin_cloud"
ENERGY_INTERVAL = timedelta(minutes=30)


class EnergyCoordinator(DataUpdateCoordinator[dict[str, Reading]]):
    """Keep monthly reads independent of device polls, writes and push events."""

    def __init__(self, hass, entry, auth):
        super().__init__(
            hass,
            logging.getLogger(__name__),
            name=f"{DOMAIN}_energy",
            config_entry=entry,
            update_interval=ENERGY_INTERVAL,
        )
        self.auth = auth

    async def _async_update_data(self):
        now = datetime.now(KST)
        month = month_start(now)
        next_month = month_start(month + timedelta(days=32))
        self.update_interval = min(
            ENERGY_INTERVAL, next_month - now + timedelta(seconds=2)
        )
        if not self.auth.energy_count:
            return {}
        try:
            reply = await self.auth.call("UNI3301", monthly_request(month))
        except LoginRequired:
            raise ConfigEntryAuthFailed("Session expired") from None
        except CloudError:
            return {}
        if month_start(datetime.now(KST)) != month:
            return {}
        return decode_month(reply, month, self.auth.energy_count)


class BestinCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    def __init__(self, hass, entry, auth):
        super().__init__(
            hass,
            logging.getLogger(__name__),
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=60),
            # Permissions can change at renewal even when device states match.
            always_update=True,
        )
        self.auth = auth
        self.energy = EnergyCoordinator(hass, entry, auth)
        self._io = asyncio.Lock()
        self._catalog = None
        self._next_elevator_call = 0.0

    @property
    def temperature_step(self):
        feature = (self._catalog or {}).get("thermostat", {})
        return 1.0 if str(feature.get("option")) == "1" else 0.5

    async def _read_groups(self, kind, ids):
        groups = {}
        for fid in ids:
            detail = await self.auth.call(
                "UNI2003",
                {
                    "featureId": fid,
                    "featureName": kind,
                    "identifier": self.auth.identifier,
                    "reserveAll": "",
                    "site": self.auth.site,
                },
            )
            if (
                detail.get("isSuccess") is not True
                or str(detail.get("featureId", fid)) != fid
                or detail.get("featureName", kind) != kind
                or not detail.get("roomList")
            ):
                raise InvalidData
            groups[kind, fid] = detail
        return groups

    async def _async_update_data(self):
        async with self._io:
            try:
                if self._catalog is None:
                    self._catalog = DeviceCodec.catalog(await self.auth.call("UNI2002"))
                snapshot = await self.auth.call("UNI2007")
                details = {}
                automatic = set()
                for kind, option in (
                    ("light", "light_id"),
                    ("thermostat", "heat_id"),
                    ("ventil", None),
                ):
                    if kind not in self._catalog:
                        continue
                    pin = (
                        (self.config_entry.data.get(option) or None) if option else None
                    )
                    ids = feature_ids(kind, self._catalog[kind], pin)
                    if not ids:
                        continue
                    if pin is None:
                        automatic.add(kind)
                    try:
                        groups = await self._read_groups(kind, ids)
                    except LoginRequired:
                        raise
                    except (InvalidData, CloudError):
                        if pin is not None:
                            raise
                        # Never expose a partially confirmed set of automatic groups.
                        # The ordinary snapshot is read-only for this kind.
                        continue
                    details.update(groups)
                return DeviceCodec.decode(snapshot, details, automatic=automatic)
            except LoginRequired:
                raise ConfigEntryAuthFailed("Session expired") from None
            except (CloudError, InvalidData):
                raise UpdateFailed("Cannot read Bestin state") from None

    async def send(self, key, enabled=None, temperature=None, *, speed=None):
        async with self._io:
            device = (self.data or {}).get(key)
            if not self.last_update_success or not device:
                raise HomeAssistantError("Device unavailable")
            if enabled is None and device.kind == "thermostat":
                enabled = device.state == "on"
            try:
                body = DeviceCodec.command(
                    device,
                    enabled,
                    temperature,
                    step=self.temperature_step,
                    speed=speed,
                )
                reply = await self.auth.call("UNI2004", body)
                if reply.get("isSuccess") is not True:
                    raise CloudError
            except InvalidData:
                raise HomeAssistantError("Read-only device or invalid target") from None
            except CloudError:
                raise HomeAssistantError("Command not confirmed") from None
        # Verification is a read. Never retry or assume the requested state.
        await self.async_refresh()

    async def call_elevator(self, direction):
        """Never queue a physical call behind other work or replay an uncertain result."""
        if (
            direction not in ("up", "down")
            or self._io.locked()
            or not self.last_update_success
            or self.data is None
            or not self.auth.elevator_enabled
            or time.monotonic() < self._next_elevator_call
        ):
            raise HomeAssistantError("Elevator call unavailable")
        async with self._io:
            try:
                result = await self.auth.call("UNI2201", {"dirType": direction})
                if result.get("isSuccess") is not True:
                    raise CloudError
            except CloudError:
                raise HomeAssistantError("Elevator call not confirmed") from None
            finally:
                self._next_elevator_call = time.monotonic() + 10
