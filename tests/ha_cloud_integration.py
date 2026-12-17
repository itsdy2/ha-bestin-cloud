"""Run with python -m pytest tests/ha_cloud_integration.py in the HA environment."""
import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from custom_components.bestin import cloud_push
from custom_components.bestin.center import BestinCenterAPI
from custom_components.bestin.cloud import CloudError
from custom_components.bestin.const import SMART_HOME_2
from custom_components.bestin.health_sensor import HealthSensor
from custom_components.bestin.light import BestinLight
from homeassistant.exceptions import HomeAssistantError


@pytest.fixture
async def home():
    calls = []
    failures = set()

    async def respond(request):
        feature = request.match_info["feature"]
        calls.append((request.method, feature, await request.json() if request.can_read_body else None))
        if feature in failures:
            raise web.HTTPServiceUnavailable()
        if request.method == "PUT":
            return web.json_response({"result": "ok"})
        if feature == "dimming_light":
            return web.json_response({"result":"ok","units":[
                {"unit":"switch12","state":"on","dimming":"5"}]})
        return web.json_response({"result":"ok","units":[{"unit":"switch1","state":"off"}]})

    app = web.Application()
    app.router.add_route("*", "/v2/api/features/{feature}/{room}/apply", respond)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    entry = Obj(options={},data={"session":{"url":url,"access-token":"test"}})
    api = BestinCenterAPI(Obj(), entry, {}, "hub", SMART_HOME_2, lambda *a:None)
    api.features_list = [{"name":"dimming_light","quantity":1},{"name":"light","quantity":1}]
    try:
        yield api, calls, failures
    finally:
        await api.stop()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_compat_and_protocol(home):
    api, calls, failures = home
    await api._refresh_v2_status(scheduled=True)
    hub = Obj(api=api, hub_id="hub", entity_groups={"light":set()}, name="Test",
              wp_version=SMART_HOME_2, sw_version="1.7.0", device_id="parent")
    assert api.health.last_poll_ok and api.health.requests == 2
    assert "access-token" not in str(api.health.snapshot())
    assert "127.0.0.1" not in str(api.health.snapshot())
    entity = BestinLight(api.devices["bestin_dimlight_1_12"], hub)
    assert entity.device_info.via_device_id == "parent"
    assert entity.brightness == 128
    await entity.async_turn_on(brightness=204)
    assert calls[2] == ("PUT","dimming_light",{"unit":"switch12","state":"on",
                                            "dimming":"8","mode":"","color":"null"})
    await api.turn_off_room_lights("light", 1)
    assert calls[-2] == ("PUT", "light", {"unit":"all","state":"off"})
    with pytest.raises(HomeAssistantError):
        await api.turn_off_room_lights("light", 2)
    assert len(calls) == 6
    failures.add("light")
    last = api.health.last_success
    await api._refresh_v2_status(scheduled=True)
    assert api.health.last_success == last
    assert HealthSensor(hub,"cloud_status").native_value == "failed"
    assert HealthSensor(hub,"last_success").native_value == last
    assert api.health.errors["HTTP 503"] == 1
    failures.clear()
    await api._refresh_v2_status(scheduled=True)
    assert api.health.last_poll_ok and api.health.last_success > last


@pytest.mark.asyncio
async def test_cooldowns(home):
    api, _, _ = home
    api.lobby_doors = [{"id":"one"},{"id":"two"}]
    with patch("custom_components.bestin.center.CloudAPI") as cls:
        cloud = cls.return_value
        cloud.call_elevator = AsyncMock()
        cloud.open_door = AsyncMock()
        with patch("custom_components.bestin.cloud_health.monotonic", return_value=20) as clock:
            await api.request_user_elevator("up")
            with pytest.raises(CloudError,match="duplicate_action"):
                await api.request_user_elevator("down")
            await api.request_open_door("one")
            with pytest.raises(CloudError,match="duplicate_action"):
                await api.request_open_door("one")
            await api.request_open_door("two")
            clock.return_value = 31
            await api.request_user_elevator("down")
            assert cloud.call_elevator.await_count == cloud.open_door.await_count == 2
            clock.return_value = 41
            with api.health.guard("elevator"):
                clock.return_value = 100
                with pytest.raises(CloudError,match="duplicate_action"):
                    await api.request_user_elevator("up")


@pytest.mark.asyncio
async def test_mqtt(home):
    api, calls, _ = home
    for topic in ("#", "a/+", "", "  "):
        assert not cloud_push.valid_topic(topic)
    entry = MagicMock()
    tasks = []
    def spawn(coro):
        tasks.append(asyncio.create_task(coro))
        return tasks[-1]
    mqtt = Obj(async_subscribe=AsyncMock(return_value=MagicMock()))
    with patch("homeassistant.components.mqtt", mqtt, create=True):
        await cloud_push.subscribe(Obj(async_create_task=spawn), entry, api, "home/changed")
        receive = mqtt.async_subscribe.await_args.args[2]
        receive(Obj(retain=True))
        assert not tasks
        for _ in range(10):
            receive(Obj(retain=False))
        assert len(tasks) == 1
        await tasks[0]
        assert [call[0] for call in calls] == ["GET","GET"]
        entry.async_on_unload.call_args.args[0]()
        mqtt.async_subscribe.return_value.assert_called_once()
