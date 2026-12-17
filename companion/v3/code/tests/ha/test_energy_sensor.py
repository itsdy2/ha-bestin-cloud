from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.exceptions import ConfigEntryAuthFailed

from custom_components.bestin_cloud import PLATFORMS, sensor
from custom_components.bestin_cloud.cloud import CloudError, LoginRequired
from custom_components.bestin_cloud.coordinator import BestinCoordinator
from custom_components.bestin_cloud.energy import KST, monthly_request

MONTH = datetime(2027, 1, 1, tzinfo=KST)
DATA = {
    "isSuccess": True,
    "energyList": [
        {
            "energyYear": "2027",
            "energyMonth": "1",
            **{f"energyUse0{i}": str(i) for i in range(1, 7)},
            "chargeUse": "Y",
            "charge01": "5",
            "pyeRankUse": "N",
            "pyeRank01": "1",
        }
    ],
}


def build(count=6):
    auth = SimpleNamespace(energy_count=count, call=AsyncMock(return_value=DATA))
    entry = Mock(entry_id="sample", data={}, pref_disable_polling=True)
    entry.runtime_data = BestinCoordinator(Mock(), entry, auth)
    return entry, entry.runtime_data.energy


@pytest.fixture
def clock():
    with patch("custom_components.bestin_cloud.coordinator.datetime") as clock:
        clock.now.return_value = MONTH
        yield clock


@pytest.mark.asyncio
async def test_sensor_metadata_and_availability(clock):
    entry, energy = build()
    energy.data = await energy._async_update_data()
    entities = []
    await sensor.async_setup_entry(None, entry, entities.extend)
    assert "sensor" in PLATFORMS
    assert len({e.unique_id for e in entities}) == 6
    assert [e.native_value for e in entities] == [1, 2, 3, 4, 5, 6]
    assert [e.native_unit_of_measurement for e in entities] == [
        "kWh",
        "m³",
        "m³",
        "m³",
        None,
        "kg",
    ]
    assert [e.device_class for e in entities] == [
        SensorDeviceClass.ENERGY,
        SensorDeviceClass.WATER,
        SensorDeviceClass.GAS,
        SensorDeviceClass.WATER,
        None,
        None,
    ]
    assert all(e.available for e in entities)
    for e in entities[:4]:
        assert e.state_class == SensorStateClass.TOTAL and e.last_reset == MONTH
    for e in entities[4:]:
        assert e.state_class is None and e.last_reset is None
    assert entities[0].extra_state_attributes == {
        "billing_month": "2027-01",
        "charge": 5,
    }
    energy.async_set_updated_data({})
    assert all(
        not e.available and e.native_value is None and not e.extra_state_attributes
        for e in entities
    )
    assert len(entities) == 6


@pytest.mark.asyncio
async def test_energy_is_independent_and_recovers(clock):
    entry, energy = build(3)
    devices = entry.runtime_data
    read = energy.auth.call
    read.side_effect = [
        CloudError(),
        {"features": []},
        {"features": []},
        {"features": []},
        DATA,
    ]
    assert await energy._async_update_data() == {}
    assert energy.update_interval == timedelta(minutes=30)
    for _ in range(2):
        assert await devices._async_update_data() == {}
        devices.async_update_listeners()
    assert list(await energy._async_update_data()) == ["electricity", "water", "gas"]
    assert [c.args[0] for c in read.await_args_list] == [
        "UNI3301",
        "UNI2002",
        "UNI2007",
        "UNI2007",
        "UNI3301",
    ]
    read.assert_awaited_with("UNI3301", monthly_request(MONTH))
    read.side_effect = LoginRequired()
    with pytest.raises(ConfigEntryAuthFailed):
        await energy._async_update_data()


@pytest.mark.asyncio
async def test_energy_rollover_discards_inflight_previous_month(clock):
    _, energy = build()
    before = MONTH - timedelta(seconds=3)
    clock.now.side_effect = [before, MONTH, MONTH, MONTH]
    energy.auth.call.return_value = {
        "isSuccess": True,
        "energyList": [{"energyYear": "2026", "energyMonth": 12, "energyUse01": 99}],
    }
    assert await energy._async_update_data() == {}
    assert energy.update_interval == timedelta(seconds=5)
    energy.auth.call.assert_awaited_once_with("UNI3301", monthly_request(before))
    energy.auth.call.return_value = DATA
    assert (await energy._async_update_data())["electricity"].usage == 1
    assert energy.update_interval == timedelta(minutes=30)


@pytest.mark.asyncio
async def test_renewed_count_limits_discovery_and_hides_removed_data(clock):
    entry, energy = build(0)
    energy.data = await energy._async_update_data()
    energy.auth.call.assert_not_awaited()
    entities = []
    await sensor.async_setup_entry(None, entry, entities.extend)
    assert not entities
    energy.auth.energy_count = 5
    entry.runtime_data.async_update_listeners()
    assert len(entities) == 5
    energy.async_set_updated_data(await energy._async_update_data())
    assert all(e.available for e in entities)
    energy.auth.energy_count = 3
    entry.runtime_data.async_update_listeners()
    assert [e.available for e in entities] == [True, True, True, False, False]
    energy.auth.energy_count = 6
    energy.async_set_updated_data(await energy._async_update_data())
    assert len(entities) == 6 and all(e.available for e in entities)
