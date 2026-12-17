from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.bestin_cloud.cloud import LoginRequired
from custom_components.bestin_cloud.coordinator import BestinCoordinator


def build(config, responses):
    auth = SimpleNamespace(
        call=AsyncMock(side_effect=responses), site="test", identifier="sample"
    )
    entry = Mock(data=config)
    return BestinCoordinator(Mock(), entry, auth)


CAT = {"features": [{"name": "light"}]}
SNAP = {
    "features": [{"name": "light", "map": [{"units": [{"unit": "a", "state": "off"}]}]}]
}
DETAIL = {
    "isSuccess": True,
    "roomList": [{"unitList": [{"unitName": "a", "unitState": "off"}]}],
}


@pytest.mark.asyncio
async def test_write_and_read():
    co = build(
        {"light_id": "3"}, [CAT, SNAP, DETAIL, {"isSuccess": True}, SNAP, DETAIL]
    )
    co.data = await co._async_update_data()
    co.async_refresh = AsyncMock(side_effect=co._async_update_data)
    key = next(iter(co.data))
    await co.send(key, True)
    calls = co.auth.call.await_args_list
    assert [c.args[0] for c in calls] == [
        "UNI2002",
        "UNI2007",
        "UNI2003",
        "UNI2004",
        "UNI2007",
        "UNI2003",
    ]
    assert calls[3].args[1]["unitState"] == "on"
    assert co.data[key].state == "off"


@pytest.mark.asyncio
async def test_readonly():
    co = build({}, [CAT, SNAP])
    co.data = await co._async_update_data()
    with pytest.raises(HomeAssistantError):
        await co.send(next(iter(co.data)), True)
    assert co.auth.call.await_count == 2


@pytest.mark.asyncio
async def test_failed():
    co = build(
        {"light_id": "3"},
        [LoginRequired(), CAT, SNAP, {"featureName": "outlet"}, SNAP, DETAIL, {}],
    )
    with pytest.raises(ConfigEntryAuthFailed):
        await co._async_update_data()
    with pytest.raises(UpdateFailed):
        await co._async_update_data()
    co.data = await co._async_update_data()
    with pytest.raises(HomeAssistantError):
        await co.send(next(iter(co.data)), True)


@pytest.mark.asyncio
async def test_no_detail_confirmation():
    co = build({"light_id": "3"}, [CAT, SNAP, {"roomList": DETAIL["roomList"]}])
    with pytest.raises(UpdateFailed):
        await co._async_update_data()


@pytest.mark.asyncio
async def test_before_first_refresh():
    co = build({}, [])
    co.data = None
    with pytest.raises(HomeAssistantError):
        await co.send("missing", True)
    co.auth.call.assert_not_awaited()


AUTO = {
    "features": [
        {"name": "light", "quantity": "2"},
        {"name": "thermostat", "quantity": "3"},
    ]
}
HEAT = {
    "isSuccess": True,
    "roomList": [{"unitList": [{"unitName": "a", "unitState": "off/21/19/off/off"}]}],
}


@pytest.mark.asyncio
async def test_discovery_scopes_identical_names_and_numbers():
    co = build({}, [AUTO, SNAP, DETAIL, DETAIL, HEAT, {"isSuccess": True}])
    co.data = await co._async_update_data()
    calls = co.auth.call.await_args_list
    assert [c.args[0] for c in calls] == [
        "UNI2002",
        "UNI2007",
        "UNI2003",
        "UNI2003",
        "UNI2003",
    ]
    expected = [("light", "1"), ("light", "2"), ("thermostat", "1")]
    assert [
        (c.args[1]["featureName"], c.args[1]["featureId"]) for c in calls[2:]
    ] == expected
    assert [(d.kind, d.feature_id) for d in co.data.values()] == expected
    first, second, heater = co.data.values()
    assert len({first.key, second.key, heater.key}) == 3
    co.async_refresh = AsyncMock()
    await co.send(second.key, True)
    request = co.auth.call.await_args.args
    assert request[0] == "UNI2004"
    assert request[1]["featureId"] == "2" and request[1]["featureName"] == "light"


@pytest.mark.asyncio
async def test_explicit_light_pin_selects_one_group():
    co = build({"light_id": "2", "heat_id": "1"}, [AUTO, SNAP, DETAIL, HEAT])
    co.data = await co._async_update_data()
    assert [(d.kind, d.feature_id) for d in co.data.values()] == [
        ("light", "2"),
        ("thermostat", "1"),
    ]
    assert co.auth.call.await_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {"isSuccess": False},
        {**DETAIL, "featureId": "1"},
        {**DETAIL, "featureName": "other"},
        {"isSuccess": True, "roomList": []},
    ],
)
async def test_partial_auto_failure_falls_back_to_read_only(bad):
    co = build({}, [AUTO, SNAP, DETAIL, bad, HEAT])
    co.data = await co._async_update_data()
    lamp, heat = co.data.values()
    assert lamp.kind == "light" and not lamp.feature_id
    assert heat.feature_id == "1"
    with pytest.raises(HomeAssistantError):
        await co.send(lamp.key, True)
    assert co.auth.call.await_count == 5


@pytest.mark.asyncio
async def test_auto_never_swallows_auth_rejection():
    co = build({}, [AUTO, SNAP, LoginRequired()])
    with pytest.raises(ConfigEntryAuthFailed):
        await co._async_update_data()


@pytest.mark.asyncio
async def test_invalid_quantity_never_fans_out():
    co = build({}, [{"features": [{"name": "light", "quantity": 999}]}, SNAP])
    co.data = await co._async_update_data()
    (lamp,) = co.data.values()
    assert not lamp.feature_id and co.auth.call.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("option,step", [("1", 1.0), ("0", 0.5)])
async def test_heating_step_and_target(option, step):
    from custom_components.bestin_cloud.climate import BestinClimate

    catalog = {"features": [{"name": "thermostat", "option": option, "quantity": 3}]}
    co = build({}, [catalog, SNAP, HEAT, {"isSuccess": True}])
    co.data = await co._async_update_data()
    heater = next(d for d in co.data.values() if d.kind == "thermostat")
    entity = BestinClimate(co, heater)
    assert entity.target_temperature_step == step
    if step == 1:
        with pytest.raises(HomeAssistantError):
            await entity.async_set_temperature(temperature=21.5)
        assert co.auth.call.await_count == 3
    co.async_refresh = AsyncMock()
    await entity.async_set_temperature(temperature=21 + step)
    assert co.auth.call.await_args.args[1]["unitState"] == f"off/{21 + step:g}"


@pytest.mark.asyncio
async def test_auto_entity_does_not_reuse_readonly_registry_id():
    from custom_components.bestin_cloud.codec import DeviceCodec

    (previous,) = DeviceCodec.decode(SNAP)
    co = build({}, [{"features": [{"name": "light", "quantity": 1}]}, SNAP, DETAIL])
    co.data = await co._async_update_data()
    assert previous not in co.data
    with pytest.raises(HomeAssistantError):
        await co.send(previous, True)
    assert co.auth.call.await_count == 3


VENT_CATALOG = {"features": [{"name": "ventil", "quantity": "1"}]}
VENT_ROW = {"unit": "v", "state": "high", "mode": "normal/auto", "unit_mode": "normal"}
VENT_SNAPSHOT = {"features": [{"name": "ventil", "map": [{"units": [VENT_ROW]}]}]}
VENT_UNIT = {"unitName": "v", "unitState": "low"}
VENT_DETAIL = {"isSuccess": True, "roomList": [{"unitList": [VENT_UNIT]}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["on", "off", "low", "mid", "high"])
async def test_ventilation_individual_write_and_refresh(state):
    from custom_components.bestin_cloud.codec import DeviceCodec

    co = build(
        {},
        [
            VENT_CATALOG,
            VENT_SNAPSHOT,
            VENT_DETAIL,
            {"isSuccess": True},
            VENT_SNAPSHOT,
            VENT_DETAIL,
        ],
    )
    co.data = await co._async_update_data()
    (fan,) = co.data.values()
    assert fan.key not in DeviceCodec.decode(VENT_SNAPSHOT)
    assert fan.state == "low"
    assert fan.attributes == {"mode": "normal/auto", "unit_mode": "normal"}
    co.auth.call.assert_awaited_with(
        "UNI2003",
        {
            "featureName": "ventil",
            "featureId": "1",
            "reserveAll": "",
            "identifier": "sample",
            "site": "test",
        },
    )
    co.async_refresh = AsyncMock(side_effect=co._async_update_data)
    speed = None if state in ("on", "off") else state
    await co.send(fan.key, state != "off", speed=speed)
    calls = co.auth.call.await_args_list
    assert [call.args[0] for call in calls] == [
        "UNI2002",
        "UNI2007",
        "UNI2003",
        "UNI2004",
        "UNI2007",
        "UNI2003",
    ]
    assert calls[3].args == (
        "UNI2004",
        {
            "featureName": "ventil",
            "featureId": "1",
            "unitName": "v",
            "unitState": state,
            "mode": "",
            "isAll": "N",
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "detail",
    [
        {"isSuccess": False},
        {**VENT_DETAIL, "featureId": "2"},
        {**VENT_DETAIL, "featureName": "multivent"},
        {"isSuccess": True, "roomList": "bad"},
        {"isSuccess": True, "roomList": VENT_DETAIL["roomList"] * 2},
        *[
            {"isSuccess": True, "roomList": [{"unitList": units}]}
            for units in (
                None,
                [],
                [VENT_UNIT, VENT_UNIT],
                [VENT_UNIT, {}],
                [{"unitState": "low"}],
                [{**VENT_UNIT, "unitName": " v"}],
                [{**VENT_UNIT, "unitState": "unknown"}],
            )
        ],
    ],
)
async def test_ventilation_detail_lost_disables_writes(detail):
    co = build({}, [VENT_CATALOG, VENT_SNAPSHOT, VENT_DETAIL, VENT_SNAPSHOT, detail])
    co.data = await co._async_update_data()
    (old,) = co.data
    co.data = await co._async_update_data()
    (fan,) = co.data.values()
    assert fan.key != old and not fan.feature_id and fan.state == "high"
    for key in (old, fan.key):
        with pytest.raises(HomeAssistantError):
            await co.send(key, True, speed="mid")
    assert co.auth.call.await_count == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "feature",
    [
        {},
        {"quantity": 2},
        {"quantity": True},
        {"quantity": 1, "featureId": "2"},
    ],
)
async def test_ventilation_uncertain_catalog_no_detail(feature):
    co = build({}, [{"features": [{"name": "ventil", **feature}]}, VENT_SNAPSHOT])
    (fan,) = (await co._async_update_data()).values()
    assert not fan.feature_id and co.auth.call.await_count == 2


@pytest.mark.asyncio
async def test_ventilation_write_rejected_once():
    co = build({}, [VENT_CATALOG, VENT_SNAPSHOT, VENT_DETAIL, {"isSuccess": False}])
    co.data = await co._async_update_data()
    (key,) = co.data
    with pytest.raises(HomeAssistantError):
        await co.send(key, True, speed="low")
    assert co.auth.call.await_count == 4
