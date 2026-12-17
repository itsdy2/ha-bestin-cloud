from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bestin_cloud import binary_sensor, climate, fan, light, switch
from custom_components.bestin_cloud.codec import Device


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "platform,device",
    [
        (light, Device("light", "z", "a", "on")),
        (climate, Device("thermostat", "z", "b", "on", 21, 20, True, feature_id="5")),
        (switch, Device("outlet", "z", "c", "on")),
        (fan, Device("ventil", "z", "d", "low")),
        (binary_sensor, Device("doorlock", "z", "e", "unlocked")),
    ],
)
async def test_platform(platform, device):
    entry = Mock()
    co = entry.runtime_data
    co.last_update_success = True
    co.send = AsyncMock()
    co.data = {}
    found = []
    await platform.async_setup_entry(None, entry, found.extend)
    discover = co.async_add_listener.call_args.args[0]
    co.data[device.key] = device
    discover()
    discover()
    (entity,) = found
    assert entity.available
    if platform is climate:
        assert entity.hvac_mode == "heat" and entity.hvac_action == "heating"
        assert (entity.target_temperature, entity.current_temperature) == (21, 20)
        await entity.async_set_temperature(temperature=22)
        co.send.assert_awaited_once_with(device.key, None, 22)
    else:
        assert entity.is_on
        if platform is switch:
            with pytest.raises(HomeAssistantError):
                await entity.async_turn_off()
            co.send.assert_not_called()
        if platform is fan:
            assert not entity.supported_features
    co.data.clear()
    assert not entity.available
