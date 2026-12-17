import hashlib
import base64
import asyncio
import xmltodict
import xml.etree.ElementTree as ET
import aiohttp
import json
from collections import deque

from datetime import datetime, timedelta
from typing import Any, Callable

from homeassistant.components.climate.const import (
    SERVICE_SET_TEMPERATURE,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    ATTR_CURRENT_TEMPERATURE,
    HVACMode,
)
from homeassistant.components.light import ColorMode
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.const import (
    CONF_IP_ADDRESS,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_UUID,
    CONF_SCAN_INTERVAL,
    CONF_URL,
    ATTR_STATE,
    WIND_SPEED,
)

from .cloud import CloudAPI, CloudError, V2_USER_AGENT, elevator_support, onepass_support
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import (
    LOGGER,
    BRAND_PREFIX,
    SMART_HOME_1,
    CONF_SESSION,
    DEFAULT_SCAN_INTERVAL,
    SPEED_STR_LOW,
    SPEED_STR_MEDIUM,
    SPEED_STR_HIGH,
    MAIN_DEVICES,
    DEVICE_PLATFORM_MAP,
    PLATFORM_SIGNAL_MAP,
    DeviceProfile,
    DeviceInfo,
)


from .cloud_runtime import CloudRuntime
from .cloud_health import CloudHealth
from .household import HouseholdStatus
from .const import CONF_V2_ACCOUNT_ID, V2_ACCOUNT_REFRESH_MINUTES, ENERGY_FRIENDLY_LABELS
from homeassistant.exceptions import HomeAssistantError


class CenterAPIv2(CloudRuntime, HouseholdStatus):
    """Initialize CenterAPIv2 for Smart Home 2.0 API."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        """Initialize the CenterAPIv2."""
        self.user_elevator_supported: bool | None = None
        self.lobby_doors: list[dict] = []
        self.elevator_arrived = False
        self.register_elevator: str | None = entry.data.get(CONF_IP_ADDRESS)
        self.elevator_number: int = entry.data.get("elevator_number", 1)

        self.features_list: list[dict] = []
        # 엘리베이터 차량별 마지막 move_info (Serial 기준) 와 화면 번호.
        # v1.4.22 까지는 메시지마다 사전을 통째로 바꿔서 두 대가 있어도 항상
        # 1번에만 쓰였고, 2번 층수는 'Unknown' 으로 남았습니다 (이슈 #2).
        # Last move_info per car (by Serial) and the entity slot each car
        # owns. Through v1.4.22 the dict was replaced on every message, so
        # with two cars everything landed on slot 1 and slot 2 stayed
        # 'Unknown' (issue #2).
        self.elevator_cars: dict[str, dict] = {}
        self.elevator_slots: dict[str, int] = {}
        # 진단용 최근 SSE 메시지 / Recent SSE messages for diagnostics.
        self.elevator_messages: deque[dict] = deque(maxlen=30)

    async def _v2_device_status(self, args=None):
        """Update device status for v2 API."""
        await self._refresh_v2_status(scheduled=isinstance(args, datetime))

        if self.register_elevator and not self._stopping:
            for i in range(1, self.elevator_number + 1):
                self._elevator_registration(str(i))

    async def _v2_refresh_session(self):
        """Refresh session for v2 API."""
        try:
            if CONF_UUID in self.entry.data:
                session = await CloudAPI(self.session, self.entry.data[CONF_UUID]).login()
            else:
                from .v2_account import login_account
                session = await login_account(self.session, self.entry.data)
        except CloudError as exc:
            if str(exc) == "auth_failed":
                raise ConfigEntryAuthFailed("IPARK device authorization expired") from exc
            raise ConfigEntryNotReady("IPARK cloud unavailable") from exc
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_SESSION: session},
        )
        self.last_sess_refresh = datetime.now()

    async def discover_user_elevator(self):
        info = None
        try:
            info = await CloudAPI(self.session).site_info(self.entry.data[CONF_SESSION])
            self.user_elevator_supported = elevator_support(info)
            if isinstance(info, dict):
                try:
                    self.site_energy = min(5, max(0, int(info.get("site_energy") or 0)))
                except (ValueError, TypeError):
                    self.site_energy = 0
        except CloudError:
            self.user_elevator_supported = None
            LOGGER.warning("IPARK elevator capability unavailable; call buttons disabled by default")
        if onepass_support(info) is not False:
            await self.discover_doors()

    async def discover_doors(self):
        self.lobby_doors = []
        try:
            self.lobby_doors = await CloudAPI(self.session).doors(self.entry.data[CONF_SESSION])
        except CloudError:
            LOGGER.warning("IPARK lobby door list unavailable; reload the integration to retry")

    async def request_open_door(self, door_id):
        if not any(door["id"] == door_id for door in self.lobby_doors):
            raise CloudError("invalid_response")
        with self.health.guard(("door", door_id)):
            await CloudAPI(self.session).open_door(self.entry.data[CONF_SESSION], door_id)

    async def request_user_elevator(self, direction):
        with self.health.guard("elevator"):
            await CloudAPI(self.session).call_elevator(self.entry.data[CONF_SESSION], direction)

    async def elevator_call_request(self):
        """Send elevator call request."""
        url = f"{self.entry.data[CONF_SESSION][CONF_URL]}/v2/admin/elevators/home/apply"
        headers = {
            "Content-Type": "application/json",
            "Authorization": self.entry.data[CONF_UUID],
            "User-Agent": "Mozilla/5.0"
        }
        data = {
            "address": self.entry.data[CONF_IP_ADDRESS],
            "direction": "down"
        }

        try:
            async with self.session.post(url=url, headers=headers, json=data) as response:
                response.raise_for_status()
                resp = await response.json(content_type="text/plain")
                result_status = self.result_after_request(resp)

                if response.status == 200 and result_status == "ok":
                    LOGGER.info("Central server accepted the elevator request")
                    self.hass.create_task(self.fetch_elevator_status())
                else:
                    LOGGER.error(f"Only central server elevator request failed: {resp}")
        except Exception as ex:
            LOGGER.error(f"Error requesting elevator command: {ex}")

    async def fetch_elevator_status(self):
        """Fetch and process elevator status updates."""
        url = f"{self.entry.data[CONF_SESSION][CONF_URL]}/v2/admin/elevators/sse"
        try:
            async with self.session.get(url) as response:
                if response.status != 200:
                    LOGGER.error(f"Failed to fetch elevator status: {response.status}")
                    return

                async for line in response.content:
                    if line.startswith(b"data:"):
                        message = line.decode('utf-8').strip("data:").strip()
                        parsed = json.loads(message)
                        self._note_elevator_message(parsed)
                        if parsed.get("address") == self.register_elevator:
                            LOGGER.debug(f"Received message - elevator: {message}")
                            await self.handle_message_info(message)
                    if self.elevator_arrived:
                        self.elevator_arrived = False
                        break
        except Exception as ex:
            LOGGER.error(f"Fetch elevator status error occurred: {ex}")

    def _note_elevator_message(self, data: dict) -> None:
        """진단용으로 SSE 메시지를 남깁니다 / Keep an SSE message for diagnostics.

        address 값은 남기지 않고 우리 세대와 같은지만 기록합니다.
        The address itself is dropped; only whether it matches ours is kept.
        """
        if not isinstance(data, dict):
            return
        note = {k: v for k, v in data.items() if k != "address"}
        note["address_matches"] = data.get("address") == self.register_elevator
        note["time"] = datetime.now().isoformat(timespec="seconds")
        self.elevator_messages.append(note)

    def _elevator_slot(self, serial: str) -> int | None:
        """차량 Serial 에 고정 화면 번호를 줍니다 / Give a car a fixed slot.

        처음 보인 순서대로 1, 2, ... 를 주고 계속 유지합니다. 설정한
        엘리베이터 수보다 많으면 None 입니다.
        Slots are handed out in the order cars first appear and kept from
        then on. None once more cars appear than were configured.
        """
        if serial in self.elevator_slots:
            return self.elevator_slots[serial]
        if len(self.elevator_slots) >= self.elevator_number:
            return None
        slot = len(self.elevator_slots) + 1
        self.elevator_slots[serial] = slot
        return slot

    async def handle_message_info(self, message: str):
        """Process elevator message information."""
        data = json.loads(message)

        if "move_info" in data:
            move_info = data["move_info"]
            serial = str(move_info.get("Serial", ""))
            self.elevator_cars[serial] = move_info
            slot = self._elevator_slot(serial)
            LOGGER.debug("Elevator data: %s (slot %s)", self.elevator_cars, slot)
            if slot is None:
                LOGGER.debug(
                    "Elevator %s ignored: more cars than elevator_number=%d",
                    serial, self.elevator_number,
                )
                return
            floor = move_info.get("Floor", "-")
            move_dir = str(move_info.get("MoveDir", "")).capitalize()
            self.set_device("elevator", 1, f"floor_{slot}", floor)
            self.set_device("elevator", 1, f"direction_{slot}", move_dir)
        else:
            # 도착 / Arrival: show each car's last floor, then reset.
            last_floor = {
                slot: self.elevator_cars.get(serial, {}).get("Floor", "-")
                for serial, slot in self.elevator_slots.items()
            }
            for idx in range(1, self.elevator_number + 1):
                self.set_device("elevator", 1, f"floor_{idx}", last_floor.get(idx, "-"))
                self.set_device("elevator", 1, f"direction_{idx}", "Arrival")
            await asyncio.sleep(2)
            for idx in range(1, self.elevator_number + 1):
                self.set_device("elevator", 1, f"floor_{idx}", "-")
                self.set_device("elevator", 1, f"direction_{idx}", "Idle")
            self.elevator_cars.clear()
            self.elevator_arrived = True

    def diagnostics_snapshot(self) -> dict:
        """진단과 문제 신고용 상태 / State for diagnostics and problem reports."""
        return {
            "kind": "center",
            "cloud_health": self.health.snapshot() if hasattr(self, "health") else {},
            "version": getattr(self, "version", None),
            "features": [
                {"name": f.get("name"), "quantity": f.get("quantity"),
                 **({"division": f["division"]} if f.get("division") else {})}
                for f in self.features_list
                if isinstance(f, dict)
            ],
            "energy_kinds": getattr(self, "site_energy", 0),
            "car_poll": getattr(self, "car_poll", "off"),
            "elevator_number": self.elevator_number,
            "elevator_registered": bool(self.register_elevator),
            "elevator_slots": dict(self.elevator_slots),
            "elevator_cars": dict(self.elevator_cars),
            "elevator_messages": list(self.elevator_messages),
            "devices": len(getattr(self, "devices", {}) or {}),
        }

    async def turn_off_room_lights(self, feature, room):
        """Only allow a room that returned a normal light status this session."""
        if feature not in ("light", "livinglight") or (feature, room) not in self.light_rooms:
            raise HomeAssistantError("No matching BESTIN lighting group has been discovered")
        await self.request_feature_command(feature, room, "all", "off")

    async def request_feature_command(
        self, device_type: str, room_id: int, unit: str, value: dict | str
    ):
        """Send feature command request."""
        session = self.entry.data[CONF_SESSION]
        refresh_unit = None
        data = {"unit": unit, "state": value}
        if device_type == "ventil":
            data = {"unit": self.ventil_units.get(room_id, "ventil"), "state": value, "mode": ""}
        elif device_type in ("dimming_light", "dimming_livinglight"):
            data = {"unit": unit, **value, "mode": ""}
        elif device_type == "smartlight":
            data.update({"unit": unit[-1], **value})
        elif device_type == "thermostat" and self.thermostat_division:
            refresh_unit = f"room{room_id}"
            room_id = 1
            parts = str(value).split("/")
            if parts[0] not in ("on", "off"):
                parts.insert(0, "on")
            state = parts[0]
            if len(parts) > 1:
                step = self.thermostat_step or 1.0
                target = float(parts[1])
                if not 5 <= target <= 40:
                    raise HomeAssistantError("Invalid BESTIN temperature")
                state += f"/{int(target / step + 0.5) * step:g}"
            data = {"unit": refresh_unit, "state": state}

        url = f"{session[CONF_URL]}/v2/api/features/{device_type}/{room_id}/apply"
        headers = {"Content-Type": "application/json", "User-Agent": V2_USER_AGENT,
                   "access-token": session["access-token"]}
        try:
            async with self.session.put(
                url=url, headers=headers, json=data, allow_redirects=False, timeout=15
            ) as response:
                response.raise_for_status()
                resp = await response.json()
                accepted = response.status == 200 and self.result_after_request(resp) == "ok"
        except Exception as exc:
            raise HomeAssistantError(
                f"BESTIN {device_type} command could not be confirmed ({type(exc).__name__})"
            ) from None
        if not accepted:
            self.health.failure("command_rejected")
            raise HomeAssistantError(f"BESTIN rejected the {device_type} command")

        expected = value.get(ATTR_STATE) if isinstance(value, dict) else value
        if unit == "all" and device_type in ("light", "livinglight"):
            await asyncio.sleep(0.3)
            states = await self.fetch_feature_status(device_type, room_id)
            if not states or any(state != "off" for state in states.values()):
                raise HomeAssistantError("BESTIN could not confirm all lights off")
        elif device_type in {"light", "livinglight", "smartlight"} and expected in ("on", "off"):
            await self._confirm_light_status(device_type, room_id, unit[-1], expected)
        elif device_type == "mode":
            await asyncio.sleep(2.5)
            states = await self.fetch_feature_status(device_type, room_id)
            if not states or states.get(unit) != "unoccupied":
                raise HomeAssistantError("BESTIN away mode could not be confirmed")
        elif refresh_unit:
            await self.fetch_feature_status(device_type, room_id, refresh_unit)
        else:
            await self.fetch_feature_status(device_type, room_id)

    async def set_away_mode(self, room_id):
        states = await self.fetch_feature_status("mode", room_id)
        if not states or len(states) != 1:
            raise HomeAssistantError("Unable to verify BESTIN away mode")
        unit, state = next(iter(states.items()))
        if state == "unoccupied":
            return
        if state != "normal":
            raise HomeAssistantError("Unexpected BESTIN away mode")
        await self.request_feature_command("mode", room_id, unit, "unoccupied")

    async def fetch_feature_status(self, feature_name: str, room_id: int, unit=None):
        async def read(session):
            if unit is None:
                return await self._read_feature_status(feature_name, room_id, session)
            return await self._read_feature_status(feature_name, room_id, session, unit)
        try:
            return await self._authenticated_read(read)
        except Exception as exc:
            LOGGER.warning("Unable to read %s status: %s", feature_name, type(exc).__name__)
            return None

    async def _read_feature_status(self, feature_name: str, room_id: int, session: dict, requested_unit=None):
        url = f"{session[CONF_URL]}/v2/api/features/{feature_name}/{room_id}/apply"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": V2_USER_AGENT,
            "access-token": session["access-token"],
        }
        options = {"params": {"unit": requested_unit}} if requested_unit else {}
        async with self.session.get(url=url, headers=headers, allow_redirects=False, timeout=15, **options) as response:
            response.raise_for_status()
            resp = await response.json()
            result_status = self.result_after_request(resp)

            if response.status == 200 and result_status == "ok":
                LOGGER.debug("Fetched %s status for room %s", feature_name, room_id)
                is_dim = feature_name in ("dimming_light", "dimming_livinglight")
                if (feature_name == "smartlight" or is_dim) and "map" in resp:
                    units = [
                        unit for map in resp["map"]
                        if map["units"] is not None
                        for unit in map["units"]
                    ]
                else:
                    units = resp["units"]

                states = {}
                for unit in units:
                    if is_dim:
                        key = "dimlivinglight" if feature_name == "dimming_livinglight" else "dimlight"
                        wire_unit = str(unit["unit"])
                        pos = wire_unit.removeprefix("switch").removeprefix("light")
                        if not pos.isdecimal() or unit.get("state") not in ("on", "off"):
                            continue
                        level = unit.get("dimming")
                        value = int(level) if str(level).isdecimal() else None
                        if value is not None and not 0 <= value <= 100:
                            continue
                        ref = (key, room_id, int(pos))
                        previous = self.dimming_units.get(ref)
                        scale = 100 if (value or 0) > 10 else (previous[2] if previous else 10)
                        if str(unit.get("dimming_max")) in ("10", "100"):
                            scale = int(unit["dimming_max"])
                            if value is not None and value > scale:
                                continue
                        self.dimming_units[ref] = (feature_name, wire_unit, scale)
                        state = {ATTR_STATE: unit["state"] == "on", ColorMode.BRIGHTNESS: value,
                                 ColorMode.COLOR_TEMP: None, "dimming_max": scale}
                        self.set_device(key, room_id, str(int(pos)), state)
                        states[pos] = state
                        continue
                    if feature_name == "smartlight":
                        unit_last = str(unit["unit"])
                        unit_state = {
                            ATTR_STATE: unit["state"] == "on",
                            ColorMode.BRIGHTNESS: int(unit["dimming"]) if unit["dimming"] != "null" else None,
                            ColorMode.COLOR_TEMP: int(unit["color"]) if unit["color"] != "null" else None,
                        }
                    else:
                        name = str(unit["unit"]) if unit.get("unit") is not None else "null"
                        unit_last = name[-1]
                        unit_state = unit["state"]
                        if feature_name == "ventil":
                            self.ventil_units[room_id] = name
                            unit_state = {"on": SPEED_STR_LOW, "unknown": "off"}.get(unit_state, unit_state)
                        elif feature_name == "thermostat" and self.thermostat_division:
                            unit_last = (requested_unit or name).removeprefix("room")
                        elif feature_name == "mode":
                            self.set_device("mode", room_id, None, unit_state)
                            states[name] = unit_state
                            continue

                    if feature_name in ["light", "smartlight", "livinglight", "gas", "doorlock"]:
                        self._parse_common_status(feature_name, room_id, unit_last, unit_state)
                    if hasattr(self, name := f"_parse_{feature_name}_status"):
                        getattr(self, name)(room_id, unit_last, unit_state)
                    states[str(unit_last)] = unit_state
                if states and feature_name in ("light", "livinglight"):
                    self.light_rooms.add((feature_name, room_id))
                return states
            else:
                self.health.failure("status_rejected")
                LOGGER.warning("BESTIN refused the %s status read", feature_name)

    async def process_features(self, features: list[dict]):
        results_ok = []
        for feature in features:
            if not isinstance(feature, dict) or not isinstance(feature.get("name"), str):
                continue
            name = feature["name"]
            if name not in {"light", "livinglight", "smartlight", "gas", "doorlock",
                            "dimming_light", "dimming_livinglight",
                            "electric", "thermostat", "temper", "ventil", "mode"}:
                continue
            try:
                quantity = int(feature.get("quantity") or 0)
                division = int(feature.get("division") or 0) if name == "thermostat" else 0
            except (TypeError, ValueError):
                LOGGER.warning("Invalid BESTIN feature count for %s", name)
                continue
            if quantity < 1:
                continue
            if name == "thermostat":
                self.thermostat_division = max(0, division)
                try:
                    step = float(feature.get("option") or 0)
                except (ValueError, TypeError):
                    step = 0
                self.thermostat_step = step if 0 < step <= 1 else (1.0 if self.thermostat_division else None)
            if name == "thermostat" and self.thermostat_division:
                results = []
                for room in range(1, self.thermostat_division + 1):
                    results.append(await self.fetch_feature_status(name, 1, f"room{room}"))
            else:
                if name in ("livinglight", "dimming_livinglight", "thermostat"):
                    quantity = 1
                results = await asyncio.gather(*(
                    self.fetch_feature_status(name, room) for room in range(1, quantity + 1)
                ))
            results_ok.extend(bool(result) for result in results)
            if self._dashboard_reads is not None and results and all(results):
                self._dashboard_reads.add(name)
        return bool(results_ok) and all(results_ok)

    async def fetch_feature_list(self):
        try:
            resp = await self.get_cloud_json("/v2/api/features/apply")
            if not isinstance(resp, dict) or resp.get("result") != "ok" or not isinstance(resp.get("features"), list):
                LOGGER.warning("Unable to retrieve the BESTIN feature list")
                return
            self.features_list = resp["features"]
            return await self.process_features(self.features_list)
        except Exception as exc:
            LOGGER.warning("Unable to load BESTIN features: %s", type(exc).__name__)


class BestinCenterAPI(CenterAPIv2):
    """BestinCenterAPI for Smart Home 1.0/2.0 API."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        entity_groups: dict[str, set[str]],
        hub_id: str,
        version: str,
        add_device_callback: Callable
    ) -> None:
        """Initialize API and create session."""
        super().__init__(hass, entry)
        self.hass = hass
        self.entry = entry
        self.entity_groups = entity_groups
        self.hub_id = hub_id
        self.version = version
        self.add_device_callback = add_device_callback

        connector = aiohttp.TCPConnector()
        self.health = CloudHealth()
        self.session = aiohttp.ClientSession(
            connector=connector, trace_configs=[self.health.trace_config()]
        )

        self.tasks: list[Callable[[], None]] = []
        self.devices: dict[str, DeviceProfile] = {}
        self.last_update_time: datetime = datetime.now()
        self._init_runtime()
        self._init_household()
        self.last_sess_refresh = datetime.now()
        self.ventil_units = {}
        self.dimming_units = {}
        self.light_rooms = set()
        self.thermostat_division = 0
        self.thermostat_step = None

    def get_short_hash(self, id: str) -> str:
        """Generate a short hash from the given ID."""
        hash_object = hashlib.sha256(id.encode()).digest()
        return base64.urlsafe_b64encode(hash_object)[:8].decode("utf-8").upper()

    async def start(self):
        """Start the API operations."""
        version_suffix = self.version[11:12]  # Smart Home 1.0

        refresh_session_interval = timedelta(
            minutes=15 if version_suffix == "1" else (
                V2_ACCOUNT_REFRESH_MINUTES if CONF_V2_ACCOUNT_ID in self.entry.data else 60
            )
        )
        device_status_interval = timedelta(
            minutes=self.entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )

        refresh_session = getattr(self, f"_v{version_suffix}_refresh_session")
        device_status = getattr(self, f"_v{version_suffix}_device_status")

        await refresh_session()
        if version_suffix == "2":
            await self.discover_user_elevator()
            refresh_session = self._scheduled_v2_session_refresh
        self._initial_status_task = self.hass.async_create_task(device_status())

        self.tasks = [
            async_track_time_interval(self.hass, refresh_session, refresh_session_interval),
            async_track_time_interval(self.hass, device_status, device_status_interval)
        ]

        if version_suffix == "2":
            self.schedule_household_reads()

    async def stop(self):
        """Stop all running tasks and timers and close the HTTP session."""
        self._stopping = True
        if self.tasks:
            for task in self.tasks:
                task()
            self.tasks = []
        initial = getattr(self, "_initial_status_task", None)
        if initial is not None and not initial.done():
            initial.cancel()
            await asyncio.gather(initial, return_exceptions=True)
        if self._session_refresh_task is not None:
            self._session_refresh_task.cancel()
            await asyncio.gather(self._session_refresh_task, return_exceptions=True)
            self._session_refresh_task = None
        light_tasks = [task for task, _ in self._pending_light_status.values()]
        for task in light_tasks:
            task.cancel()
        if light_tasks:
            await asyncio.gather(*light_tasks, return_exceptions=True)
            self._pending_light_status.clear()
        # 세션을 닫지 않으면 다시 불러올 때마다 'Unclosed client session' 이 쌓입니다.
        # Close the session, or every reload leaves one open ("Unclosed client session").
        if not self.session.closed:
            await self.session.close()

    @callback
    async def enqueue_command(self, device_id: str, value: Any, **kwargs: dict | None):
        """Enqueue a command for a device."""
        parts = device_id.split("_")
        device_type = parts[1]
        room_id = int(parts[2])
        # None 은 "기기 ID 에 위치 번호가 없음" 입니다. 0 은 실제 위치 번호라서
        # 방 번호로 바꾸면 안 됩니다. (pjb5592 님 포크에서 찾은 문제)
        # None means "the device ID has no position". 0 is a real position and
        # must not fall back to the room number. (Found in pjb5592's fork.)
        pos_id = None
        sub_type = None

        if len(parts) > 3:
            if parts[3].isdigit():
                pos_id = int(parts[3])
            else:
                sub_type = parts[3]
        if len(parts) > 4:
            pos_id = int(parts[4])
            sub_type = parts[3]
        # 표준 HA preset_mode → 정규 setpoint 송신 (듀티 사이클은 iparkapp 한정).
        # Standard HA preset_mode → push the canonical setpoint to the
        # wallpad. Slow duty-cycle modulation stays iparkapp-only for now.
        if kwargs and ("preset_mode" in kwargs or "preset" in kwargs):
            from .duty_cycle import PRESET_PROFILES
            preset = kwargs.get("preset_mode") or kwargs.get("preset")
            profile = PRESET_PROFILES.get(preset)
            if profile is None:
                LOGGER.warning("Unknown preset %r ignored", preset)
                return
            value = profile.canonical_setpoint_c
            sub_type = SERVICE_SET_TEMPERATURE
            kwargs = None  # handled
        if kwargs:
            sub_type, value = next(iter(kwargs.items()))

        if self.version == SMART_HOME_1:
            if device_type == "doorlock":
                LOGGER.warning("For doorlock, command is not supported.")
            else:
                unit_id = f"{sub_type}{room_id if pos_id is None else pos_id}" \
                    if kwargs else f"{device_type}{'' if pos_id is None else pos_id}"
                await self.request_home_device(device_type, room_id, unit_id, value)
        else:
            if device_type in ("dimlight", "dimlivinglight"):
                binding = self.dimming_units.get((device_type, room_id, pos_id))
                if not binding or not isinstance(value, dict):
                    raise HomeAssistantError("BESTIN dimming channel has not been discovered")
                feature, wire_unit, _ = binding
                await self.request_feature_command(feature, room_id, wire_unit, value)
                return
            if device_type == "mode":
                if kwargs and kwargs.get("arm") == "away":
                    await self.set_away_mode(room_id)
                return
            if device_type == "elevator":
                try:
                    with self.health.guard("elevator"):
                        await self.elevator_call_request()
                except CloudError as exc:
                    raise HomeAssistantError("BESTIN elevator call already requested") from exc
            else:
                unit_id = (
                    f"{sub_type}{room_id if pos_id is None else pos_id}"
                    if kwargs else f"{device_type}1"
                )
                await self.request_feature_command(device_type, room_id, unit_id, value)

    def get_devices_from_domain(self, domain: str) -> list:
        """Get devices for a specific domain.

        플랫폼이 준비되기 전에 상태가 온 장치도 돌려줘요 (iparkapp.py 의
        v1.4.20 수정과 같아요). 예전에는 이미 엔티티가 된 장치만 돌려줘서,
        아이디 로그인처럼 시작이 빠르면 조명·도어락이 생기지 않았어요.
        Also returns devices whose status arrived before the platform was
        set up (the same fix iparkapp.py got in v1.4.20). This used to list
        only devices that already had an entity, so with a fast start (the
        ID login) the lights and doorlock never got entities.
        """
        return [
            device for device in self.devices.values() if device.domain == domain
        ]

    def initial_device(self, device_id: str, sub_id: str | None, state: Any) -> dict:
        """Initialize a device with given parameters."""
        device_type, device_room = device_id.split("_")

        did_suffix = f"_{sub_id}" if sub_id else ""
        device_id = f"{BRAND_PREFIX}_{device_id}{did_suffix}"
        # 표시명에는 식별자만 넣습니다. 친근한 유형 라벨은 device_info 레벨에서
        # 한 번만 붙으므로 여기서 또 넣으면 중복됩니다 (예: "Temper Temper 1").
        # Entity name carries only room / sub-id; the friendly type label is
        # added once at device_info level. Keeping it here too produced ugly
        # doubled names like "BESTIN Temper Temper 1".
        if device_type == "energy" and sub_id in ENERGY_FRIENDLY_LABELS:
            device_name = ENERGY_FRIENDLY_LABELS[sub_id]
            if sub_id.startswith("avg_") and sub_id != "avg_elec":
                device_name = device_name.replace("neighbor avg", "complex avg")
        elif sub_id:
            sub_id_parts = sub_id.split("_")
            device_name = f"{device_room} {' '.join(sub_id_parts)}".strip()
        else:
            device_name = f"{device_room}"

        if sub_id and not sub_id.isdigit():
            device_type = f"{device_type}:{''.join(filter(str.isalpha, sub_id))}"

        if device_type not in MAIN_DEVICES:
            uid_suffix = f"-{self.get_short_hash(self.hub_id)}"
        else:
            uid_suffix = ""
        unique_id = f"{device_id}{uid_suffix}"

        if device_id not in self.devices:
            device_info = DeviceInfo(
                device_type=device_type,
                name=device_name,
                room=device_room,
                state=state,
                device_id=device_id,
            )
            self.devices[device_id] = DeviceProfile(
                enqueue_command=self.enqueue_command,
                domain=self._device_domain(device_type),
                unique_id=unique_id,
                info=device_info,
            )
        return self.devices[device_id]

    def _device_domain(self, device_type):
        if device_type.startswith("energy:"):
            return DEVICE_PLATFORM_MAP["energy"]
        if device_type == "mode" and self.version != SMART_HOME_1:
            return "alarm_control_panel"
        return DEVICE_PLATFORM_MAP[device_type]

    def set_device(
        self, device_type: str, device_number: int, unit_id: str | None, status: Any
    ):
        """Set device status and add it if not exists."""
        if device_type not in DEVICE_PLATFORM_MAP:
            LOGGER.error(f"Unsupported device type: {device_type}")
            return

        device_id = f"{device_type}_{device_number}"
        device = self.initial_device(device_id, unit_id, status)

        device_platform = device.domain
        device_uid = device.unique_id
        device_info = device.info
        if device_uid not in self.entity_groups.get(device_platform, []):
            signal = PLATFORM_SIGNAL_MAP[device_platform]
            self.add_device_callback(signal, device)

        if device_info.state != status:
            device_info.state = status
            device.update_callbacks()

    def parse_xml_response(self, response: str) -> str:
        """Parse XML response and return result."""
        try:
            result = xmltodict.parse(response)
            return result["imap"]["service"]["@result"]
        except Exception as ex:
            LOGGER.error(f"XML parsing error: {ex}")
            return None

    def result_after_request(self, response: dict | str) -> str:
        """Process response after request based on API version."""
        if self.version == SMART_HOME_1:
            result_data = self.parse_xml_response(response)
        else:
            result_data = response.get("result", None)
        return result_data

    def _elevator_registration(self, id: str):
        """Register elevator device."""
        self.set_device("elevator", 1, id, False)
        self.set_device("elevator", 1, f"floor_{id}", "-")
        self.set_device("elevator", 1, f"direction_{id}", "Idle")

    def _parse_common_status(
        self, device_type: str, device_number: int, unit_num: str, unit_status: dict | str
    ):
        """Parse common status for devices."""
        if isinstance(unit_status, dict):
            status_value = unit_status
        else:
            status_value = unit_status in ["on", "open"]
        self.set_device(device_type, device_number, unit_num, status_value)

    def _parse_electric_status(
        self, device_number: int, unit_num: str, unit_status: str
    ):
        """Parse electric device status."""
        status_parts = unit_status.split("/")
        for status_key in status_parts:
            is_set = status_key in ["set", "unset"]
            conv_unit_num = f"standbycut_{unit_num}" if is_set else unit_num
            status_value = status_key in ["set", "on"]
            if (
                # Version 1 has one standby power cut-off per room
                self.version == SMART_HOME_1
                and conv_unit_num.startswith("standbycut_")
                and int(unit_num) > 1
            ):
                continue
            self.set_device("electric", device_number, conv_unit_num, status_value)

    def _parse_thermostat_status(
        self, device_number: int, unit_num: str, unit_status: str
    ):
        """Parse thermostat status."""
        status_parts = unit_status.split("/")
        if self.thermostat_division and not 5 <= float(status_parts[1]) <= 40:
            return
        from .duty_cycle import PRESET_MODES_DEFAULT
        status_value = {
            ATTR_HVAC_MODE: HVACMode.HEAT if status_parts[0] == "on" else HVACMode.OFF,
            SERVICE_SET_TEMPERATURE: float(status_parts[1]),
            ATTR_CURRENT_TEMPERATURE: float(status_parts[2]),
            # 표준 HA preset_mode 지원 (듀티 사이클 없이 setpoint 만 변경).
            # Standard HA preset_mode (setpoint-only; no duty-cycle modulation on this gateway).
            "preset_modes": list(PRESET_MODES_DEFAULT),
        }
        self.set_device("thermostat", unit_num, None, status_value)

    def _parse_temper_status(
        self, device_number: int, unit_num: str, unit_status: str
    ):
        """Parse temper(thermostat) status."""
        status_parts = unit_status.split("/")
        from .duty_cycle import PRESET_MODES_DEFAULT
        status_value = {
            ATTR_HVAC_MODE: HVACMode.HEAT if status_parts[0] == "on" else HVACMode.OFF,
            SERVICE_SET_TEMPERATURE: float(status_parts[1]),
            ATTR_CURRENT_TEMPERATURE: float(status_parts[2]),
            # 표준 HA preset_mode 지원 (듀티 사이클 없이 setpoint 만 변경).
            # Standard HA preset_mode (setpoint-only; no duty-cycle modulation on this gateway).
            "preset_modes": list(PRESET_MODES_DEFAULT),
        }
        self.set_device("temper", unit_num, None, status_value)

    def _parse_ventil_status(
        self, device_number: int, unit_num: str, unit_status: str
    ):
        """Parse ventilation status."""
        is_off = unit_status == "off"
        speed_list = [SPEED_STR_LOW, SPEED_STR_MEDIUM, SPEED_STR_HIGH]
        status_value = {
            ATTR_STATE: not is_off,
            WIND_SPEED: unit_status if not is_off else "off",
            "speed_list": speed_list,
            ATTR_PRESET_MODE: None,
        }
        self.set_device("ventil", device_number, None, status_value)

    async def _v1_device_status(self, args=None):
        """Update device status for v1 API."""
        if isinstance(args, datetime):
            self.last_update_time = args

        await asyncio.gather(
            *[self.fetch_device_status("light", i) for i in range(6)],
            *[self.fetch_device_status("electric", i) for i in range(1, 6)],
            *[self.fetch_device_status("temper", i) for i in range(1, 6)],
            self.fetch_device_status("gas"),
            self.fetch_device_status("ventil"),
            self.fetch_device_status("doorlock")
        )

    async def _v1_refresh_session(self, args=None):
        """Refresh session for v1 API."""
        url = f"http://{self.entry.data[CONF_IP_ADDRESS]}/webapp/data/getLoginWebApp.php"
        params = {
            "login_ide": self.entry.data[CONF_USERNAME],
            "login_pwd": self.entry.data[CONF_PASSWORD]
        }
        try:
            async with self.session.get(url=url, params=params, timeout=5) as response:
                resp = await response.json(content_type="text/html")
                if response.status != 200 or "_fair" in resp:
                    LOGGER.error(f"Session refresh failed: {resp.get('msg', 'Unknown error')}")
                    return

                cookies = response.cookies
                new_cookie = {
                    "PHPSESSID": cookies.get("PHPSESSID").value if cookies.get("PHPSESSID") else None,
                    "user_id": cookies.get("user_id").value if cookies.get("user_id") else None,
                    "user_name": cookies.get("user_name").value if cookies.get("user_name") else None,
                }
                LOGGER.debug(f"Session refreshed: {resp}, Cookie: {new_cookie}")
                if isinstance(args, datetime):
                    self.last_sess_refresh = args
                self.hass.config_entries.async_update_entry(
                    entry=self.entry,
                    data={**self.entry.data, CONF_SESSION: new_cookie},
                )
                await asyncio.sleep(1)
        except Exception as ex:
            LOGGER.error(f"Exception during session refresh: {type(ex).__name__}: {ex}")

    async def _v1_fetch_status(
        self, url: str, params: dict, device_type: str, device_number: int
    ):
        """Fetch status for v1 API devices."""
        cookies = self.entry.data[CONF_SESSION]
        try:
            async with self.session.get(url=url, cookies=cookies, params=params) as response:
                response.raise_for_status()
                response_text = await response.text()
                if not response_text.strip():
                    LOGGER.warning(f"Empty response for {device_type}")
                    return

                try:
                    root = ET.fromstring(response_text)
                except ET.ParseError as e:
                    LOGGER.error(f"XML parsing error for {device_type}: {e}")
                    return

                status_infos = root.findall(".//status_info")
                if not status_infos:
                    LOGGER.warning(f"No status info found for {device_type}")
                    return
                unit_statuses = [
                    (info.attrib["unit_num"], info.attrib["unit_status"])
                    for info in status_infos
                ]
                for unit_num, unit_status in unit_statuses:
                    if device_type in ["light", "livinglight", "gas", "doorlock"]:
                        self._parse_common_status(device_type, device_number, unit_num[-1], unit_status)
                    if hasattr(self, name := f"_parse_{device_type}_status"):
                        getattr(self, name)(device_number, unit_num[-1], unit_status)
        except Exception as ex:
            LOGGER.error(f"Error getting status for {device_type}: {ex}")

    async def fetch_device_status(self, device_type: str, device_number: int = 1):
        """Fetch status for a specific device type."""
        params = {
            "req_action": "status"
        }

        if device_type == "light":
            params["req_name"] = "remote_access_light" if device_number != 0 else "remote_access_livinglight"
            if device_number != 0:
                params["req_dev_num"] = device_number
        elif device_type == "electric":
            params["req_name"] = "remote_access_electric"
            params["req_dev_num"] = device_number
        elif device_type == "temper":
            params["req_name"] = "remote_access_temper"
            params["req_unit_num"] = f"room{device_number}"
        elif device_type == "gas":
            params["req_name"] = "remote_access_gas"
        elif device_type == "ventil":
            params["req_name"] = "remote_access_ventil"
        elif device_type == "doorlock":
            params["req_name"] = "remote_access_doorlock"

        url = f"http://{self.entry.data[CONF_IP_ADDRESS]}/mobilehome/data/getHomeDevice.php"
        await self._v1_fetch_status(url, params, device_type, device_number)

    async def request_home_device(
        self, device_type: str, room_id: int, unit: str, value: str
    ):
        """Request a home device."""
        params = {
            "req_name": "remote_access_livinglight"
                if device_type == "light" and room_id == 0 else f"remote_access_{device_type}",
            "req_action": "control",
            "req_unit_num": unit,
            "req_ctrl_action": value,
        }
        if device_type not in ["gas", "ventil"]:
            params["req_dev_num"] = room_id

        url = f"http://{self.entry.data[CONF_IP_ADDRESS]}/mobilehome/data/getHomeDevice.php"
        cookies = self.entry.data[CONF_SESSION]
        try:
            async with self.session.get(url=url, cookies=cookies, params=params) as response:
                response.raise_for_status()
                resp = await response.text()
                result_status = self.result_after_request(resp)

                if response.status == 200 and result_status == "ok":
                    LOGGER.info(f"{device_type} in room {room_id} set to {unit}={value}.")
                    await self.fetch_device_status(device_type, room_id)
                else:
                    LOGGER.warning(f"Failed to set {device_type} in room {room_id}. Response: {resp}")
        except Exception as ex:
            LOGGER.error(f"Error setting {device_type} in room {room_id}: {ex}")
