"""Optional local HA MQTT invalidation. Messages can only schedule a read."""
import asyncio
from time import monotonic

from homeassistant.core import callback
from .const import LOGGER


def valid_topic(topic):
    return (isinstance(topic, str) and bool(topic.strip())
            and not any(c in topic for c in ("+", "#", "\0"))
            and len(topic.encode("utf8")) <= 1024)


async def subscribe(hass, entry, gateway, topic):
    if not valid_topic(topic):
        raise ValueError("Expected one exact MQTT topic")
    from homeassistant.components import mqtt

    next_read = 0.0
    queued = None

    async def drain():
        nonlocal next_read, queued
        try:
            await asyncio.sleep(max(1.0, next_read - monotonic()))
            while gateway._status_lock.locked() and not gateway._stopping:
                await asyncio.sleep(1)
            if not gateway._stopping:
                next_read = monotonic() + 30
                await gateway._refresh_v2_status(push=True)
        finally:
            queued = None

    @callback
    def receive(message):
        nonlocal queued
        if message.retain or gateway._stopping or queued is not None:
            return
        queued = hass.async_create_task(drain())

    unsubscribe = await mqtt.async_subscribe(hass, topic, receive, encoding=None)

    @callback
    def stop():
        unsubscribe()
        if queued is not None:
            queued.cancel()

    entry.async_on_unload(stop)
    gateway.health.mqtt = "subscribed"


async def setup_push(hass, entry, gateway):
    topic = entry.options.get("status_mqtt_topic")
    if not topic:
        return
    try:
        await subscribe(hass, entry, gateway, topic)
    except Exception as exc:
        gateway.health.mqtt = "unavailable"
        LOGGER.warning("BESTIN MQTT unavailable (%s), polling continues", type(exc).__name__)
