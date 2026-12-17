from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.fan import FanEntityFeature
from homeassistant.exceptions import HomeAssistantError

from custom_components.bestin_cloud.codec import Device
from custom_components.bestin_cloud.fan import BestinFan


def make_fan(state):
    device = Device("ventil", "room", "v", state, feature_id="1")
    coordinator = Mock(data={device.key: device}, send=AsyncMock())
    return BestinFan(coordinator, device)


@pytest.mark.parametrize(
    "state, percentage",
    [("on", None), ("off", 0), ("low", 33), ("mid", 66), ("high", 100)],
)
def test_ventilation_state(state, percentage):
    fan = make_fan(state)
    assert fan.is_on == (state != "off")
    assert fan.percentage == percentage
    assert fan.speed_count == 3
    assert fan.extra_state_attributes == {"level": state}
    assert fan.supported_features == (
        FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.SET_SPEED
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "percentage, speed",
    [(1, "low"), (33, "low"), (34, "mid"), (66, "mid"), (67, "high"), (100, "high")],
)
async def test_ventilation_turn_on_at_speed(percentage, speed):
    fan = make_fan("off")
    await fan.async_turn_on(percentage)
    fan.coordinator.send.assert_awaited_once_with(fan.key, True, speed=speed)
    assert fan.percentage == 0


@pytest.mark.asyncio
async def test_ventilation_power_and_speed():
    fan = make_fan("high")
    send = fan.coordinator.send
    await fan.async_turn_on()
    send.assert_awaited_once_with(fan.key, True)
    await fan.async_set_percentage(50)
    send.assert_awaited_with(fan.key, True, speed="mid")
    await fan.async_set_percentage(0)
    send.assert_awaited_with(fan.key, False)
    await fan.async_turn_off()
    send.assert_awaited_with(fan.key, False)
    assert send.await_count == 4


@pytest.mark.asyncio
async def test_ventilation_no_unknown_modes_or_speeds():
    fan = make_fan("low")
    for bad in (False, True, -1, 101, 12.5, "10", None):
        with pytest.raises(HomeAssistantError):
            await fan.async_set_percentage(bad)
    with pytest.raises(HomeAssistantError):
        await fan.async_turn_on(preset_mode="auto")
    fan.coordinator.send.assert_not_awaited()
