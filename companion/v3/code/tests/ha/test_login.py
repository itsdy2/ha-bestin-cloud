import base64
from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.bestin_cloud.cloud import CloudError, LoginRequired
from custom_components.bestin_cloud.config_flow import BestinFlow, clean
from custom_components.bestin_cloud.login import (
    DEFAULT_IV,
    DEFAULT_KEY,
    encrypt_password,
    login,
    login_body,
    new_uuid,
)

FLOW = "custom_components.bestin_cloud.config_flow"
# Test-only override constants, distinct from the built-in defaults.
KEY = "0123456789abcdef"
IV = "fedcba9876543210"


def test_builtin_key_iv_are_16_bytes():
    assert len(DEFAULT_KEY.encode("utf-8")) == 16
    assert len(DEFAULT_IV.encode("utf-8")) == 16


@pytest.mark.parametrize(
    "plain,expected",
    [
        ("password123", "cMfTLLDt7kRMcP7KLm7JnA=="),
        ("1234", "bpf6vyFqXbgWC49fAJfFaQ=="),
    ],
)
def test_encrypt_default_key_known_answer(plain, expected):
    # Built-in key/IV are the default; pins the shipped behaviour.
    assert encrypt_password(plain) == expected
    assert encrypt_password(plain, DEFAULT_KEY, DEFAULT_IV) == expected


@pytest.mark.parametrize(
    "plain,expected",
    [
        ("password123", "jvlaDU6z/0zPBf6wT1Hu9A=="),
        ("1234", "ILv02CZ9k1Q7f1Ry78f4KQ=="),
    ],
)
def test_encrypt_known_answer(plain, expected):
    # Pins AES-CBC/PKCS7 + base64 for the given key/IV. Breaks if any change.
    assert encrypt_password(plain, KEY, IV) == expected


def test_encrypt_stable_and_block_aligned():
    out = encrypt_password("hello", KEY, IV)
    assert out == encrypt_password("hello", KEY, IV)  # fixed IV -> deterministic
    assert len(base64.b64decode(out)) % 16 == 0


def test_login_body_shape():
    body = login_body("user@id", "secret", "UUID-X", KEY, IV)
    assert body["loginId"] == "user@id"
    assert body["loginPasswd"] == encrypt_password("secret", KEY, IV)
    assert body["iv"] == IV
    assert body["otsdLinkInfo"] == {"otsdCertId": ""}
    conn = body["connInfo"]
    assert conn["loginSctCd"] == "10"
    assert conn["osSctCd"] == "10"
    assert conn["uuidVal"] == "UUID-X"
    assert conn["cellMdlNm"] == conn["macAddr"] == conn["connIpVal"] == ""


def test_new_uuid_unique():
    assert new_uuid() != new_uuid()
    assert len(new_uuid()) == 36


@pytest.mark.asyncio
async def test_login_returns_numeric_member():
    transport = Mock()
    transport.post = AsyncMock(
        return_value={
            "mbrBaseInfo": {"mbrId": "500", "loginId": "user@id"},
            "tokenInfo": {"tknVal": "sess", "refreshTknVal": "ref"},
        }
    )
    creds = await login(transport, "user@id", "pw", "UUID-X", KEY, IV)
    assert creds == {"member": "500", "refresh": "ref", "session": "sess"}
    code, auth, body = transport.post.await_args.args
    assert code == "UNI0001"
    # The login request carries no session/refresh credential.
    assert "tknVal" not in auth and "refreshTknVal" not in auth
    assert body["loginId"] == "user@id"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resp",
    [
        {"mbrBaseInfo": {"mbrId": "500"}, "tokenInfo": {"tknVal": "x"}},  # no refresh
        {
            "mbrBaseInfo": {"mbrId": "user@id"},
            "tokenInfo": {"refreshTknVal": "r"},
        },  # non-numeric
        {"mbrBaseInfo": {"mbrId": "500"}},  # no tokenInfo
        {"tokenInfo": {"refreshTknVal": "r"}},  # no member info
        {
            "mbrBaseInfo": {"mbrId": "500", "mbrAdmsStatCd": "20"},
            "tokenInfo": {"refreshTknVal": "r"},
        },  # dormant account
    ],
)
async def test_login_rejects(resp):
    transport = Mock()
    transport.post = AsyncMock(return_value=resp)
    with pytest.raises(LoginRequired):
        await login(transport, "user@id", "pw", "UUID-X", KEY, IV)


def test_clean_idpw_requires_login_id_and_16_byte_key():
    base = {"login_id": "u", "password": "p", "aes_key": KEY, "aes_iv": IV}
    assert clean(dict(base))["login_id"] == "u"
    for bad in (
        {"login_id": ""},
        {"aes_key": "short"},
        {"aes_iv": "too-long-iv-value-xx"},
    ):
        with pytest.raises(ValueError):
            clean({**base, **bad})


def _flow():
    flow = BestinFlow()
    flow.hass = Mock()
    return flow


@pytest.mark.asyncio
async def test_flow_idpw_login(monkeypatch):
    async def fake_login(transport, login_id, password, device_uuid, key, iv):
        assert (login_id, password, key, iv) == ("user@id", "mypw", KEY, IV)
        assert len(device_uuid) == 36
        return {"member": "500", "refresh": "R", "session": "S"}

    monkeypatch.setattr(f"{FLOW}.login", fake_login)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    with patch.object(flow, "_async_current_entries", return_value=[]):
        form = await flow.async_step_user()
        values = form["data_schema"](
            {"login_id": "user@id", "password": "mypw", "aes_key": KEY, "aes_iv": IV}
        )
        result = await flow.async_step_user(values)
    data = result["data"]
    assert result["title"] == "Bestin Cloud"
    assert data["member"] == "500"
    assert data["refresh"] == "R" and data["session"] == "S"
    assert "password" not in data
    assert data["login_id"] == "user@id" and data["aes_key"] == KEY
    assert len(data["uuid"]) == 36


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc,expected", [(LoginRequired, "invalid_auth"), (CloudError, "cannot_connect")]
)
async def test_flow_idpw_errors(monkeypatch, exc, expected):
    async def boom(*args, **kwargs):
        raise exc

    monkeypatch.setattr(f"{FLOW}.login", boom)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    with patch.object(flow, "_async_current_entries", return_value=[]):
        form = await flow.async_step_user()
        values = form["data_schema"](
            {"login_id": "user@id", "password": "bad", "aes_key": KEY, "aes_iv": IV}
        )
        result = await flow.async_step_user(values)
    assert result["errors"]["base"] == expected


@pytest.mark.asyncio
async def test_flow_reauth_reuses_secrets_and_checks_member(monkeypatch):
    seen = {}

    async def fake_login(transport, login_id, password, device_uuid, key, iv):
        seen.update(login_id=login_id, uuid=device_uuid, key=key, iv=iv)
        return {"member": "500", "refresh": "R2", "session": ""}

    monkeypatch.setattr(f"{FLOW}.login", fake_login)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    entry = Mock(
        data={
            "member": "500",
            "login_id": "user@id",
            "aes_key": KEY,
            "aes_iv": IV,
            "uuid": "KEEP-UUID",
            "refresh": "old",
        }
    )
    with (
        patch.object(flow, "_get_reauth_entry", return_value=entry),
        patch.object(
            flow, "async_update_reload_and_abort", side_effect=lambda e, data: data
        ),
    ):
        form = await flow.async_step_reauth_confirm()
        # Only the password is typed; login id and key/IV are reused from entry.
        values = form["data_schema"]({"password": "mypw"})
        data = await flow.async_step_reauth_confirm(values)
    assert seen == {"login_id": "user@id", "uuid": "KEEP-UUID", "key": KEY, "iv": IV}
    assert data["member"] == "500" and data["refresh"] == "R2"
    assert data["session"] == ""
    assert "password" not in data


@pytest.mark.asyncio
async def test_flow_reauth_wrong_account(monkeypatch):
    async def fake_login(transport, login_id, password, device_uuid, key, iv):
        return {"member": "999", "refresh": "R", "session": ""}

    monkeypatch.setattr(f"{FLOW}.login", fake_login)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    entry = Mock(data={"member": "500", "login_id": "u", "aes_key": KEY, "aes_iv": IV})
    with patch.object(flow, "_get_reauth_entry", return_value=entry):
        form = await flow.async_step_reauth_confirm()
        values = form["data_schema"]({"password": "mypw"})
        result = await flow.async_step_reauth_confirm(values)
    assert result["reason"] == "wrong_account"


# --- GPT-12 §2–§4 hardening regressions ---


def test_clean_preserves_byte_exact_password_and_key():
    data = clean({"login_id": "u", "password": "  p w  ", "aes_key": KEY, "aes_iv": IV})
    assert data["password"] == "  p w  "  # not stripped
    assert data["aes_key"] == KEY and data["aes_iv"] == IV


@pytest.mark.parametrize("bad", [KEY + " ", " " + KEY, KEY + "x"])
def test_clean_rejects_non_16_byte_key(bad):
    with pytest.raises(ValueError):
        clean({"login_id": "u", "password": "p", "aes_key": bad, "aes_iv": IV})


@pytest.mark.parametrize("stray", ["login_id", "aes_key", "aes_iv"])
def test_clean_token_path_rejects_idpw_fields(stray):
    # A stray ID/PW-only field on the token path must not be accepted.
    with pytest.raises(ValueError):
        clean({"member": "500", "refresh": "r", stray: "x"})


def test_clean_token_path_minimal_ok():
    data = clean({"member": "500", "refresh": "r"})
    assert data == {"member": "500", "refresh": "r"}


@pytest.mark.asyncio
async def test_flow_token_reauth_preserves_stored_secrets(monkeypatch):
    called = False

    async def fake_login(*args, **kwargs):
        nonlocal called
        called = True
        return {"member": "x", "refresh": "x", "session": ""}

    monkeypatch.setattr(f"{FLOW}.login", fake_login)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    entry = Mock(
        data={
            "member": "500",
            "login_id": "user@id",
            "aes_key": KEY,
            "aes_iv": IV,
            "refresh": "old",
            "uuid": "KEEP",
        }
    )
    with (
        patch.object(flow, "_get_reauth_entry", return_value=entry),
        patch.object(
            flow, "async_update_reload_and_abort", side_effect=lambda e, data: data
        ),
    ):
        form = await flow.async_step_reauth_confirm()
        # Token path: member + refresh, no password.
        values = form["data_schema"]({"member": "500", "refresh": "new"})
        data = await flow.async_step_reauth_confirm(values)
    assert called is False  # no login attempted on the token path
    assert data["refresh"] == "new"
    # Stored ID/PW secrets survive untouched.
    assert data["login_id"] == "user@id"
    assert data["aes_key"] == KEY and data["aes_iv"] == IV
    assert data["uuid"] == "KEEP"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [20, "20", True])
async def test_login_rejects_non_active_status_any_type(status):
    transport = Mock()
    transport.post = AsyncMock(
        return_value={
            "mbrBaseInfo": {"mbrId": "500", "mbrAdmsStatCd": status},
            "tokenInfo": {"refreshTknVal": "r", "tknVal": "s"},
        }
    )
    with pytest.raises(LoginRequired):
        await login(transport, "user@id", "pw", "UUID-X", KEY, IV)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, "", "10"])
async def test_login_accepts_active_or_missing_status(status):
    transport = Mock()
    transport.post = AsyncMock(
        return_value={
            "mbrBaseInfo": {"mbrId": "500", "mbrAdmsStatCd": status},
            "tokenInfo": {"refreshTknVal": "r", "tknVal": "s"},
        }
    )
    creds = await login(transport, "user@id", "pw", "UUID-X", KEY, IV)
    assert creds["member"] == "500"


# --- B2: built-in key/IV defaults with optional override window ---


def test_clean_idpw_without_key_iv_is_valid():
    # Omitting the AES key/IV is allowed; built-in defaults are used.
    data = clean({"login_id": "u", "password": "p"})
    assert data["login_id"] == "u" and data["password"] == "p"
    assert "aes_key" not in data and "aes_iv" not in data


@pytest.mark.asyncio
async def test_flow_idpw_uses_builtin_defaults(monkeypatch):
    async def fake_login(transport, login_id, password, device_uuid, key, iv):
        assert key == DEFAULT_KEY and iv == DEFAULT_IV  # defaults applied
        return {"member": "500", "refresh": "R", "session": "S"}

    monkeypatch.setattr(f"{FLOW}.login", fake_login)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    with patch.object(flow, "_async_current_entries", return_value=[]):
        form = await flow.async_step_user()
        values = form["data_schema"]({"login_id": "user@id", "password": "mypw"})
        result = await flow.async_step_user(values)
    data = result["data"]
    assert data["member"] == "500" and data["refresh"] == "R"
    assert "aes_key" not in data and "aes_iv" not in data  # defaults not stored
    assert "password" not in data


@pytest.mark.asyncio
async def test_flow_idpw_override_key_iv_stored(monkeypatch):
    async def fake_login(transport, login_id, password, device_uuid, key, iv):
        assert key == KEY and iv == IV  # explicit override wins
        return {"member": "500", "refresh": "R", "session": "S"}

    monkeypatch.setattr(f"{FLOW}.login", fake_login)
    monkeypatch.setattr(f"{FLOW}.async_get_clientsession", lambda hass: Mock())
    flow = _flow()
    with patch.object(flow, "_async_current_entries", return_value=[]):
        form = await flow.async_step_user()
        values = form["data_schema"](
            {"login_id": "user@id", "password": "mypw", "aes_key": KEY, "aes_iv": IV}
        )
        result = await flow.async_step_user(values)
    data = result["data"]
    assert data["aes_key"] == KEY and data["aes_iv"] == IV
