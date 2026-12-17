import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from custom_components import bestin_cloud as integration
from custom_components.bestin_cloud.cloud import CloudError, CloudTransport


@pytest.mark.asyncio
@pytest.mark.parametrize("push", [True, False])
async def test_entry(tmp_path, push):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = Mock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    entry = Mock(
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        data={"member": "sample", "refresh": "synthetic"},
    )

    def update(entry, data):
        entry.data = data

    hass.config_entries.async_update_entry.side_effect = update
    if push:
        entry.data["mqtt_topic"] = "sample"
    entry.async_create_background_task.side_effect = lambda hass, coro, name: (
        coro.close()
    )
    responses = [
        {"tknVal": "synthetic", "refreshTknVal": "rotated"},
        {"siteCode": "site", "identifier": "room", "accessToken": "fake"},
        {"features": [{"name": "light"}]},
        {
            "features": [
                {"name": "light", "map": [{"units": [{"unit": "unit", "state": "on"}]}]}
            ]
        },
    ]
    with (
        patch.object(integration, "async_get_clientsession"),
        patch.object(integration, "async_create_clientsession") as ws,
        patch.object(CloudTransport, "post", side_effect=responses) as post,
    ):
        assert await integration.async_setup_entry(hass, entry)
        assert [c.args[0] for c in post.await_args_list] == [
            "UNI0019",
            "UNI1004",
            "UNI2002",
            "UNI2007",
        ]
        assert len(entry.runtime_data.data) == 1
        assert entry.data["refresh"] == "rotated" and len(entry.data["household"]) == 64
        assert entry.async_create_background_task.called == push
        if push:
            (trace,) = ws.call_args.kwargs["trace_configs"]
            with pytest.raises(CloudError):
                await trace.on_request_redirect[0](None, None, None)
        assert await integration.async_unload_entry(hass, entry)
        responses[1]["identifier"] = "different"
        post.side_effect = responses
        with pytest.raises(ConfigEntryError, match="Household changed"):
            await integration.async_setup_entry(hass, entry)
        hass.config_entries.async_forward_entry_setups.assert_awaited_once()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_optional_energy_failure_leaves_devices_available(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = Mock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    entry = Mock(
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        data={"member": "sample", "refresh": "synthetic"},
    )
    session = {
        "siteCode": "sample",
        "identifier": "unit",
        "accessToken": "fake",
        "siteEnergyCnt": "3",
    }
    snapshot = {
        "features": [
            {"name": "light", "map": [{"units": [{"unit": "test", "state": "on"}]}]}
        ]
    }
    responses = [
        {"tknVal": "fake"},
        session,
        {"features": []},
        snapshot,
        CloudError(),
        snapshot,
    ]
    with (
        patch.object(integration, "async_get_clientsession"),
        patch.object(CloudTransport, "post", side_effect=responses) as post,
    ):
        assert await integration.async_setup_entry(hass, entry)
        devices = entry.runtime_data
        assert not devices.energy.data and len(devices.data) == 1
        await devices.async_refresh()
        assert devices.last_update_success
        assert [c.args[0] for c in post.await_args_list] == [
            "UNI0019",
            "UNI1004",
            "UNI2002",
            "UNI2007",
            "UNI3301",
            "UNI2007",
        ]
