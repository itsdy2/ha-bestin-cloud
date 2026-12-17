"""Config flow to configure BESTIN."""

from __future__ import annotations
from typing import Any

import asyncio
import hashlib
import voluptuous as vol

from homeassistant.core import callback
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlow,
    SOURCE_IMPORT,
)
from homeassistant.const import (
    CONF_IP_ADDRESS,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_UUID,
    CONF_HOST,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    __version__ as HA_VERSION,
)
import homeassistant.helpers.config_validation as cv
from homeassistant.loader import async_get_integration

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    selector,
)
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .cloud import CloudAPI, CloudError, validate_session
from .v2_account import login_account, v2_account_base_url
from .cloud_flow import CloudRegistrationFlow
from .hub import BestinHub
from .const import (
    DOMAIN,
    LOGGER,
    CONF_VERSION,
    CONF_VERSION_1,
    CONF_VERSION_2,
    CONF_SESSION,
    CONF_CAR_POLL, CAR_POLL_MODES, DEFAULT_CAR_POLL,
    CONF_V2_ACCOUNT_URL, CONF_V2_ACCOUNT_ID, CONF_V2_ACCOUNT_PASSWORD,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_MAX_SEND_RETRY,
    DEFAULT_PACKET_VIEWER,
)
from .iparkapp import fetch_directory
from .report import (
    build_issue_url,
    collect_secrets,
    error_text,
    flow_error_blocks,
    issue_title,
    scrub_text,
)
from .iparkapp_const import (
    CONF_IPARKAPP_PASSWORD,
    CONF_IPARKAPP_SITE,
    CONF_IPARKAPP_USERNAME,
    DEFAULT_POLL_INTERVAL,
    LOGIN_DATA_PATH,
    LOGIN_LANDING_PATH,
    ROOM_PROBE_RANGE,
    USER_AGENT,
    room_temp_sensor_key,
)


# 번역 문자열에는 URL 을 넣을 수 없어 (hassfest) 자리 표시자로 넘깁니다.
# hassfest does not allow URLs in translation strings, so they go in as placeholders.
_GUIDE_BASE = "https://github.com/itsdy2/ha-bestin-cloud/blob/main/guide"
CENTER_GUIDE_URL = f"{_GUIDE_BASE}/center.md"
DUTY_CYCLE_GUIDE_URL = (
    f"{_GUIDE_BASE}/iparkapp.md#슬로우-듀티-사이클-제어--slow-duty-cycle-control"
)

class ConfigFlow(CloudRegistrationFlow, ConfigFlow, domain=DOMAIN):
    """Handle a config flow for BESTIN."""

    VERSION = 1
    MINOR_VERSION = 2
    data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow for this handler."""
        return OptionsFlowHandler(entry)
    
    @staticmethod
    def int_between(min_int, max_int):
        """Return an integer between 'min_int' and 'max_int'."""
        return vol.All(vol.Coerce(int), vol.Range(min=min_int, max=max_int))

    async def _error_placeholders(
        self, step: str, exc: BaseException, user_input: dict[str, Any] | None
    ) -> dict[str, str]:
        """예상하지 못한 오류를 화면에 보이고 신고 링크를 만듭니다.

        아직 항목이 없어 진단을 내려받을 수 없는 단계입니다. 그래서 실제 오류와
        BESTIN 코드의 traceback 을 담은 GitHub 링크를 양식에 보여줍니다.

        Show an unexpected error on the form with a report link. No entry exists
        yet, so diagnostics can't be downloaded; the link carries the real error
        and the BESTIN frames of the traceback instead.
        """
        LOGGER.exception("설정 오류 / Setup step '%s' failed", step)
        secrets = collect_secrets({"input": user_input or {}, "site": self.data})
        try:
            version = str((await async_get_integration(self.hass, DOMAIN)).version)
        except Exception:  # noqa: BLE001
            version = None
        title = issue_title(f"setup:{step}", version, error_text(exc))
        url, _body = build_issue_url(
            scrub_text(title, secrets),
            "",
            flow_error_blocks(step, exc, version, HA_VERSION, secrets),
            attach_note=False,
        )
        return {
            "err": scrub_text(error_text(exc), secrets)[:300],
            "report": (
                "\n\n**[GitHub 에 문제 신고 / Report this on GitHub]("
                + url
                + ")** (내용은 GitHub 에서 확인 후 제출 / review it on GitHub before submitting)"
            ),
        }

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["local", "center", "iparkapp"],
        )

    async def async_step_local(
        self, 
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle local communication setup."""
        errors = {}
        placeholders = {"err": "", "report": ""}

        if user_input is not None:
            host = user_input[CONF_HOST]
            port = user_input[CONF_PORT]
            hub = None
            connected = False

            try:
                hub = BestinHub(self.hass, entry=None)
                connected = await asyncio.wait_for(hub.connect(host, port), timeout=5)
            except asyncio.TimeoutError as ex:
                LOGGER.error(f"Connection to {host}:{port} failed due to timeout: {ex}")
                errors["base"] = "connect_failed"
            except Exception as ex:  # noqa: BLE001 / show the real error (issue #4)
                errors["base"] = "unknown_detail"
                placeholders = await self._error_placeholders("local", ex, user_input)
            finally:
                # 연결 확인용 소켓은 닫습니다. 항목이 설정되면 새로 엽니다.
                # Close the probe connection; setup opens its own.
                if hub is not None and hub.connection is not None:
                    try:
                        await hub.connection.close()
                    except Exception:  # noqa: BLE001
                        pass

            if not errors and not connected:
                errors["base"] = "connect_failed"
            if not errors:
                await self.async_set_unique_id(user_input[CONF_HOST])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=user_input[CONF_HOST], data=user_input)

        return self.async_show_form(
            step_id="local",
            data_schema=vol.Schema({
                vol.Required(CONF_HOST): cv.string,
                vol.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
            }),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _v1_server_login(self, user_input, session) -> Any:
        """Login to the I'Park Smart Home server (v1) and retrieve session cookies."""
        url = f"http://{user_input[CONF_IP_ADDRESS]}/webapp/data/getLoginWebApp.php"
        params = {
            "login_ide": user_input[CONF_USERNAME],
            "login_pwd": user_input[CONF_PASSWORD],
        }

        try:
            async with session.get(url=url, params=params, timeout=5) as response:
                resp = await response.json(content_type="text/html")

                if response.status == 200 and "_fair" not in resp["ret"]:
                    cookies = response.cookies
                    new_cookie = {
                        "PHPSESSID": cookies.get("PHPSESSID").value if cookies.get("PHPSESSID") else None,
                        "user_id": cookies.get("user_id").value if cookies.get("user_id") else None,
                        "user_name": cookies.get("user_name").value if cookies.get("user_name") else None,
                    }
                    LOGGER.info(f"V1 login successful. Response: {resp}, Cookies: {new_cookie}")
                    return new_cookie, None
                elif "_fair" in resp["ret"]:
                    LOGGER.error(f"V1 login failed (200): Invalid credentials. {resp['msg']}")
                    return None, ("login_failed", resp["msg"])
                else:
                    LOGGER.error(f"V1 login failed. Status: {response.status}")
                    return None, ("network_error", None)

        except Exception as ex:
            LOGGER.error(f"V1 Login exception: {type(ex).__name__}. Details: {ex}")
            return None, ("unknown_detail", ex)

    async def _v2_server_login(self, user_input, session) -> Any:
        """Login to the I'Park Smart Home server (v2) and retrieve session cookies."""
        try:
            return await CloudAPI(session, user_input[CONF_UUID]).login(), None
        except CloudError as exc:
            return None, ("cloud_" + str(exc), None)

    async def _login_error_placeholders(
        self, step: str, detail: Any, user_input: dict[str, Any]
    ) -> dict[str, str]:
        """로그인 오류 내용을 양식용 값으로 / Login error detail for the form.

        v1.4.22 까지 v2 는 ``detail["msg"]`` 를 바로 읽어서, 네트워크 오류
        (detail 이 None) 때 TypeError 로 '알 수 없는 오류' 가 났습니다.
        Through v1.4.22 v2 read ``detail["msg"]`` directly, so a network error
        (detail None) crashed with TypeError and showed "unknown error".
        """
        if isinstance(detail, BaseException):
            return await self._error_placeholders(step, detail, user_input)
        if isinstance(detail, dict):
            detail = detail.get("msg", detail)
        return {"err": "" if detail is None else str(detail), "report": ""}

    async def async_step_center(
        self, 
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle user selection for center version."""
        errors = {}

        if user_input is not None:
            if user_input[CONF_VERSION] == CONF_VERSION_1:
                return await self.async_step_center_v1()
            return await self.async_step_cloud_method()

        return self.async_show_form(
            step_id="center",
            data_schema=vol.Schema({
                "version": selector({
                    "select": {
                        "options": [CONF_VERSION_1, CONF_VERSION_2],
                        "mode": "dropdown",
                    }
                })
            }),
            errors=errors,
            description_placeholders={"center_guide_url": CENTER_GUIDE_URL},
        )

    async def async_step_cloud_method(self) -> ConfigFlowResult:
        """Offer wallpad registration, existing UUID or account sign-in."""
        return self.async_show_menu(
            step_id="cloud_method", menu_options=["cloud_register", "center_v2", "cloud_account"],
        )

    async def async_step_cloud_account(self, user_input=None):
        """Sign in using the complex server and the Smart Home 2.0 account."""
        entry = getattr(self, "_cloud_reauth_entry", None)
        errors = {}
        fields = {}
        sites = {}
        if not entry:
            if not hasattr(self, "_account_sites"):
                try:
                    self._account_sites = await self._cloud_api().complexes()
                except CloudError:
                    self._account_sites = []
            sites = {str(row["code"]): row for row in self._account_sites if row.get("url")}
            if sites:
                fields[vol.Required("site")] = vol.In({
                    key: f"{row.get('location', '')} {row['name']}".strip()
                    for key, row in sites.items()
                })
            else:
                fields[vol.Required("server")] = cv.string
            fields[vol.Required(CONF_USERNAME)] = cv.string
        fields[vol.Required(CONF_PASSWORD)] = selector({"text": {"type": "password"}})
        if user_input is not None:
            if entry:
                url = entry.data[CONF_V2_ACCOUNT_URL]
                username = entry.data[CONF_V2_ACCOUNT_ID]
            else:
                url = sites[user_input["site"]]["url"] if sites else user_input["server"]
                username = user_input[CONF_USERNAME].strip()
            url = v2_account_base_url(url)
            data = {
                CONF_V2_ACCOUNT_URL: url, CONF_V2_ACCOUNT_ID: username,
                CONF_V2_ACCOUNT_PASSWORD: user_input[CONF_PASSWORD].strip(),
            }
            try:
                validate_session({"url": url, "access-token": "validation"})
                data[CONF_SESSION] = await login_account(async_get_clientsession(self.hass), data)
            except CloudError as exc:
                errors["base"] = "account_auth_failed" if str(exc) == "auth_failed" else "cloud_" + str(exc)
            else:
                if entry:
                    return self.async_update_reload_and_abort(entry, data_updates=data)
                digest = hashlib.sha256(f"{url}|{username}".encode()).hexdigest()
                await self.async_set_unique_id(f"v2account-{digest}")
                self._abort_if_unique_id_configured()
                title = data[CONF_SESSION].get("site_name") or "Smart Home 2.0"
                return self.async_create_entry(title=title, data=data)
        return self.async_show_form(step_id="cloud_account", data_schema=vol.Schema(fields), errors=errors)

    async def async_step_center_v1(
        self, 
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the center version 1."""
        errors = {}
        description_placeholders = {"err": "", "report": ""}

        if user_input is not None:
            session = async_create_clientsession(self.hass)

            response, error_message = await self._v1_server_login(user_input, session)

            if error_message:
                errors["base"] = error_message[0]
                description_placeholders = await self._login_error_placeholders(
                    "center_v1", error_message[1], user_input
                )
            else:
                user_input[CONF_SESSION] = response
                await self.async_set_unique_id(user_input[CONF_USERNAME])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=user_input[CONF_USERNAME], data=user_input)

        data_schema = vol.Schema({
            vol.Required(CONF_IP_ADDRESS): cv.string,
            vol.Required(CONF_USERNAME): cv.string,
            vol.Required(CONF_PASSWORD): cv.string,
        })

        return self.async_show_form(
            step_id="center_v1",
            data_schema=data_schema,
            errors=errors,
            description_placeholders=description_placeholders
        )

    async def async_step_center_v2(
        self,
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the center version 2."""
        errors = {}
        description_placeholders = {"err": "", "report": ""}

        if user_input is not None:
            session = async_get_clientsession(self.hass)
            response, error_message = await self._v2_server_login(user_input, session)

            if error_message:
                errors["base"] = error_message[0]
                description_placeholders = await self._login_error_placeholders(
                    "center_v2", error_message[1], user_input
                )
            else:
                user_input[CONF_SESSION] = response
                await self.async_set_unique_id(user_input[CONF_UUID])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=user_input[CONF_UUID], data=user_input)

        data_schema = vol.Schema({
            vol.Required("elevator_number", default=1): ConfigFlow.int_between(1, 4),
            vol.Optional(CONF_IP_ADDRESS): cv.string,
            vol.Required(CONF_UUID): cv.string,
        })

        return self.async_show_form(
            step_id="center_v2",
            data_schema=data_schema,
            errors=errors,
            description_placeholders=description_placeholders
        )


    # ------------------------------------------------------------------
    # iPark 스마트홈 앱 — new gateway type config flow
    # iPark Smarthome App config flow
    # ------------------------------------------------------------------

    async def async_step_iparkapp(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """단지 선택 단계 — Step 1: pick the apartment complex."""
        errors: dict[str, str] = {}
        session = async_create_clientsession(self.hass)

        # 디렉터리를 로딩하고 셀렉터에 표시합니다 — Try the directory first.
        directory = await fetch_directory(session)
        site_choices = {
            f"{item['sitecode']}|{item['ip']}": f"{item['sitename']} ({item['ip']})"
            for item in directory
            if item.get("sitecode") and item.get("ip") and item.get("sitename")
        }

        if user_input is not None:
            picked = user_input.get("site")
            if picked == "__manual__" or not directory:
                # 매뉴얼 입력 단계로 전환 — Switch to manual entry.
                return await self.async_step_iparkapp_manual()

            sitecode, ip = picked.split("|", 1)
            match = next(
                (it for it in directory if it.get("sitecode") == sitecode), None
            )
            if match is None:
                errors["base"] = "directory_lookup_failed"
            else:
                self.data = {CONF_IPARKAPP_SITE: match}
                return await self.async_step_iparkapp_login()

        if not site_choices:
            # 디렉터리 응답 실패 시 매뉴얼로 폴백 — Fall back to manual on directory error.
            return await self.async_step_iparkapp_manual()

        # 매뉴얼 입력 옵션 추가 — Append a manual-entry option to the dropdown.
        choices = dict(site_choices)
        choices["__manual__"] = "직접 입력 / Enter manually"

        data_schema = vol.Schema(
            {
                vol.Required("site"): selector(
                    {
                        "select": {
                            "options": [
                                {"value": k, "label": v} for k, v in choices.items()
                            ],
                            "mode": "dropdown",
                        }
                    }
                ),
            }
        )
        return self.async_show_form(
            step_id="iparkapp",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_iparkapp_manual(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """단지 정보 직접 입력 — Step 1b: manually enter the site fields."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self.data = {
                CONF_IPARKAPP_SITE: {
                    "sitecode": user_input.get("sitecode", "").strip(),
                    "sitename": user_input.get("sitename", "").strip()
                                 or user_input["ip"].strip(),
                    "ip": user_input["ip"].strip(),
                    "weather": user_input.get("weather", "").strip(),
                    "lat": user_input.get("lat", "").strip(),
                    "lng": user_input.get("lng", "").strip(),
                }
            }
            return await self.async_step_iparkapp_login()

        data_schema = vol.Schema(
            {
                vol.Required("ip"): cv.string,
                vol.Optional("sitename", default=""): cv.string,
                vol.Optional("sitecode", default=""): cv.string,
                vol.Optional("weather", default=""): cv.string,
                vol.Optional("lat", default=""): cv.string,
                vol.Optional("lng", default=""): cv.string,
            }
        )
        return self.async_show_form(
            step_id="iparkapp_manual",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_iparkapp_login(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """로그인 단계 — Step 2: username + password (no token copy-paste needed)."""
        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {"err": "", "report": ""}

        if user_input is not None:
            session = async_create_clientsession(self.hass)
            site = self.data[CONF_IPARKAPP_SITE]
            ok, err = await self._iparkapp_verify_login(
                session,
                site,
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            if not ok and isinstance(err, BaseException):
                errors["base"] = "unknown_detail"
                description_placeholders = await self._error_placeholders(
                    "iparkapp_login", err, user_input
                )
            elif not ok:
                errors["base"] = err or "login_failed"
                description_placeholders = {"err": "", "report": ""}
            else:
                entry_data = {
                    CONF_IPARKAPP_SITE: site,
                    CONF_IPARKAPP_USERNAME: user_input[CONF_USERNAME],
                    CONF_IPARKAPP_PASSWORD: user_input[CONF_PASSWORD],
                }
                # 단지 IP + 사용자명을 unique_id 로 사용 (한 사용자가 여러 단지 가능)
                # Use site IP + username as the unique_id (a user can pair to >1 site).
                unique_id = f"iparkapp:{site['ip']}:{user_input[CONF_USERNAME]}"
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                title = (
                    f"{site.get('sitename') or site['ip']} "
                    f"— {user_input[CONF_USERNAME]}"
                )
                return self.async_create_entry(title=title, data=entry_data)

        data_schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): cv.string,
                vol.Required(CONF_PASSWORD): cv.string,
            }
        )
        return self.async_show_form(
            step_id="iparkapp_login",
            data_schema=data_schema,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    @staticmethod
    async def _iparkapp_verify_login(
        session,
        site: dict[str, str],
        username: str,
        password: str,
    ) -> tuple[bool, str | BaseException | None]:
        """로그인 확인 — Run the 2-step login to verify credentials.

        Returns ``(True, None)`` on success or ``(False, error_key)`` where
        ``error_key`` is one of the keys translated in the JSON files, or the
        exception itself when something unexpected went wrong.
        """
        ip = site["ip"]
        landing_url = f"http://{ip}{LOGIN_LANDING_PATH}"
        landing_params = {
            "device": "WA",
            "login_ide": username,
            "login_pwd": password,
            "SITEWeather": site.get("weather", ""),
            "SITELat": site.get("lat", ""),
            "SITELng": site.get("lng", ""),
        }
        try:
            async with session.get(
                landing_url,
                params=landing_params,
                headers={"User-Agent": USER_AGENT},
                timeout=10,
            ) as resp:
                if resp.status >= 400:
                    return False, "network_error"

            data_url = f"http://{ip}{LOGIN_DATA_PATH}"
            data_body = {
                "device": "WA",
                "login_ide": username,
                "login_pwd": password,
                "siteweather": site.get("weather", ""),
                "sitelat": site.get("lat", ""),
                "sitelng": site.get("lng", ""),
            }
            async with session.post(
                data_url,
                data=data_body,
                headers={
                    "User-Agent": USER_AGENT,
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                },
                timeout=10,
            ) as resp:
                payload = await resp.json(content_type=None)
                if payload.get("ret") == "success":
                    return True, None
                return False, "login_failed"
        except asyncio.TimeoutError:
            return False, "connect_failed"
        except Exception as ex:  # pragma: no cover — defensive
            LOGGER.warning("iparkapp login verify exception: %s", ex)
            return False, ex


class OptionsFlowHandler(OptionsFlow):
    """Handle an option flow for BESTIN."""

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self.entry = entry
    
    def get_data_schema(self) -> vol.Schema:
        """Get the appropriate schema based on the entry data."""
        # iPark 스마트홈 앱 — new gateway type takes its own option panel.
        if CONF_IPARKAPP_SITE in self.entry.data:
            fields: dict[Any, Any] = {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=self.entry.options.get(
                        CONF_SCAN_INTERVAL, DEFAULT_POLL_INTERVAL
                    ),
                ): cv.positive_float,
            }
            # v1.4.16: 객실별 실내 온도 센서 (선택). suggested_value 를 써야
            # 사용자가 칸을 비웠을 때 매핑이 실제로 지워집니다.
            # v1.4.16: optional per-room temperature sensor. suggested_value
            # (not default) so clearing the field really removes the mapping.
            for room in self._iparkapp_rooms():
                key = room_temp_sensor_key(room)
                fields[
                    vol.Optional(
                        key,
                        description={"suggested_value": self.entry.options.get(key)},
                    )
                ] = selector(
                    {
                        "entity": {
                            "filter": {
                                "domain": "sensor",
                                "device_class": "temperature",
                            }
                        }
                    }
                )
            return vol.Schema(fields)
        if CONF_SESSION not in self.entry.data:
            return vol.Schema({
                vol.Required(
                    "max_send_retry",
                    default=self.entry.options.get("max_send_retry", DEFAULT_MAX_SEND_RETRY)
                ): ConfigFlow.int_between(1, 30),
                vol.Required(
                    "packet_viewer",
                    default=self.entry.options.get("packet_viewer", DEFAULT_PACKET_VIEWER)
                ): cv.boolean,
            })
        fields = {
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=self.entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ): cv.positive_int,
        }
        if CONF_UUID in self.entry.data or CONF_V2_ACCOUNT_ID in self.entry.data:
            from .cloud_push import valid_topic
            def validate_topic(value):
                if value and not valid_topic(value):
                    raise vol.Invalid("Expected a single MQTT topic")
                return value

            fields[vol.Optional("status_mqtt_topic", description={
                "suggested_value": self.entry.options.get("status_mqtt_topic", "")
            })] = vol.All(str, validate_topic)
            fields[vol.Required(
                CONF_CAR_POLL, default=self.entry.options.get(CONF_CAR_POLL, DEFAULT_CAR_POLL)
            )] = selector({"select": {
                "options": list(CAR_POLL_MODES), "translation_key": CONF_CAR_POLL,
                "mode": "dropdown",
            }})
        return vol.Schema(fields)

    def _iparkapp_thermostats(self) -> dict[int, str]:
        """방 번호별 온도조절기 이름: Room number to thermostat name.

        통합이 로드되어 있으면 실제 온도조절기만, 아니면 탐색 범위 전체를
        보여줍니다. Lists the real thermostats when the integration is
        loaded, otherwise the whole probe range.
        """
        hub = self.hass.data.get(DOMAIN, {}).get(self.entry.entry_id)
        devices = getattr(getattr(hub, "api", None), "devices", None) or {}
        registry = er.async_get(self.hass)
        rooms: dict[int, str] = {}
        for room in ROOM_PROBE_RANGE:
            device = devices.get(f"bestin_temper_{room}")
            if device is None:
                continue
            entity_id = registry.async_get_entity_id(
                "climate", DOMAIN, device.unique_id
            )
            state = self.hass.states.get(entity_id) if entity_id else None
            rooms[room] = state.name if state is not None else entity_id or str(room)
        if not rooms:
            rooms = {room: str(room) for room in ROOM_PROBE_RANGE}
        return rooms

    def _iparkapp_rooms(self) -> list[int]:
        return list(self._iparkapp_thermostats())

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """옵션 메뉴 / Options menu: settings, or report a problem (v1.4.23)."""
        if self.entry.source == SOURCE_IMPORT:
            return self.async_show_form(step_id="init", data_schema=None)
        return self.async_show_menu(
            step_id="init",
            menu_options=["settings", "report"],
        )

    async def async_step_settings(
        self,
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle options flow."""
        errors = {}

        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        rooms = ""
        if CONF_IPARKAPP_SITE in self.entry.data:
            rooms = "\n".join(
                f"- {room}: {name}"
                for room, name in self._iparkapp_thermostats().items()
            )
        return self.async_show_form(
            step_id="settings",
            data_schema=self.get_data_schema(),
            errors=errors,
            description_placeholders={"rooms": rooms, "duty_cycle_guide_url": DUTY_CYCLE_GUIDE_URL},
        )

    def _diagnostics_link(self) -> str:
        """진단 파일을 바로 내려받는 서명된 링크 / Signed diagnostics download link.

        HA 의 '진단 다운로드' 버튼과 같은 방식으로, 지금 이 창을 연 관리자의
        토큰으로 10분짜리 서명 링크를 만듭니다. 토큰을 찾지 못하면 통합 페이지로
        보냅니다 (거기서 점 세 개 메뉴로 받으면 됩니다).
        Signs a 10 minute link with the token of the admin who opened this
        dialog, the same way HA's own download button does. Without that token
        it links to the integration page, where the three-dot menu has it.
        """
        fallback = f"/config/integrations/integration/{DOMAIN}"
        try:
            from datetime import timedelta

            from homeassistant.components.http.auth import async_sign_path
            from homeassistant.components.http.const import (
                KEY_HASS_REFRESH_TOKEN_ID,
            )
            from homeassistant.helpers.http import current_request

            token_id = None
            request = current_request.get()
            if request is not None and KEY_HASS_REFRESH_TOKEN_ID in request:
                token_id = request[KEY_HASS_REFRESH_TOKEN_ID]
            else:
                from homeassistant.components.websocket_api import (
                    current_connection,
                )

                conn = current_connection.get()
                if conn is not None:
                    token_id = conn.refresh_token_id
            if not token_id:
                return fallback
            return async_sign_path(
                self.hass,
                f"/api/diagnostics/config_entry/{self.entry.entry_id}",
                timedelta(minutes=10),
                refresh_token_id=token_id,
            )
        except Exception as ex:  # noqa: BLE001
            LOGGER.debug("Could not sign the diagnostics link: %r", ex)
            return fallback

    async def async_step_report(
        self,
        user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """문제 신고 / Report a problem.

        사용자가 적은 내용과 가린 요약으로 GitHub 새 이슈 링크를 만듭니다.
        통합은 아무것도 보내지 않고, 사용자가 GitHub 에서 확인 후 제출합니다.
        Builds a GitHub new-issue link from what the user typed plus the
        redacted summary. Nothing is sent: the user reviews and submits it.
        """
        if user_input is not None:
            # diagnostics 는 HA 의 diagnostics 구성요소를 불러오므로 필요할 때만
            # 가져옵니다. Imported on use: it pulls in HA's diagnostics component.
            from .diagnostics import async_build_report

            url, body = await async_build_report(
                self.hass, self.entry, user_input.get("description", "")
            )
            # 옵션을 건드리지 않고 끝내려고 abort 를 씁니다. 빈 data 로
            # create_entry 를 하면 옵션이 지워집니다.
            # Abort ends the flow without touching options; create_entry with
            # empty data would wipe them.
            return self.async_abort(
                reason="report_ready",
                description_placeholders={
                    "url": url,
                    # 번역 문자열 안에 HTML 태그를 쓰면 HA 화면이 INVALID_TAG
                    # 오류를 냅니다. 그래서 링크 태그는 자리표시자 값으로 넣습니다.
                    # target 이 있어야 HA 가 앱 안 이동으로 가로채지 않고
                    # 브라우저가 파일을 내려받습니다.
                    # An HTML tag inside a translation string fails with
                    # INVALID_TAG in the frontend, so the tag goes in the
                    # placeholder value. The target attribute stops HA from
                    # routing the click inside the app, so the browser downloads.
                    "diag": (
                        f'<a href="{self._diagnostics_link()}" target="_blank">'
                        f"config_entry-bestin.json</a>"
                    ),
                    "summary": body,
                },
            )
        return self.async_show_form(
            step_id="report",
            data_schema=vol.Schema(
                {
                    vol.Optional("description", default=""): TextSelector(
                        TextSelectorConfig(multiline=True)
                    ),
                }
            ),
        )
