"""Bestin Smart Home 3.0 cloud integration."""

from hashlib import sha256

import aiohttp
from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .cloud import AuthProvider, CloudError, CloudTransport
from .coordinator import BestinCoordinator
from .mqtt import run_push

PLATFORMS = (
    Platform.LIGHT,
    Platform.CLIMATE,
    Platform.FAN,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
)


async def _deny_redirect(session, context, params):
    raise CloudError


async def async_setup_entry(hass, entry):
    def save(session, refresh):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "session": session, "refresh": refresh}
        )

    http = async_get_clientsession(hass)
    auth = AuthProvider(CloudTransport(http), entry.data, save)
    coordinator = BestinCoordinator(hass, entry, auth)
    await coordinator.async_config_entry_first_refresh()
    # Existing automations must not silently follow a changed household.
    binding = sha256(
        f"{entry.entry_id}\0{auth.site}\0{auth.identifier}".encode()
    ).hexdigest()
    if "household" not in entry.data:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "household": binding}
        )
    elif entry.data["household"] != binding:
        raise ConfigEntryError("Household changed. Create a new Bestin Cloud entry.")
    await coordinator.energy.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if topic := entry.data.get("mqtt_topic"):
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_deny_redirect)
        ws_http = async_create_clientsession(
            hass, trace_configs=[trace], cookie_jar=aiohttp.DummyCookieJar()
        )
        entry.async_create_background_task(
            hass, run_push(ws_http, coordinator, topic), "bestin push"
        )
    return True


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
