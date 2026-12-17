"""Collect credentials. Either path yields a numeric member and refresh token.

ID/PW path: a login id and password are exchanged via UNI0001. The app-global
AES key/IV are built in as defaults, with optional override fields for the rare
case the app rotates them. The password is used once and never stored; the
login id and any overridden key/IV are kept only to let a later reauth repeat
the login without re-entry.

Token path: an existing numeric member number and refresh token are used
directly, with no network call during the flow.
"""

import json

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorType

from .cloud import CloudError, CloudTransport, LoginRequired
from .codec import valid_pin
from .coordinator import DOMAIN
from .login import DEFAULT_IV, DEFAULT_KEY, login, new_uuid

PROTECTED = TextSelector({"type": TextSelectorType.PASSWORD})
AUTH = {
    vol.Optional("login_id"): PROTECTED,
    vol.Optional("password"): PROTECTED,
    vol.Optional("aes_key"): PROTECTED,
    vol.Optional("aes_iv"): PROTECTED,
    vol.Optional("member"): PROTECTED,
    vol.Optional("refresh"): PROTECTED,
    vol.Optional("session"): PROTECTED,
    vol.Optional("division"): PROTECTED,
    vol.Optional("push"): PROTECTED,
    vol.Optional("device_info"): PROTECTED,
}
SETTINGS = {
    vol.Optional("light_id"): str,
    vol.Optional("heat_id"): str,
    vol.Optional("mqtt_topic"): PROTECTED,
}


ID_PW_ONLY = ("login_id", "aes_key", "aes_iv")
# Byte-exact fields: trimming would corrupt a password or a 16-byte key/IV.
NO_STRIP = ("password", "aes_key", "aes_iv")


def clean(values):
    data = {}
    for key, value in values.items():
        if not isinstance(value, str):
            continue
        value = value if key in NO_STRIP else value.strip()
        if value != "":
            data[key] = value
    if data.get("password"):
        # ID/PW path: the numeric member number comes from the login response.
        if not data.get("login_id"):
            raise ValueError
        # Key/IV are optional (built-in defaults used when omitted); if given,
        # each must be exactly 16 bytes, byte-exact (not trimmed).
        if any(
            len(data[k].encode("utf-8")) != 16
            for k in ("aes_key", "aes_iv")
            if k in data
        ):
            raise ValueError
    else:
        # Token path: a numeric member number and refresh token are required.
        # Reject ID/PW-only fields so a stray value cannot clobber stored secrets.
        if any(k in data for k in ID_PW_ONLY):
            raise ValueError
        member = data.get("member", "")
        if not (member.isascii() and member.isdigit()) or not data.get("refresh"):
            raise ValueError
    for kind, field in (("light", "light_id"), ("thermostat", "heat_id")):
        if field in data and not valid_pin(kind, data[field]):
            raise ValueError
    if "device_info" in data:
        obj = json.loads(data["device_info"])
        if not isinstance(obj, dict):
            raise ValueError
        json.dumps(obj, allow_nan=False)
        data["device_info"] = obj
    topic = data.get("mqtt_topic", "")
    if any(c in topic for c in ("+", "#", "\x00")) or len(topic.encode()) > 1024:
        raise ValueError
    return data


class BestinFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        return await self._form("user", user_input)

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        return await self._form("reauth_confirm", user_input)

    async def _resolve(self, data, entry):
        """Exchange a password for a member and refresh token via UNI0001."""
        if not data.get("password"):
            return data
        device_uuid = (entry.data.get("uuid") if entry else None) or new_uuid()
        transport = CloudTransport(async_get_clientsession(self.hass))
        creds = await login(
            transport,
            data["login_id"],
            data["password"],
            device_uuid,
            data.get("aes_key", DEFAULT_KEY),
            data.get("aes_iv", DEFAULT_IV),
        )
        data.pop("password", None)
        data["uuid"] = device_uuid
        data["member"] = creds["member"]
        data["refresh"] = creds["refresh"]
        data["session"] = creds["session"]
        return data

    async def _form(self, step, values):
        errors = {}
        reauth = step == "reauth_confirm"
        entry = self._get_reauth_entry() if reauth else None
        if values is not None:
            merged = dict(values)
            # Only reuse stored ID/PW secrets when re-logging in with a password.
            if reauth and merged.get("password"):
                for key in ID_PW_ONLY:
                    if not merged.get(key) and key in entry.data:
                        merged[key] = entry.data[key]
            try:
                data = clean(merged)
            except (ValueError, RecursionError):
                errors["base"] = "invalid_input"
            else:
                try:
                    data = await self._resolve(data, entry)
                except LoginRequired:
                    errors["base"] = "invalid_auth"
                except CloudError:
                    errors["base"] = "cannot_connect"
                else:
                    if reauth and entry.data.get("member") != data.get("member"):
                        return self.async_abort(reason="wrong_account")
                    if not reauth:
                        return self.async_create_entry(title="Bestin Cloud", data=data)
                    # Do not pair a new refresh token with a stale session.
                    return self.async_update_reload_and_abort(
                        entry, data={**entry.data, "session": "", **data}
                    )
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(AUTH if reauth else AUTH | SETTINGS),
            errors=errors,
        )
