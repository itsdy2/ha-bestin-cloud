from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from custom_components.bestin_cloud.cloud import CloudError, LoginRequired
from custom_components.bestin_cloud.mqtt import (
    broker_url,
    field,
    packet,
    run_push,
    subscribe,
)


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "test.hdc-smart.com.invalid",
        "host/path",
        "user@sub.hdc-smart.com",
        "",
    ],
)
def test_host(host):
    with pytest.raises(CloudError):
        broker_url({"ip": host, "webport": "443"})


def frame(data):
    return SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data)


@pytest.mark.asyncio
async def test_subscriber():
    auth = {"userName": "sample", "password": "dummy"}
    ack = packet(0x20, b"\0\0") + packet(0x90, b"\0\x01\0")
    event = packet(0x30, field("own") + b"x" * 200)
    other = packet(0x30, field("other") + b"x")
    ws = AsyncMock(protocol="mqtt")
    dup = packet(0x39, field("own") + b"new")
    ws.receive.side_effect = [
        frame(ack + event[:2]),
        frame(event[2:] + other + dup + event),
        frame(b""),
    ]
    refresh = AsyncMock()
    with pytest.raises(CloudError):
        await subscribe(ws, auth, "own", refresh)
    assert refresh.await_count == 2
    assert ws.receive.await_count == 3
    assert [call.args[0][0] for call in ws.send_bytes.await_args_list] == [0x10, 0x82]


@pytest.mark.asyncio
async def test_no_wildcard_or_bad_ack():
    ws = AsyncMock(protocol="mqtt")
    auth = {"userName": "sample", "password": "dummy"}
    with pytest.raises(CloudError):
        await subscribe(ws, auth, "#", AsyncMock())
    ws.send_bytes.assert_not_awaited()
    ws.receive.return_value = frame(b"\x20\x02\x00\x05")
    with pytest.raises(CloudError):
        await subscribe(ws, auth, "own", AsyncMock())
    ws.send_bytes.assert_awaited_once()


@pytest.mark.asyncio
async def test_reauth_stops_push():
    http = AsyncMock()
    coordinator = AsyncMock()
    coordinator.auth.call.side_effect = LoginRequired
    await run_push(http, coordinator, "sample")
    coordinator.auth.call.assert_awaited_once_with("UNI1208")
    http.ws_connect.assert_not_awaited()
