"""Async form transport and two-layer session renewal. No request logging."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import aiohttp

from .codec import text

BASE = "https://home-second-server.hdc-smart.com/hdc-unite/"
WRITE_CODES = {"UNI2004", "UNI2201"}
CODES = {
    "UNI0001",
    "UNI0019",
    "UNI1004",
    "UNI0015",
    "UNI0031",
    "UNI1208",
    "UNI2002",
    "UNI2003",
    *WRITE_CODES,
    "UNI2007",
    "UNI3301",
}


# Some request types omit one or both credential layers in the observed schema.
HEADER_FIELDS = {
    "UNI0001": ("info_text",),
    "UNI0031": ("info_text",),
    "UNI1004": ("info_text", "authorization", "uniteDiv"),
    "UNI2002": ("info_text", "authorization", "access_token"),
}


class CloudError(Exception):
    """Sanitized upstream failure."""


class LoginRequired(CloudError):
    """Session rejected by the service."""


def unpack(status, data, code=None):
    if status in (401, 403):
        raise LoginRequired
    if status != 200 or not isinstance(data, dict):
        raise CloudError
    header, body = data.get("header"), data.get("body")
    if not isinstance(header, dict):
        raise CloudError
    # A rejected login or refresh is an auth failure, not a transport error,
    # even when the body is null. Other codes keep the generic CloudError path.
    if code in ("UNI0001", "UNI0019") and (
        header.get("result") is False
        or header.get("error_code") not in (None, "", 0, "0")
        or (isinstance(body, dict) and body.get("isSuccess") is False)
    ):
        raise LoginRequired
    if not isinstance(body, dict):
        raise CloudError
    if header.get("result") is not True or header.get("error_code") not in (
        None,
        "",
        0,
        "0",
    ):
        raise CloudError
    if body.get("isSuccess", True) is not True:
        raise CloudError
    return body


class CloudTransport:
    def __init__(self, session):
        self.session = session
        self._lock = asyncio.Lock()

    async def post(self, code, auth, body):
        if code not in CODES:
            raise CloudError
        if code in HEADER_FIELDS:
            auth = {key: auth[key] for key in HEADER_FIELDS[code] if key in auth}
        header = {
            **auth,
            "trcode": code,
            "appType": "bstin",
            "appVendor": "bestin",
            "result": True,
            "error_code": "",
            "error_text": "",
            "login_session_id": "",
            "message_version": "",
            "pageId": "",
        }
        message = json.dumps({"header": header, "body": body}, allow_nan=False)
        async with self._lock:
            try:
                async with self.session.post(
                    BASE + code + ".json",
                    data={"message": message},
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as response:
                    if response.status != 200:
                        return unpack(response.status, None)
                    data = await response.json(content_type=None)
            except (
                aiohttp.ClientError,
                TimeoutError,
                ValueError,
                UnicodeError,
                RecursionError,
            ):
                raise CloudError from None
        return unpack(200, data, code)


def expiry(value):
    """Interpret known epoch and Seoul date formats, else use the session TTL."""
    raw = str(value)
    if raw.isascii() and raw.isdigit():
        if len(raw) in (10, 13):
            return int(raw) / (1000 if len(raw) == 13 else 1)
        if len(raw) == 14:
            try:
                return (
                    datetime.strptime(raw, "%Y%m%d%H%M%S")
                    .replace(tzinfo=timezone(timedelta(hours=9)))
                    .timestamp()
                )
            except ValueError:
                pass
    return None


class AuthProvider:
    def __init__(self, transport, config, save):
        self.transport = transport
        self.save = save
        self.config = dict(config)
        self._lock = asyncio.Lock()
        self._until = 0
        self._access = ""
        self.site = ""
        self.identifier = ""
        self.elevator_enabled = False
        self.energy_count = 0

    def _header(self):
        member = self.config["member"]
        return {
            "tknVal": self.config.get("session", ""),
            "refreshTknVal": self.config["refresh"],
            "uniteDiv": self.config.get("division", ""),
            "access_token": self._access,
            "authorization": f"bestin_{member}_PHONE",
            "info_text": f"{self.site}/{self.identifier}" if self.site else "",
        }

    async def ensure(self):
        async with self._lock:
            if time.monotonic() < self._until:
                return
            member = self.config["member"]
            self.elevator_enabled = False
            self.energy_count = 0
            self._access = ""
            jwt = await self.transport.post("UNI0019", self._header(), {})
            if (
                jwt.get("useYn") == "N"
                or str(jwt.get("mbrId", member)) != member
                or not text(jwt.get("tknVal"))
            ):
                raise LoginRequired
            # Persist rotation before the second call, even if it times out.
            self.config.update(
                session=jwt["tknVal"],
                refresh=text(jwt.get("refreshTknVal")) or self.config["refresh"],
            )
            self.save(self.config["session"], self.config["refresh"])
            result = await self.transport.post(
                "UNI1004",
                self._header(),
                {
                    "mbrId": member,
                    "vendor": "bestin",
                    "pushToken": self.config.get("push", ""),
                    "deviceInfo": self.config.get("device_info", {}),
                },
            )
            if (
                not text(result.get("accessToken"))
                or str(result.get("mbrId", member)) != member
            ):
                raise LoginRequired
            site, identifier = (
                text(result.get("siteCode")),
                text(result.get("identifier")),
            )
            if (
                not site
                or not identifier
                or (self.site and (self.site, self.identifier) != (site, identifier))
            ):
                raise LoginRequired
            try:
                ttl = int(str(result.get("expiredMin"))) * 60
            except ValueError:
                # Missing or malformed duration. Explicit expiry still takes priority.
                ttl = 3600
            ttl = min(ttl, 3600)
            for field in ("tknAvalDtime", "refreshTknAvalDtime"):
                deadline = expiry(jwt.get(field))
                if deadline is not None:
                    ttl = min(ttl, deadline - time.time())
            if ttl <= 0:
                raise LoginRequired
            count = str(result.get("siteEnergyCnt"))
            self.energy_count = int(count) if count in ("3", "5", "6") else 0
            features = result.get("funcList")
            self.elevator_enabled = (
                isinstance(features, list)
                and len(features) == 1
                and isinstance(features[0], dict)
                and features[0].get("elevator_notuse") is False
            )
            self.site, self.identifier = site, identifier
            self._access = result["accessToken"]
            self._until = time.monotonic() + ttl - min(90, ttl / 3)

    async def call(self, code, body=None):
        await self.ensure()
        if code == "UNI3301" and not self.energy_count:
            raise CloudError
        # Recheck permission after renewal, even for a previously enabled button.
        if code == "UNI2201" and (
            not self.elevator_enabled
            or body not in ({"dirType": "up"}, {"dirType": "down"})
        ):
            raise CloudError
        try:
            return await self.transport.post(code, self._header(), body or {})
        except LoginRequired:
            self._until = 0
            # Never replay a write, even on apparent authentication failure.
            if code in WRITE_CODES:
                raise
        await self.ensure()
        if code == "UNI3301" and not self.energy_count:
            raise CloudError
        return await self.transport.post(code, self._header(), body or {})

    async def profile(self):
        member = {"mbrId": self.config["member"]}
        await self.call("UNI0015", member)
        await self.call("UNI0031", member)
