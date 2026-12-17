import logging

from typing import Callable, Any, Set
from dataclasses import dataclass, field

from homeassistant.const import Platform

DOMAIN = "bestin"
NAME = "BESTIN"
VERSION = "1.7.0"

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.EVENT,
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.FAN,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]

LOGGER = logging.getLogger(__package__)

CONF_VERSION = "version"
CONF_VERSION_1 = "version1.0"
CONF_VERSION_2 = "version2.0"
CONF_SESSION = "session"

DEFAULT_PORT = 8899
DEFAULT_MAX_SEND_RETRY = 10
DEFAULT_PACKET_VIEWER = False

DEFAULT_SCAN_INTERVAL = 30

SMART_HOME_1 = "Smart Home 1.0"
SMART_HOME_2 = "Smart Home 2.0"

# Renew account tokens before the 60-minute expiry.
V2_ACCOUNT_TOKEN_PATH = "/v2/api/token"
V2_ACCOUNT_REFRESH_MINUTES = 50
CONF_V2_ACCOUNT_URL = "v2_account_url"
CONF_V2_ACCOUNT_ID = "v2_account_id"
CONF_V2_ACCOUNT_PASSWORD = "v2_account_password"
# 차량 입출차 기록 (공식 앱의 입출차 조회). 최신 기록부터 와요. car_mode 는 앱의
# 표와 같아요: 1 입차, 2 출차, 3 주차.
# Car entry records (the official app's car history), newest first. car_mode
# follows the app's table: 1 entered, 2 exited, 3 parked.
V2_CARS_PATH = "/v2/api/cars"
V2_CAR_EVENTS: dict[str, str] = {"1": "entered", "2": "exited", "3": "parked"}
# 기록마다 내는 버스 이벤트. 로그북은 이것으로 차량 번호와 서버 시각을 보여 줘요.
# The bus event per record; the logbook uses it to show the plate and server time.
EVENT_BESTIN_CAR = "bestin_car"
# 옵션: 끄기 (기본), 정기 조회와 함께, 2분마다 (자동화용).
# Option: off (default), with the regular update, every 2 minutes (automations).
CONF_CAR_POLL = "car_poll"
CAR_POLL_OFF = "off"
CAR_POLL_REGULAR = "regular"
CAR_POLL_FAST = "fast"
CAR_POLL_MODES: tuple[str, ...] = (CAR_POLL_OFF, CAR_POLL_REGULAR, CAR_POLL_FAST)
DEFAULT_CAR_POLL = CAR_POLL_OFF
CAR_FAST_POLL_SECONDS = 120
# 한 번에 읽는 기록 수. 2분마다면 적게, 정기 조회면 그 사이 기록을 다 받게.
# Records per read: few every 2 minutes, enough to cover a regular interval.
CAR_FAST_LIMIT = 5
CAR_REGULAR_LIMIT = 20

# 에너지 사용량 (공식 앱의 에너지 화면). 이번 달 행 하나만 읽어요. 번호는 앱의
# 순서예요: 01 전기, 02 수도, 03 가스, 04 온수, 05 난방 (06 탄소는 안 써요).
# refs/site 의 site_energy 가 단지에서 쓰는 개수예요 (앱처럼 앞에서부터).
# Energy usage (the official app's energy screen); only the newest month
# is read. Numbers follow the app: 01 electricity, 02 water, 03 gas,
# 04 hot water, 05 heating (06, carbon, is not used). refs/site
# "site_energy" is how many the complex has, counted from the front as
# the app does.
V2_ENERGY_PATH = "/v2/api/meter/monthly/energies?skip=0&limit=1"
V2_ENERGY_KINDS: tuple[str, ...] = ("elec", "water", "gas", "hwater", "heat")
# 같은 평형 평균은 서버가 정수로만 줘요 (단지 평균은 소수 셋째 자리까지).
# 값이 작은 수도·가스·온수·난방은 단지 평균을 쓰고 전기만 같은 평형 평균이에요.
# The server sends the same-size average as whole numbers only (the complex
# average has three decimals). Water, gas, hot water and heating are small, so
# they use the complex average; only electricity shows same-size homes.

V2_ENERGY_COMPLEX_AVG_KINDS: frozenset[str] = frozenset({"water", "gas", "hwater", "heat"})

READ_BACKOFF_THRESHOLD = 5
READ_BACKOFF_SECONDS = 3600

SPEED_INT_LOW = 1
SPEED_INT_MEDIUM = 2
SPEED_INT_HIGH = 3

SPEED_STR_LOW = "low"
SPEED_STR_MEDIUM = "mid"
SPEED_STR_HIGH = "high"

PRESET_NONE = "none"
PRESET_NV = "natural_ventilation"

BRAND_PREFIX = "bestin"

NEW_BINARY_SENSOR = "binary_sensors"
NEW_CLIMATE = "climates"
NEW_FAN = "fans"
NEW_LIGHT = "lights"
NEW_SENSOR = "sensors"
NEW_SWITCH = "switchs"

MAIN_DEVICES: list[str] = [
    "fan",
    "ventil",
    "elevator:direction",
    "elevator:floor",
    "gas",
    "doorlock",
    "elevator",
    "mode",
]

NEW_ALARM = "alarm_control_panels"
NEW_EVENT = "events"
PLATFORM_SIGNAL_MAP = {
    Platform.EVENT.value: NEW_EVENT,
    Platform.ALARM_CONTROL_PANEL.value: NEW_ALARM,
    Platform.BINARY_SENSOR.value: NEW_BINARY_SENSOR,
    Platform.CLIMATE.value: NEW_CLIMATE,
    Platform.FAN.value: NEW_FAN,
    Platform.LIGHT.value: NEW_LIGHT,
    Platform.SENSOR.value: NEW_SENSOR,
    Platform.SWITCH.value: NEW_SWITCH,
}

DEVICE_PLATFORM_MAP = {
    "temper": Platform.CLIMATE.value,
    "thermostat": Platform.CLIMATE.value,
    "fan": Platform.FAN.value,
    "ventil": Platform.FAN.value,
    "dimlight": Platform.LIGHT.value,
    "dimlivinglight": Platform.LIGHT.value,
    "light": Platform.LIGHT.value,
    "light:dcvalue": Platform.SENSOR.value,
    "smartlight": Platform.LIGHT.value,
    "livinglight": Platform.LIGHT.value,
    "outlet": Platform.SWITCH.value,
    "outlet:cutvalue": Platform.SENSOR.value,
    "outlet:standbycut": Platform.SWITCH.value,
    "outlet:powercons": Platform.SENSOR.value,
    "energy": Platform.SENSOR.value,
    "car": Platform.EVENT.value,
    "doorlock": Platform.SWITCH.value,
    "elevator": Platform.SWITCH.value,
    "elevator:direction": Platform.SENSOR.value,
    "elevator:floor": Platform.SENSOR.value,
    # 외출(away) 모드 — iparkapp 게이트웨이에서만 노출됨.  서버는 "normal" /
    # "unoccupied" 두 상태를 ``remote_access_mode`` 로 보고하며, 활성화 명령
    # ``unoccupied`` 만 받습니다 (해제는 키패드의 비밀번호 입력이 필요한
    # 보안 모델). v1.4.6: 읽기 전용 binary_sensor 로 노출. arm 버튼은 v1.4.7
    # 이후 별도 platform 추가 검토 예정.
    # iparkapp-only away/alarm-arm state. Server reports "normal" or
    # "unoccupied" via ``remote_access_mode`` and accepts only the arm
    # command — disarming requires the keypad passcode by design. Exposed
    # read-only here; a separate arm button is on the v1.4.7+ shortlist.
    "mode": Platform.BINARY_SENSOR.value,
    "electric": Platform.SWITCH.value,
    "electric:standbycut": Platform.SWITCH.value,
    "gas": Platform.SWITCH.value,
    # 'heatsource' (unit_cnt 를 초과해 응답되던 추가 난방 온도 값) 는 v1.4.11
    # 에서 완전히 제거되었습니다 — 아래 ENERGY_FRIENDLY_LABELS 주석 참고.
    # 'heatsource' (the extra heat reading the wallpad reports past
    # ``status_map.unit_cnt``) was dropped entirely in v1.4.11 — see the
    # ENERGY_FRIENDLY_LABELS comment below for why.
}

# iPark 앱에는 도어락 제어 경로가 없으므로 이 게이트웨이에서만 읽기 전용입니다.
# RS-485 와 클라우드는 포크 이전과 같이 switch 입니다.
# The iPark app has no door lock control endpoint, so the door lock is read-only
# on that gateway only. RS-485 and cloud keep the pre-fork switch.
IPARKAPP_PLATFORM_MAP = {
    **DEVICE_PLATFORM_MAP,
    "doorlock": Platform.BINARY_SENSOR.value,
}

# 친근한 표시명 — Friendly display names for HA entities. The internal
# device_type strings (e.g. ``livinglight``, ``temper``) stay stable so that
# device-registry identifiers and unique_ids do not drift across versions;
# this map is consulted only for what HA shows on screen.
FRIENDLY_TYPE_NAMES: dict[str, str] = {
    "livinglight": "Light",
    "dimlight": "Dimmable light",
    "dimlivinglight": "Dimmable living room light",
    "light": "Light",
    "smartlight": "Light",
    "electric": "Outlet",
    "outlet": "Outlet",
    "temper": "Thermostats",
    "thermostat": "Thermostats",
    "gas": "Gas Valve",
    "fan": "Ventilation",
    "ventil": "Ventilation",
    "mode": "Away Mode",
    "doorlock": "Door Lock",
    "energy": "Energy",
    "car": "Car",
    "elevator": "Elevator",
}

# 엔티티 표시명 단순화 — v1.4.3.
# Per-entity name simplification rules used by iparkapp.py's _initial_device.
# Single-room types: device_room is always "1" (e.g. living-room lights, the
# household-wide energy meters), so prepending it to the entity name is noise.
SINGLE_ROOM_TYPES: set[str] = {"livinglight", "energy", "smartlight"}
# Single-channel types: sub_id is always "1" (or duplicates device_room), so
# the trailing index is noise too.
SINGLE_CHANNEL_TYPES: set[str] = {"doorlock", "gas", "fan", "ventil"}

# 친근한 에너지 라벨 — Friendly per-sub_id labels for BESTIN Energy entities.
# The raw sub_ids ("avg_elec", "mine_gas", "hwater" ...) come straight from
# the iparkapp REST payload and are cryptic in HA. Two axes: "mine_*" is the
# household reading, "avg_*" is the complex-wide neighbor average.
#
# v1.4.11 — 라벨을 '항목 우선' 형태로 바꿉니다. HA 디바이스 카드는 엔티티를
# 이름순으로 정렬하므로, 이전의 "Neighbor avg ..." 접두사 방식은 우리 집
# 사용량 5개와 이웃 평균 5개가 목록 양쪽 끝으로 갈라져 비교가 어려웠습니다.
# 항목명을 앞에 두면 ("Gas" / "Gas (neighbor avg)") 정렬만으로 두 값이 항상
# 나란히 붙습니다.
#
# v1.4.11 — commodity-first labels. HA sorts a device card's entities by
# name, so the old "Neighbor avg <x>" prefix scattered the five household
# readings and the five neighbor averages to opposite ends of the list, which
# is exactly the pair you want to read side by side. Leading with the
# commodity ("Gas" / "Gas (neighbor avg)") makes each pair sort adjacently.
#
# 'heat_supply' 는 v1.4.11 에서 제거되었습니다. unit_cnt 를 초과해 응답되던
# 이 값은 의미가 확인된 적이 없고 (지역난방 공급 온도로 추정만 했습니다),
# 실사용 기기에서 63 °C 에 고정된 채 전혀 변하지 않는 것이 확인되었습니다.
# 'heat_supply' was removed in v1.4.11. It was only ever a guess at what the
# wallpad reports past ``status_map.unit_cnt`` (a district-heating supply
# temperature was the working hypothesis), and on real hardware it sits
# pinned at a constant 63 °C — a fixed number dressed up as a sensor.
ENERGY_FRIENDLY_LABELS: dict[str, str] = {
    "mine_elec":   "Electricity",
    "avg_elec":    "Electricity (neighbor avg)",
    "mine_gas":    "Gas",
    "avg_gas":     "Gas (neighbor avg)",
    "mine_heat":   "Heating",
    "avg_heat":    "Heating (neighbor avg)",
    # 'Cold water' — 'Water' 로만 두면 'Hot water' 와 짝이 맞지 않아 어느 쪽이
    # 어느 계량기인지 한눈에 들어오지 않습니다.
    # 'Cold water' rather than plain 'Water': paired against 'Hot water', the
    # bare noun reads as a total rather than the other half of the pair.
    "mine_hwater": "Hot water",
    "avg_hwater":  "Hot water (neighbor avg)",
    "mine_water":  "Cold water",
    "avg_water":   "Cold water (neighbor avg)",
}


@dataclass
class DeviceInfo:
    """Represents information about a device."""
    device_type: str
    name: str
    room: str
    state: Any
    device_id: str

@dataclass
class DeviceProfile:
    """Manages device profiles, including callbacks and command handling."""
    enqueue_command: Callable[..., None]
    domain: str
    unique_id: str
    info: DeviceInfo
    callbacks: Set[Callable[..., None]] = field(default_factory=set)

    def add_callback(self, callback: Callable[..., None]) -> None:
        """Adds a callback to the set of callbacks."""
        self.callbacks.add(callback)

    def remove_callback(self, callback: Callable[..., None]) -> None:
        """Removes a callback from the set of callbacks."""
        self.callbacks.discard(callback)
    
    def update_callbacks(self) -> None:
        """Calls all registered callbacks."""
        for callback in self.callbacks:
            assert callable(callback), "Callback should be callable"
            callback()
