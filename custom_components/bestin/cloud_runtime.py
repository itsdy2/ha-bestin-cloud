"""Coordinate Smart Home 2.0 reads and session rotation without replaying writes."""
import asyncio
import re
from datetime import datetime, timedelta
from time import monotonic

import aiohttp
from homeassistant.const import ATTR_STATE
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import CONF_SESSION, LOGGER

DASHBOARD_FEATURES = frozenset({
    "light", "livinglight", "smartlight", "dimming_light", "dimming_livinglight", "thermostat", "temper", "ventil"
})


class CloudRuntime:
    def _init_runtime(self):
        self._status_lock = asyncio.Lock()
        self._session_refresh_task = None
        self._session_recovery_failed = False
        self._reauth_started = False
        self._last_status_request = float("-inf")
        self._pending_light_status = {}
        self._next_light_read = float("-inf")
        self._stopping = False
        self._dashboard_reads = None
        self._full_pending = False

    async def refresh_lights(self, device_ids):
        """Read each requested Smart Home 2.0 lighting group once, without using dashboard cache."""
        if self._stopping or self.version[11:12] != "2" or not device_ids:
            return False
        groups = {}
        for device_id in device_ids:
            match = re.fullmatch(r"bestin_(livinglight|light|smartlight|dimlight|dimlivinglight)_([0-9]+)_([0-9]+)", device_id)
            if not match:
                return False
            feature, room, unit = match.groups()
            feature = {"dimlight": "dimming_light", "dimlivinglight": "dimming_livinglight"}.get(feature, feature)
            groups.setdefault((feature, int(room)), set()).add(unit)
        # Reject duplicate taps explicitly. Never report a skipped read as successful.
        if self._status_lock.locked() or monotonic() < self._next_light_read:
            return False
        async with self._status_lock:
            self._next_light_read = monotonic() + 10
            if self._stopping:
                return False
            results = await asyncio.gather(*(self.fetch_feature_status(*key) for key in groups))
            for units, states in zip(groups.values(), results):
                if not states:
                    return False
                for unit in units:
                    value = states.get(unit)
                    if isinstance(value, dict):
                        if type(value.get(ATTR_STATE)) is not bool:
                            return False
                    elif value not in ("on", "off"):
                        return False
            return True

    def _missing_light_groups(self):
        """Recheck zero-count groups only if this entry previously had those lights."""
        missing = {f.get("name") for f in self.features_list if isinstance(f, dict)
                   and f.get("quantity") in (0, "0") and f.get("name") in ("light", "livinglight", "smartlight")}
        if not missing:
            return False
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)
        return any(
            (item.unique_id or "").startswith(tuple(f"bestin_{kind}_" for kind in missing))
            for item in er.async_entries_for_config_entry(registry, self.entry.entry_id)
        )

    async def refresh_dashboard_status(self):
        if self.version[11:12] == "2" and self.features_list:
            await self._refresh_v2_status(dashboard=True)

    async def _refresh_v2_status(self, *, dashboard=False, scheduled=False, push=False):
        if self._stopping:
            return
        if dashboard:
            if self._full_pending or self._status_lock.locked() or monotonic() - self._last_status_request < 300:
                return
        elif self._status_lock.locked():
            if self._dashboard_reads is None or self._full_pending:
                return
            self._full_pending = True
        completed = self._dashboard_reads
        try:
            async with self._status_lock:
                if self._stopping:
                    return
                self._last_status_request = monotonic()
                if scheduled:
                    self._session_recovery_failed = False
                    self.last_update_time = datetime.now()
                if dashboard:
                    self._dashboard_reads = set()
                    try:
                        await self.process_features([
                            f for f in self.features_list
                            if isinstance(f, dict) and f.get("name") in DASHBOARD_FEATURES
                        ])
                    finally:
                        self._dashboard_reads = None
                    return
                if scheduled and self._missing_light_groups():
                    # Reuse the scheduled cycle, preserving healthy groups if discovery fails.
                    try:
                        response = await self.get_cloud_json("/v2/api/features/apply")
                        if isinstance(response, dict) and response.get("result") == "ok":
                            recovered = {f["name"]: f for f in response.get("features") or []
                                         if isinstance(f, dict) and f.get("name") in ("light", "livinglight", "smartlight")
                                         and str(f.get("quantity")).isdigit() and 0 < int(f["quantity"]) <= 100}
                            self.features_list = [
                                recovered.get(f["name"], f) if f.get("quantity") in (0, "0") else f
                                for f in self.features_list
                            ]
                    except Exception as exc:
                        LOGGER.warning("BESTIN light discovery retry failed (%s)", type(exc).__name__)
                if self.features_list:
                    features = [f for f in self.features_list if not completed or f["name"] not in completed]
                    ok = await self.process_features(features) if features else bool(completed)
                else:
                    ok = await self.fetch_feature_list()
                self.health.record_poll(bool(ok))
                if not push:
                    await self.read_household_status()
        finally:
            if not dashboard:
                self._full_pending = False

    async def _run_session_refresh(self):
        try:
            await self._v2_refresh_session()
        except ConfigEntryAuthFailed:
            if not self._reauth_started:
                self.entry.async_start_reauth(self.hass)
                self._reauth_started = True
        except ConfigEntryNotReady:
            LOGGER.warning("IPARK cloud session refresh failed")
        else:
            self._session_recovery_failed = False
            self._reauth_started = False
            return True
        self._session_recovery_failed = True
        return False

    async def _refresh_running_session(self):
        if self._stopping or self._reauth_started:
            return False
        if self._session_refresh_task is None or self._session_refresh_task.done():
            self._session_refresh_task = asyncio.create_task(self._run_session_refresh())
        return await asyncio.shield(self._session_refresh_task)

    async def _scheduled_v2_session_refresh(self, _now):
        if datetime.now() - self.last_sess_refresh >= timedelta(minutes=1):
            await self._refresh_running_session()

    async def _authenticated_read(self, read):
        """A single retry for an expired session. Concurrent 401s share one login."""
        session = self.entry.data[CONF_SESSION]
        last_refresh = self.last_sess_refresh
        try:
            return await read(session)
        except aiohttp.ClientResponseError as exc:
            if exc.status != 401:
                raise
        if self._stopping or self._session_recovery_failed or self._reauth_started:
            return None
        if last_refresh == self.last_sess_refresh and session is self.entry.data[CONF_SESSION]:
            if not await self._refresh_running_session():
                return None
        if self._stopping:
            return None
        session = self.entry.data[CONF_SESSION]
        try:
            return await read(session)
        except aiohttp.ClientResponseError as exc:
            if exc.status == 401 and session is self.entry.data[CONF_SESSION]:
                self._session_recovery_failed = True
            raise

    async def _confirm_light_status(self, device_type: str, room_id: int, unit: str, state: str):
        """Share a status read between commands using the same room endpoint."""
        key = (device_type, room_id)
        while not self._stopping:
            pending = self._pending_light_status.get(key)
            if pending is None:
                expected = {}
                task = asyncio.create_task(self._read_light_status(key, expected))
                self._pending_light_status[key] = (task, expected)
            else:
                task, expected = pending

            if expected is None:
                # Commands arriving during the final read get their own confirmation.
                await asyncio.shield(task)
                continue

            expected[unit] = state
            await asyncio.shield(task)
            return

    async def _read_light_status(self, key: tuple[str, int], expected: dict[str, str]):
        try:
            await asyncio.sleep(0.25)
            states = await self.fetch_feature_status(*key) or {}
            for unit, desired in expected.items():
                reported = states.get(unit)
                if isinstance(reported, dict):
                    reported = reported.get(ATTR_STATE)
                opposite = "off" if desired == "on" else "on"
                if reported in (opposite, opposite == "on"):
                    await asyncio.sleep(1)
                    task, _ = self._pending_light_status[key]
                    self._pending_light_status[key] = (task, None)
                    await self.fetch_feature_status(*key)
                    break
        finally:
            self._pending_light_status.pop(key, None)
