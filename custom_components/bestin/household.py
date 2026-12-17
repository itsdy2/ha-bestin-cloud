"""Optional monthly energy meters and vehicle events for Smart Home 2.0."""
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Callable

from homeassistant.const import CONF_URL
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval

from .cloud import V2_USER_AGENT
from .const import (
    BRAND_PREFIX, CAR_FAST_LIMIT, CAR_FAST_POLL_SECONDS, CAR_POLL_FAST,
    CAR_POLL_MODES, CAR_POLL_OFF, CAR_REGULAR_LIMIT, CONF_CAR_POLL,
    DEFAULT_CAR_POLL, DOMAIN, LOGGER, READ_BACKOFF_SECONDS,
    READ_BACKOFF_THRESHOLD, V2_CARS_PATH, V2_CAR_EVENTS,
    V2_ENERGY_COMPLEX_AVG_KINDS, V2_ENERGY_KINDS, V2_ENERGY_PATH,
)


class HouseholdStatus:
    def _init_household(self):
        self.site_energy = 0
        self._energy_started = False
        self.feature_status_failed = set()
        self.read_ever_ok = set()
        self.read_next_try = {}
        self.read_fail_streak = {}
        option = (self.entry.options or {}).get(CONF_CAR_POLL, DEFAULT_CAR_POLL)
        self.car_poll = option if option in CAR_POLL_MODES else CAR_POLL_OFF
        self.car_last_id = None
        self.car_reading = False
        self.car_queue = deque(maxlen=50)
        self.car_loaded = False
        self.car_unknown_modes = set()
        self.car_store = None

    def schedule_household_reads(self):
        if self.site_energy:
            self.tasks.append(async_track_time_change(
                self.hass, self._fetch_v2_energy, minute=10, second=0
            ))
        if self.car_poll == CAR_POLL_FAST:
            self.tasks.append(async_track_time_interval(
                self.hass, self.read_cars_fast, timedelta(seconds=CAR_FAST_POLL_SECONDS)
            ))

    async def read_household_status(self):
        if self.site_energy and not self._energy_started:
            self._energy_started = True
            await self._fetch_v2_energy()
        if self.car_poll != CAR_POLL_FAST or not self.car_loaded:
            await self.fetch_cars()

    async def get_cloud_json(self, path):
        async def read(session):
            headers = {"access-token": session["access-token"], "User-Agent": V2_USER_AGENT}
            async with self.session.get(
                url=session[CONF_URL] + path, headers=headers, timeout=15, allow_redirects=False
            ) as response:
                response.raise_for_status()
                return await response.json(content_type=None)
        return await self._authenticated_read(read)

    def _note_site_read(self, key: str, what: str, ex: Exception | None = None) -> None:
        """Log the first failure and the subsequent recovery."""
        self._note_read_result(key, what, ex is None)
        if ex is None:
            if key in self.feature_status_failed:
                self.feature_status_failed.discard(key)
                LOGGER.info(f"{what}: read recovered")
            return
        msg = f"{what}: {type(ex).__name__}"
        if key in self.feature_status_failed:
            LOGGER.debug(msg)
        else:
            self.feature_status_failed.add(key)
            LOGGER.warning(msg)

    def _note_failure_once(
        self, key: str, msg: str, log: Callable = LOGGER.warning
    ) -> None:
        """복구될 때까지 한 번만 남겨요 (백오프 없이) / Log once until it
        recovers, without the never-answered backoff (for timed reads)."""
        if key in self.feature_status_failed:
            LOGGER.debug(msg)
        else:
            self.feature_status_failed.add(key)
            log(msg)

    def _note_recovered_once(self, key: str, what: str) -> None:
        if key in self.feature_status_failed:
            self.feature_status_failed.discard(key)
            LOGGER.info(f"{what}: read recovered")

    def read_due(self, key: str) -> bool:
        """백오프 중이 아니면 참 / True unless the read is backed off."""
        return time.monotonic() >= self.read_next_try.get(key, 0.0)

    def _note_read_result(self, key: str, feature_name: str, ok: bool) -> None:
        """읽기 결과로 백오프를 정해요 / Update the backoff from a read's result."""
        if ok:
            self.read_ever_ok.add(key)
            self.read_fail_streak.pop(key, None)
            if self.read_next_try.pop(key, None) is not None:
                LOGGER.info(f"{feature_name} ({key}) answered, back to normal reads")
            return
        if key in self.read_ever_ok:
            return
        streak = self.read_fail_streak.get(key, 0) + 1
        self.read_fail_streak[key] = streak
        if streak < READ_BACKOFF_THRESHOLD:
            return
        first = key not in self.read_next_try
        self.read_next_try[key] = time.monotonic() + READ_BACKOFF_SECONDS
        (LOGGER.info if first else LOGGER.debug)(
            f"{feature_name} ({key}) has never answered ({streak} failed reads), "
            f"reading it once every {READ_BACKOFF_SECONDS // 60} min from now on"
        )

    async def _fetch_v2_energy(self, _now=None):
        try:
            rows = await self.get_cloud_json(V2_ENERGY_PATH)
        except Exception as ex:
            self._note_failure_once("energy", f"Could not read energy usage: {type(ex).__name__}")
            return False
        row = rows[0] if isinstance(rows, list) and rows else rows
        if not isinstance(row, dict):
            self._note_failure_once("energy", "Unexpected energy reply")
            return False
        self._note_recovered_once("energy", "Energy usage")
        now = datetime.now()
        try:
            same_month = (
                int(row.get("ENERGY_YEAR")) == now.year
                and int(row.get("ENERGY_MONTH")) == now.month
            )
        except (TypeError, ValueError):
            same_month = False
        if not same_month:
            # 월초라 이번 달 행이 아직 없어요. 지난달 합계를 이번 달처럼 보여
            # 주지 않게 0 으로 둬요. / Start of the month, no row yet: show 0
            # so last month's total doesn't pass for this month's.
            LOGGER.debug(
                "No energy row for this month yet: %s-%s",
                row.get("ENERGY_YEAR"), row.get("ENERGY_MONTH"),
            )
            for kind in V2_ENERGY_KINDS[: self.site_energy]:
                for scope in ("mine", "avg"):
                    self.set_device("energy", 1, f"{scope}_{kind}", 0.0)
            return True
        for n, kind in enumerate(V2_ENERGY_KINDS[: self.site_energy], start=1):
            # 같은 평형 평균은 정수로만 와서 전기만 써요. 나머지는 소수가 있는
            # 단지 평균이에요. / The same-size average comes as whole numbers,
            # so only electricity uses it; the rest use the complex average,
            # which has decimals.
            avg = "ALL_AVG" if kind in V2_ENERGY_COMPLEX_AVG_KINDS else "PYE_AVG"
            for scope, field in (("mine", "ENERGY_USE"), ("avg", avg)):
                value = row.get(f"{field}{n:02d}")
                if isinstance(value, (int, float)):
                    self.set_device("energy", 1, f"{scope}_{kind}", float(value))
        return True

    def _car_unique_id(self) -> str:
        """차량 이벤트 엔티티의 unique_id (initial_device 와 같은 규칙).
        The car event entity's unique_id, by the same rule as initial_device."""
        return f"{BRAND_PREFIX}_car_1-{self.get_short_hash(self.hub_id)}"

    def _car_reads_wanted(self) -> bool:
        """옵션이 끄기가 아니고 엔티티를 비활성화하지 않았으면 참.
        True unless the option is off or the entity is disabled in HA."""
        if self.car_poll == CAR_POLL_OFF:
            return False
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("event", DOMAIN, self._car_unique_id())
        entry = registry.async_get(entity_id) if entity_id else None
        return not (entry and entry.disabled)

    async def read_cars_fast(self, _now=None) -> None:
        """2분 타이머 / The 2-minute timer."""
        await self.fetch_cars()

    async def fetch_cars(self) -> None:
        """차량 입출차 기록을 읽어요 / Read the car entry records.

        공식 앱의 입출차 조회와 같은 목록이에요. 새 기록마다 이벤트를 하나씩,
        오래된 것부터 내요. 차량 번호는 이벤트에만 담고 로그에는 남기지 않아요.
        목록을 못 읽으면 (기능이 없는 단지) 다른 읽기와 같이 백오프해요.
        The same list as the official app's car history. Each new record
        fires one event, oldest first. The plate goes only into the event,
        never into the log. A complex without the feature backs off like
        any other failed read.
        """
        key = "cars"
        if self.car_reading or not self._car_reads_wanted() or not self.read_due(key):
            return
        self.car_reading = True
        try:
            await self._fetch_cars(key)
        finally:
            self.car_reading = False

    async def _fetch_cars(self, key: str) -> None:
        limit = CAR_FAST_LIMIT if self.car_poll == CAR_POLL_FAST else CAR_REGULAR_LIMIT
        try:
            rows = await self.get_cloud_json(f"{V2_CARS_PATH}?skip=0&limit={limit}")
            # 기록이 하나면 목록 대신 객체 하나로 올 수 있어요 (공식 앱도 감싸요).
            # One record can come as a single object, not a list; the official
            # app wraps it too.
            if isinstance(rows, dict) and "id" in rows:
                rows = [rows]
            if not isinstance(rows, list):
                raise ValueError(f"not a list ({type(rows).__name__})")
        except Exception as ex:
            self._note_site_read(key, "Could not read the car entries", ex)
            return
        self._note_site_read(key, "Car entries")
        records = []
        for row in rows:
            try:
                records.append((int(row["id"]), row))
            except (TypeError, ValueError, KeyError):
                LOGGER.debug("Skipping a car record without an id")
        records.sort(key=lambda r: r[0])
        if not self.car_loaded:
            self.car_last_id = await self._car_load_last_id()
            self.car_loaded = True
        # A new installation establishes a baseline without firing old automations.
        baseline = self.car_last_id
        if baseline is None:
            baseline = records[-1][0] if records else 0
        # 엔티티는 가장 최근 기록으로 만들어요. 새 기록이 없어도 다시 시작한
        # 뒤 엔티티가 생겨야 하니까요. 이벤트는 새 기록만 내요.
        # The entity is backed by the newest record, so it exists after a
        # restart even with nothing new; only new records fire events.
        shown = None
        for rid, row in records:
            new = rid > baseline
            baseline = max(baseline, rid)
            record = self._car_record(rid, row)
            if record is None:
                # 다른 단지가 앱 표에 없는 값을 쓰면 알 수 있게 한 번 남겨요.
                # Logged once per value, so a complex using a value missing
                # from the app's table shows up in a report.
                mode = str(row.get("car_mode"))
                if new and mode not in self.car_unknown_modes:
                    self.car_unknown_modes.add(mode)
                    LOGGER.warning(
                        f"Car record {rid} skipped: unknown car_mode {mode!r} "
                        f"(known: {', '.join(V2_CAR_EVENTS)})"
                    )
                continue
            shown = record
            if new:
                LOGGER.debug(f"Car record {rid}: {record['event']}")
                self.car_queue.append(record)
        newest = records[-1][0] if records else 0
        if self.car_last_id is None or newest > self.car_last_id:
            self.car_last_id = newest
            self._car_save_last_id(newest)
        if shown:
            self.set_device("car", 1, None, shown)

    def _car_storage(self):
        if self.car_store is None:
            from homeassistant.helpers.storage import Store

            self.car_store = Store(self.hass, 1, f"{DOMAIN}.cars.{self.entry.entry_id}")
        return self.car_store

    async def _car_load_last_id(self) -> int | None:
        """저장한 마지막 기록 id / The last record id saved, None the first time."""
        try:
            data = await self._car_storage().async_load()
        except Exception as ex:  # noqa: BLE001
            LOGGER.warning(
                f"Could not load the saved car record id, so recent car entries "
                f"may show again: {type(ex).__name__}"
            )
            return None
        value = data.get("last_id") if isinstance(data, dict) else None
        return value if isinstance(value, int) else None

    def _car_save_last_id(self, last_id: int) -> None:
        self._car_storage().async_delay_save(lambda: {"last_id": last_id}, 5)

    @staticmethod
    def _car_record(rid: int, row: dict) -> dict | None:
        """기록 한 줄을 이벤트 내용으로 / One record as event data (None if unknown)."""
        event = V2_CAR_EVENTS.get(str(row.get("car_mode")))
        if event is None:
            return None
        return {
            "id": rid,
            "event": event,
            "plate": row.get("car_num"),
            "location": row.get("park_loca"),
            "time": row.get("created_at"),
        }
