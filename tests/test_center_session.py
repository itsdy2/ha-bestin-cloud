"""Offline tests for v1.4.19 wallpad server session cleanup.

The wallpad server API (center.py) opened an aiohttp session in its
constructor and never closed it, so every reload of the integration left one
open and HA logged "Unclosed client session". These tests check that:

  1. stop() closes the session, and a second stop() is harmless,
  2. a failed start closes the session before the API is dropped.

Loads the real center.py and hub.py with stubbed Home Assistant / aiohttp
packages, the same way test_outage_retry.py does.
"""

import asyncio
import importlib.util
import logging
import os
import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

REPO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "custom_components",
    "bestin",
)


class _Permissive:
    def __getattr__(self, name):
        return _Permissive()

    def __call__(self, *a, **kw):
        return _Permissive()

    def __hash__(self):
        return 0

    def __eq__(self, other):
        return isinstance(other, _Permissive)

    def __iter__(self):
        return iter(())


def _fake(name):
    mod = types.ModuleType(name)
    mod.__getattr__ = lambda attr: _Permissive()
    sys.modules[name] = mod
    return mod


for _name in (
    "aiohttp",
    "xmltodict",
    "serial_asyncio_fast",
    "homeassistant",
    "homeassistant.components",
    "homeassistant.components.climate",
    "homeassistant.components.climate.const",
    "homeassistant.components.light",
    "homeassistant.config_entries",
    "homeassistant.exceptions",
    "homeassistant.const",
    "homeassistant.core",
    "homeassistant.helpers",
    "homeassistant.helpers.event",
    "homeassistant.helpers.dispatcher",
):
    _fake(_name)

sessions = []


class _FakeSession:
    def __init__(self, *a, **kw):
        self.closed = False
        self.close_calls = 0
        sessions.append(self)

    async def close(self):
        self.close_calls += 1
        self.closed = True


sys.modules["aiohttp"].ClientSession = _FakeSession
for _exc in ("ConfigEntryAuthFailed", "ConfigEntryNotReady", "HomeAssistantError"):
    setattr(sys.modules["homeassistant.exceptions"], _exc, type(_exc, (Exception,), {}))
# @callback must stay identity, otherwise the decorated coroutines vanish.
sys.modules["homeassistant.core"].callback = lambda func: func

pkg = types.ModuleType("bst")
pkg.__path__ = [REPO]
sys.modules["bst"] = pkg
for _name in ("bst.const", "bst.controller", "bst.iparkapp", "bst.iparkapp_const", "bst.until"):
    _fake(_name)
sys.modules["bst.controller"].BestinController = type("BestinController", (), {})
sys.modules["bst.const"].LOGGER = logging.getLogger("test")


class BestinIparkAppError(Exception):
    pass


class IparkAppConnectionError(BestinIparkAppError):
    pass


errors_stub = types.ModuleType("bst.errors")
errors_stub.BestinIparkAppError = BestinIparkAppError
errors_stub.IparkAppConnectionError = IparkAppConnectionError
sys.modules["bst.errors"] = errors_stub


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, f"{REPO}/{filename}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


center = _load("bst.center", "center.py")
hub = _load("bst.hub", "hub.py")

failures = []


def check(name, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        failures.append(name)


class _Entry:
    data = {}
    options = {}


def make_api():
    return center.BestinCenterAPI(
        _Permissive(), _Entry(), {}, "hub", "Smart Home 2.0", lambda *a: None
    )


async def test_stop_closes_session():
    api = make_api()
    await api.stop()
    check("stop closes the session", api.session.closed, True)
    await api.stop()
    check("second stop does not close again", api.session.close_calls, 1)


async def test_failed_start_closes_session():
    sessions.clear()

    async def failing_start(self):
        raise OSError("wallpad server unreachable")

    center.BestinCenterAPI.start, real_start = failing_start, center.BestinCenterAPI.start
    try:
        owner = types.SimpleNamespace(
            hass=_Permissive(),
            entry=_Entry(),
            entity_groups={},
            hub_id="hub",
            cntr_version="Smart Home 2.0",
            async_add_device_callback=lambda *a: None,
            api=None,
        )
        owner._async_discard_api = types.MethodType(hub.BestinHub._async_discard_api, owner)
        raised = None
        try:
            await hub.BestinHub.async_initialize_center(owner)
        except RuntimeError as ex:
            raised = ex
    finally:
        center.BestinCenterAPI.start = real_start
    check("failed start still raises", raised is not None, True)
    check("failed start drops the API", owner.api, None)
    check("failed start closes the session", [s.closed for s in sessions], [True])


async def test_position_zero():
    """A device ID ending in _0 means position 0, not "use the room number"."""
    api = make_api()
    sent = []

    async def feature(device_type, room_id, unit_id, value):
        sent.append(unit_id)

    api.request_feature_command = feature
    await api.enqueue_command("bestin_light_3_0", True, state=True)
    await api.enqueue_command("bestin_light_3", True, state=True)
    await api.enqueue_command("bestin_light_3_2", True, state=True)
    check("position 0 stays 0, no position uses the room", sent, ["state0", "state3", "state2"])


async def test_light_command_confirmation():
    for accepted, requested, readings, expected_reads in (
        (True, "on", ["off", "on"], 2),
        (True, "off", ["off"], 1),
        (True, "on", ["off", "off", "off"], 2),
        (True, "on", [None], 1),
        (False, "on", [], 0),
    ):
        api = make_api()
        api.entry.data = {center.CONF_SESSION: {
            center.CONF_URL: "https://example.test", "access-token": "fake",
        }}

        def response(payload):
            context = MagicMock()
            context.__aenter__.return_value = types.SimpleNamespace(
                status=200, raise_for_status=lambda: None,
                json=AsyncMock(return_value=payload),
            )
            return context

        api.session.put = MagicMock(return_value=response({"result": "ok" if accepted else "error"}))
        api.session.get = MagicMock(side_effect=[
            response({"result": "ok", "units": [{"unit": "switch2", "state": state}]})
            if state is not None else OSError("offline")
            for state in readings
        ])
        api.set_device = MagicMock()
        with patch.object(center.asyncio, "sleep", new_callable=AsyncMock):
            try:
                await api.enqueue_command("bestin_livinglight_1_2", None, switch=requested)
            except center.HomeAssistantError:
                check("only rejected commands raise", accepted, False)
            else:
                check("accepted command returns normally", accepted, True)

        writes = [call.kwargs["json"] for call in api.session.put.call_args_list]
        check("light command sent once", writes, [{"unit": "switch2", "state": requested}])
        check("light status reads", api.session.get.call_count, expected_reads)
        check("reported light states", [call.args[-1] for call in api.set_device.call_args_list],
              [state == "on" for state in readings[:expected_reads] if state is not None])


async def test_grouped_light_status_reads():
    api = make_api()
    api.entry.data = {center.CONF_SESSION: {
        center.CONF_URL: "https://example.test", "access-token": "fake",
    }}
    response = MagicMock()
    response.__aenter__.return_value = types.SimpleNamespace(
        status=200, raise_for_status=lambda: None, json=AsyncMock(return_value={"result": "ok"}),
    )
    api.session.put = MagicMock(return_value=response)
    api.fetch_feature_status = AsyncMock(side_effect=[{"1": "off", "2": "on"}, {"1": "on", "2": "on"}])

    await asyncio.gather(
        api.enqueue_command("bestin_light_3_1", None, switch="on"),
        api.enqueue_command("bestin_light_3_2", None, switch="on"),
    )

    check("each light command sent once", api.session.put.call_count, 2)
    check("same room shares the initial read and retry", api.fetch_feature_status.await_args_list,
          [(('light', 3), {}), (('light', 3), {})])


async def test_light_command_during_final_status_read():
    api = make_api()
    final_read_started = asyncio.Event()
    finish_final_read = asyncio.Event()
    reads = []

    async def read(device_type, room_id):
        reads.append((device_type, room_id))
        if len(reads) == 1:
            return {"1": "off"}
        if len(reads) == 2:
            final_read_started.set()
            await finish_final_read.wait()
            return {"1": "on", "2": "off"}
        return {"1": "on", "2": "on"}

    api.fetch_feature_status = read
    first = asyncio.create_task(api._confirm_light_status("light", 3, "1", "on"))
    await asyncio.wait_for(final_read_started.wait(), timeout=5)
    second = asyncio.create_task(api._confirm_light_status("light", 3, "2", "on"))
    await asyncio.sleep(0)
    check("late command waits for the running read", reads, [("light", 3)] * 2)
    finish_final_read.set()
    await asyncio.gather(first, second)
    check("late command gets a fresh confirmation", reads, [("light", 3)] * 3)


async def test_session_recovery():
    class Unauthorized(Exception):
        status = 401

    async def scenario(failure=None, rejected_again=False):
        api = make_api()
        old, new = {"access-token": "old"}, {"access-token": "new"}
        api.entry.data = {center.CONF_SESSION: old}
        api.entry.async_start_reauth = MagicMock()
        started, release = asyncio.Event(), asyncio.Event()
        reads = []

        async def login():
            started.set()
            await release.wait()
            if failure:
                raise failure
            api.entry.data = {center.CONF_SESSION: new}

        async def read(feature, room, session):
            reads.append((room, session))
            if session is old or rejected_again:
                raise Unauthorized()
            return {"1": "on"}

        api._v2_refresh_session = AsyncMock(side_effect=login)
        api._read_feature_status = read
        with patch.object(center.aiohttp, "ClientResponseError", Unauthorized):
            first = asyncio.create_task(api.fetch_feature_status("light", 1))
            await asyncio.wait_for(started.wait(), timeout=3)
            second = asyncio.create_task(api.fetch_feature_status("light", 2))
            scheduled = asyncio.create_task(api._refresh_running_session())
            await asyncio.sleep(0)
            release.set()
            result = await asyncio.gather(first, second, scheduled)
            check("concurrent refresh runs one login", api._v2_refresh_session.await_count, 1)
            check("failed GETs retry at most once", len(reads), 2 if failure else 4)
            check("read recovery result", result[:2],
                  [None, None] if failure or rejected_again else [{"1": "on"}] * 2)
            if failure or rejected_again:
                await api.fetch_feature_status("light", 3)
                check("failed recovery suppresses more logins", api._v2_refresh_session.await_count, 1)
            else:
                await api.fetch_feature_status("light", 3)
                check("healthy GET needs no login", api._v2_refresh_session.await_count, 1)
            check("only invalid device authorization starts reauth",
                  api.entry.async_start_reauth.call_count,
                  int(isinstance(failure, center.ConfigEntryAuthFailed)))
        await api.stop()

    await scenario()
    await scenario(rejected_again=True)
    await scenario(center.ConfigEntryAuthFailed())
    await scenario(center.ConfigEntryNotReady())


async def test_cloud_v2_regressions():
    api = make_api()
    api.entry.data = {center.CONF_SESSION: {center.CONF_URL: "https://example.test", "access-token": "old"}}
    api.read_household_status = AsyncMock()
    api.features_list = [{"name": feature, "quantity": 1}
                         for feature in ("light", "gas", "elevator", "onepass", "lobby")]
    started, release = asyncio.Event(), asyncio.Event()
    async def read(name, room):
        if name == "light":
            started.set()
            await release.wait()
        return {"1": "on"}

    api.fetch_feature_status = AsyncMock(side_effect=read)
    dashboard = asyncio.create_task(api.refresh_dashboard_status())
    await asyncio.wait_for(started.wait(), 2)
    scheduled = asyncio.create_task(api._refresh_v2_status(scheduled=True))
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(dashboard, scheduled), 2)
    await api.refresh_dashboard_status()
    check("overlap reads each status once and skips call-only features",
          [c.args for c in api.fetch_feature_status.await_args_list], [("light", 1), ("gas", 1)])
    check("one regular household read", api.read_household_status.await_count, 1)

    api.fetch_feature_status = AsyncMock(return_value={"1": "on"})
    await api.process_features([{"name":"thermostat", "quantity":1, "division":3, "option":"0.5"}])
    check("division thermostat queries", [c.args for c in api.fetch_feature_status.await_args_list],
          [("thermostat", 1, f"room{n}") for n in range(1, 4)])

    def response(body):
        ctx = MagicMock()
        ctx.__aenter__.return_value = types.SimpleNamespace(
            status=200, raise_for_status=MagicMock(), json=AsyncMock(return_value=body))
        return ctx

    direct = make_api()
    direct.entry.data = api.entry.data
    direct._last_status_request = float("inf")
    direct.set_device = MagicMock()
    direct.session.get = MagicMock(return_value=response({"result": "ok", "units": [
        {"unit": "switch1", "state": "on"}, {"unit": "switch2", "state": "off"}]}))
    ids = ["bestin_livinglight_1_1", "bestin_livinglight_1_2", "bestin_light_1_1"]
    check("forced refresh bypasses recent dashboard poll", await direct.refresh_lights(ids), True)
    check("one cloud GET per lighting group", sorted(
        c.kwargs["url"].split("/features/")[1] for c in direct.session.get.call_args_list
    ), ["light/1/apply", "livinglight/1/apply"])
    direct.set_device.assert_any_call("livinglight", 1, "2", False)
    check("duplicate tap fails explicitly", await direct.refresh_lights(ids), False)
    check("duplicate tap adds no reads", direct.session.get.call_count, 2)
    direct._next_light_read = 0
    check("missing switch fails", await direct.refresh_lights(["bestin_light_1_3"]), False)
    direct.session.get.side_effect = TimeoutError()
    direct._next_light_read = 0
    check("cloud failure fails", await direct.refresh_lights(ids), False)
    direct.features_list = [{"name": "light", "quantity": 0}, {"name": "livinglight", "quantity": 1}]
    direct._missing_light_groups = MagicMock(return_value=True)
    direct.get_cloud_json = AsyncMock(return_value={"result": "ok", "features": [{"name": "light", "quantity": 2}]})
    direct.read_household_status = AsyncMock()
    direct.fetch_feature_status = AsyncMock(return_value={"1": "on"})
    await direct._refresh_v2_status(scheduled=True)
    check("recover missing lights and preserve healthy groups", [c.args for c in direct.fetch_feature_status.await_args_list],
          [("light", 1), ("light", 2), ("livinglight", 1)])
    del direct._missing_light_groups
    await direct._refresh_v2_status(scheduled=True)
    check("healthy list adds no discovery requests", direct.get_cloud_json.await_count, 1)
    await direct.stop()

    api.session.put = MagicMock(return_value=response({"result":"ok"}))
    api.ventil_units[1] = "ventil-A"
    await api.enqueue_command("bestin_ventil_1", None, set_percentage="high")
    check("ventilation unit and mode", api.session.put.call_args.kwargs["json"],
          {"unit":"ventil-A", "state":"high", "mode":""})
    await api.enqueue_command("bestin_thermostat_3", None, room="on/23.5/21")
    check("specific thermostat command", api.session.put.call_args.kwargs["json"],
          {"unit":"room3", "state":"on/23.5"})
    check("thermostat read after write", api.fetch_feature_status.await_args.args,
          ("thermostat", 1, "room3"))
    api.session.put.side_effect = TimeoutError()
    try:
        await api.enqueue_command("bestin_ventil_1", None, set_percentage="high")
    except center.HomeAssistantError:
        pass
    else:
        raise AssertionError("timeout not reported")
    check("writes are never replayed", api.session.put.call_count, 3)

    api.session.put.side_effect = None
    api.fetch_feature_status = AsyncMock(side_effect=[None, {"mode1":"normal"}, {"mode1":"unoccupied"}])
    try:
        await api.enqueue_command("bestin_mode_1", None, arm="away")
    except center.HomeAssistantError:
        pass
    else:
        raise AssertionError("unknown away state must prevent arming")
    check("no away command on stale state", api.session.put.call_count, 3)
    with patch.object(center.asyncio, "sleep", new_callable=AsyncMock):
        await api.enqueue_command("bestin_mode_1", None, arm="away")
    check("arm only from normal", api.session.put.call_args.kwargs["json"],
          {"unit":"mode1", "state":"unoccupied"})

    class Unauthorized(Exception):
        status = 401

    bad = response({})
    bad.__aenter__.return_value.raise_for_status.side_effect = Unauthorized()
    api.session.get = MagicMock(side_effect=[bad, response({"result":"ok","features":[]})])
    async def login():
        api.entry.data[center.CONF_SESSION] = {center.CONF_URL:"https://example.test", "access-token":"new"}
    api._v2_refresh_session = AsyncMock(side_effect=login)
    with patch.object(center.aiohttp, "ClientResponseError", Unauthorized):
        await api.fetch_feature_list()
    check("list retries once after 401", api.session.get.call_count, 2)
    check("list uses renewed token", api.session.get.call_args.kwargs["headers"]["access-token"], "new")
    api._session_recovery_failed = True
    await api._refresh_running_session()
    check("successful login clears failed recovery", api._session_recovery_failed, False)
    await api.stop()


async def main():
    await test_cloud_v2_regressions()
    await test_stop_closes_session()
    await test_failed_start_closes_session()
    await test_position_zero()
    await test_light_command_confirmation()
    await test_grouped_light_status_reads()
    await test_light_command_during_final_status_read()
    await test_session_recovery()


asyncio.run(main())
print("FAILURES:", failures or "none")
sys.exit(1 if failures else 0)
