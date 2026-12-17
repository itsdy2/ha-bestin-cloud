import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.bestin_cloud.cloud import (
    AuthProvider,
    CloudError,
    CloudTransport,
    LoginRequired,
    expiry,
    unpack,
)


def auth():
    transport = Mock()
    transport.post = AsyncMock(
        side_effect=[
            {"tknVal": "synthetic", "refreshTknVal": "rotated"},
            {
                "siteCode": "sample",
                "identifier": "room",
                "accessToken": "session",
                "expiredMin": "60",
            },
        ]
    )
    return AuthProvider(transport, {"member": "member", "refresh": "initial"}, Mock())


@pytest.mark.asyncio
async def test_renew_once():
    provider = auth()
    await asyncio.gather(provider.ensure(), provider.ensure())
    assert provider.transport.post.await_count == 2
    provider.save.assert_called_once_with("synthetic", "rotated")
    assert provider.site == "sample"


@pytest.mark.asyncio
async def test_rejected_write_not_replayed():
    provider = auth()
    await provider.ensure()
    provider.transport.post.side_effect = LoginRequired
    with pytest.raises(LoginRequired):
        await provider.call("UNI2004", {})
    assert provider.transport.post.await_count == 3


@pytest.mark.asyncio
async def test_rotation_survives_failure():
    provider = auth()
    provider.transport.post.side_effect = [
        {"tknVal": "jwt", "refreshTknVal": "rotated"},
        CloudError,
    ]
    with pytest.raises(CloudError):
        await provider.ensure()
    provider.save.assert_called_once_with("jwt", "rotated")


@pytest.mark.asyncio
async def test_transport_redacts():
    session = Mock()
    session.post.side_effect = TimeoutError("SYNTHETIC")
    with pytest.raises(CloudError) as error:
        await CloudTransport(session).post("UNI2007", {}, {})
    assert "SYNTHETIC" not in str(error.value)
    assert not session.post.call_args.kwargs["allow_redirects"]


def test_envelope():
    for value in (
        {},
        {"header": {"result": False}, "body": {}},
        {"header": {"result": True}, "body": {"isSuccess": False}},
    ):
        with pytest.raises(CloudError):
            unpack(200, value)
    with pytest.raises(LoginRequired):
        unpack(401, None)
    assert expiry("20260101090000") == expiry("1767225600000")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code,keys",
    [
        ("UNI0031", set()),
        ("UNI1004", {"authorization", "uniteDiv"}),
        ("UNI2002", {"authorization", "access_token"}),
        (
            "UNI2007",
            {"authorization", "access_token", "uniteDiv", "tknVal", "refreshTknVal"},
        ),
    ],
)
async def test_minimal_headers(code, keys):
    import json

    http = Mock()
    http.post.return_value = AsyncMock()
    response = http.post.return_value.__aenter__.return_value
    response.status = 200
    response.json.return_value = {"header": {"result": True}, "body": {}}
    auth = {
        "authorization": "test",
        "access_token": "sample",
        "uniteDiv": "test",
        "tknVal": "fake",
        "refreshTknVal": "fake",
        "info_text": "sample",
    }
    await CloudTransport(http).post(code, auth, {})
    header = json.loads(http.post.call_args.kwargs["data"]["message"])["header"]
    assert set(header) & set(auth) == keys | {"info_text"}


@pytest.mark.parametrize(
    "reply",
    [
        {"header": {"result": False}},
        {"header": {"result": True, "error_code": "denied"}, "body": {}},
        {"header": {"result": True}, "body": {"isSuccess": False}},
    ],
)
def test_only_explicit_refresh_denial_requires_login(reply):
    with pytest.raises(LoginRequired):
        unpack(200, reply, "UNI0019")
    with pytest.raises(CloudError) as error:
        unpack(200, reply, "UNI2007")
    assert type(error.value) is CloudError


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [None, "", "invalid"])
async def test_missing_ttl_and_header(minutes):
    provider = auth()
    provider.transport.post.side_effect = [
        {"tknVal": "jwt"},
        {
            "accessToken": "sample",
            "expiredMin": minutes,
            "siteCode": "2",
            "identifier": "3/4",
        },
    ]
    await provider.ensure()
    await provider.ensure()
    assert provider.transport.post.await_count == 2
    assert provider._header()["info_text"] == "2/3/4"


def elevator_session(flags):
    return {
        "accessToken": "sample",
        "siteCode": "test",
        "identifier": "room",
        "funcList": flags,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flags",
    [None, [], [{}], [{"elevator_notuse": True}], [{"elevator_notuse": 0}], [{}, {}]],
)
async def test_permission_must_be_explicit(flags):
    provider = auth()
    provider.transport.post.side_effect = [{"tknVal": "dummy"}, elevator_session(flags)]
    with pytest.raises(CloudError):
        await provider.call("UNI2201", {"dirType": "down"})
    assert provider.transport.post.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["up", "down"])
async def test_direction_allowlist_and_no_replay(direction):
    provider = auth()
    provider.transport.post.side_effect = [
        {"tknVal": "dummy"},
        elevator_session([{"elevator_notuse": False}]),
        LoginRequired(),
    ]
    for body in ({"dirType": "both"}, {"dirType": "up", "extra": True}, {}, None):
        with pytest.raises(CloudError):
            await provider.call("UNI2201", body)
    assert provider.transport.post.await_count == 2
    with pytest.raises(LoginRequired):
        await provider.call("UNI2201", {"dirType": direction})
    assert provider.transport.post.await_count == 3
    assert provider.transport.post.await_args.args[0] == "UNI2201"


@pytest.mark.asyncio
async def test_renewal_revokes_permission():
    provider = auth()
    provider.transport.post.side_effect = [
        {"tknVal": "dummy"},
        elevator_session([{"elevator_notuse": False}]),
        {"tknVal": "dummy"},
        elevator_session([{"elevator_notuse": True}]),
    ]
    await provider.ensure()
    assert provider.elevator_enabled
    provider._until = 0
    with pytest.raises(CloudError):
        await provider.call("UNI2201", {"dirType": "down"})
    assert not provider.elevator_enabled
    assert provider.transport.post.await_count == 4


@pytest.mark.asyncio
async def test_explicit_expiry_never_falls_back():
    provider = auth()
    provider.transport.post.side_effect = [
        {"tknVal": "dummy"},
        {**elevator_session([]), "expiredMin": "0"},
    ]
    with pytest.raises(LoginRequired):
        await provider.ensure()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "count,expected", [("3", 3), (5, 5), ("6", 6), (True, 0), ("4", 0), (None, 0)]
)
async def test_energy_count_renewal(count, expected):
    provider = auth()
    session = {"siteCode": "sample", "identifier": "room", "accessToken": "fake"}
    provider.transport.post.side_effect = [
        {"tknVal": "fake"},
        {**session, "siteEnergyCnt": count},
        LoginRequired(),
        {"tknVal": "new"},
        session,
    ]
    await provider.ensure()
    assert provider.energy_count == expected
    with pytest.raises(CloudError):
        await provider.call("UNI3301", {})
    assert provider.energy_count == 0
    assert provider.transport.post.await_count == (5 if expected else 2)
