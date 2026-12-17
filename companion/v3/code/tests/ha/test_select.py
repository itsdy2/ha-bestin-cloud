from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bestin_cloud.coordinator import BestinCoordinator
from custom_components.bestin_cloud.select import (
    IDLE,
    ElevatorSelect,
    async_setup_entry,
)


async def make(enabled=True):
    entry = Mock()
    auth = Mock(
        elevator_enabled=enabled, call=AsyncMock(return_value={"isSuccess": True})
    )
    coordinator = BestinCoordinator(Mock(), entry, auth)
    coordinator.data = {}
    entry.runtime_data = coordinator
    found = []
    await async_setup_entry(None, entry, found.extend)
    (select,) = found
    assert isinstance(select, ElevatorSelect)
    assert select.unique_id.endswith("_elevator")
    assert select.entity_registry_enabled_default is True
    assert select.options == [IDLE, "up", "down"]
    assert select.current_option == IDLE
    return select


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["up", "down"])
async def test_select_places_call_and_returns_idle(direction):
    select = await make()
    assert select.available
    select.async_write_ha_state = Mock()
    await select.async_select_option(direction)
    select.coordinator.auth.call.assert_awaited_once_with(
        "UNI2201", {"dirType": direction}
    )
    assert select.current_option == IDLE  # momentary: reverts


@pytest.mark.asyncio
async def test_idle_is_noop():
    select = await make()
    select.async_write_ha_state = Mock()
    await select.async_select_option(IDLE)
    select.coordinator.auth.call.assert_not_awaited()
    assert select.current_option == IDLE


@pytest.mark.asyncio
async def test_unavailable_when_disabled():
    select = await make(enabled=False)
    assert not select.available


@pytest.mark.asyncio
async def test_cooldown_blocks_and_resets(monkeypatch):
    from custom_components.bestin_cloud import coordinator

    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(coordinator, "time", clock)
    select = await make()
    select.async_write_ha_state = Mock()
    await select.async_select_option("up")
    assert select.coordinator.auth.call.await_count == 1
    clock.monotonic.return_value = 105  # within shared 10s cooldown
    with pytest.raises(HomeAssistantError):
        await select.async_select_option("down")
    assert select.coordinator.auth.call.await_count == 1
    assert select.current_option == IDLE  # still reset after failure
