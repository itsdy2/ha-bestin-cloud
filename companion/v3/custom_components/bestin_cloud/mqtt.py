"""Bounded MQTT 3.1.1 subscriber. A notification triggers a separate state read."""

import asyncio
import re
import secrets

import aiohttp

from .cloud import CloudError, LoginRequired
from .codec import text

LIMIT = 65536
HOST = re.compile(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+hdc-smart\.com")


def broker_url(data):
    host = text(data.get("ip")).lower()
    port = str(data.get("webport", ""))
    if (
        not HOST.fullmatch(host)
        or not re.fullmatch("[0-9]{1,5}", port)
        or not 1 <= int(port) <= 65535
    ):
        raise CloudError
    return f"wss://{host}:{port}/mqtt"


def field(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CloudError
    raw = value.encode()
    if len(raw) > 65535:
        raise CloudError
    return len(raw).to_bytes(2) + raw


def packet(tag, payload):
    length = len(payload)
    if length > LIMIT:
        raise CloudError
    prefix = bytearray([tag])
    while length >= 128:
        prefix.append(128 | (length % 128))
        length //= 128
    prefix.append(length)
    return bytes(prefix) + payload


async def packets(socket):
    """WebSocket frames need not match MQTT packet boundaries."""
    buf = bytearray()
    while True:
        msg = await socket.receive()
        if msg.type != aiohttp.WSMsgType.BINARY or not msg.data:
            raise CloudError
        buf.extend(msg.data)
        while len(buf) >= 2:
            size = 0
            for i, byte in enumerate(buf[1:5]):
                size |= (byte & 127) << (7 * i)
                if not byte & 128:
                    break
            else:
                if len(buf) >= 5:
                    raise CloudError
                break
            if size > LIMIT:
                raise CloudError
            end = i + 2 + size
            if len(buf) < end:
                break
            tag, body = buf[0], bytes(buf[i + 2 : end])
            del buf[:end]
            yield tag, body


async def subscribe(socket, data, topic, refresh):
    if socket.protocol != "mqtt" or not topic or any(c in topic for c in "+#"):
        raise CloudError
    channel = field(topic)
    # Clean session, user/password, 60 s keepalive. Never publish.
    payload = (
        field("MQTT")
        + b"\x04\xc2\x00\x3c"
        + field("ha" + secrets.token_hex(10))
        + field(data.get("userName"))
        + field(data.get("password"))
    )
    stream = packets(socket)
    async with asyncio.timeout(15):
        await socket.send_bytes(packet(0x10, payload))
        if await anext(stream) != (0x20, b"\x00\x00"):
            raise CloudError
        await socket.send_bytes(packet(0x82, b"\x00\x01" + channel + b"\x00"))
        if await anext(stream) != (0x90, b"\x00\x01\x00"):
            raise CloudError
    pong = asyncio.Event()

    async def keepalive():
        while True:
            await asyncio.sleep(30)
            pong.clear()
            async with asyncio.timeout(15):
                await socket.send_bytes(b"\xc0\x00")
                await pong.wait()

    async def listen():
        async for tag, body in stream:
            if tag == 0xD0 and not body:
                pong.set()
            elif tag in (0x38, 0x39):
                # Ignore unexpected QoS 0 duplicates without reconnecting.
                continue
            elif tag in (0x30, 0x31):
                if body.startswith(channel):
                    await refresh()
            else:
                raise CloudError

    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(keepalive())
            tasks.create_task(listen())
    except* (CloudError, TimeoutError, aiohttp.ClientError, OSError):
        raise CloudError from None


async def run_push(http, coordinator, topic):
    delay = 15
    while True:
        start = asyncio.get_running_loop().time()
        try:
            data = await coordinator.auth.call("UNI1208")
            async with asyncio.timeout(15):
                socket = await http.ws_connect(
                    broker_url(data), protocols=("mqtt",), max_msg_size=LIMIT
                )
            async with socket:
                await subscribe(socket, data, topic, coordinator.async_request_refresh)
        except LoginRequired:
            # The coordinator handles reauthentication. Reload restarts push.
            return
        except (CloudError, TimeoutError, aiohttp.ClientError, OSError, UnicodeError):
            # Polling is independent. Never log socket exceptions or broker credentials.
            pass
        if asyncio.get_running_loop().time() - start > 120:
            delay = 15
        await asyncio.sleep(delay)
        delay = min(delay * 2, 600)
