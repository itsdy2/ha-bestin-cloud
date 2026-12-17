"""UNI0001 ID/PW login: exchange a login id and password for a refresh token.

Password encryption mirrors the client's ``uniteUtil.AES()`` (crypto-js):
AES-128-CBC / PKCS7, output base64, with the same fixed IV echoed back in the
request ``iv`` field. The key and IV are app-global client constants shipped in
plaintext in every client bundle (uniteConst.js); they are hardcoded here as
defaults by owner decision so ID/PW login needs no extra input, and can be
overridden through the config entry if the app ever rotates them. They are not
per-user secrets.

The login id (``loginId``) is the account name the member types; the server
returns the numeric member number (``mbrId``) used by every later call.
"""

import base64
import uuid as _uuid

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from .cloud import LoginRequired
from .codec import text

APP_VERSION = "2.0.7"
OS_VERSION = "14"
LOGIN_SCT_HDC = "10"  # 10:HDC_MEMBERS 20:KAKAO 30:GOOGLE 40:APPLE
OS_SCT_ANDROID = "10"  # 10:ANDROID 20:IOS

# App-global client constants (uniteConst.js SECRET_KEY/SECRET_IV). Public and
# identical for every client; used as defaults, overridable via the config entry.
DEFAULT_KEY = "go_mcnc123!00000"
DEFAULT_IV = "go_hdc1234!00000"


def encrypt_password(password, key=DEFAULT_KEY, iv=DEFAULT_IV):
    """Return base64(AES-CBC/PKCS7(password)) using the supplied key and IV."""
    padder = PKCS7(128).padder()
    padded = padder.update(password.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(
        algorithms.AES(key.encode("utf-8")), modes.CBC(iv.encode("utf-8"))
    ).encryptor()
    cipher_text = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(cipher_text).decode("ascii")


def new_uuid():
    return str(_uuid.uuid4())


def login_body(login_id, password, device_uuid, key=DEFAULT_KEY, iv=DEFAULT_IV):
    return {
        "loginId": login_id,
        "loginPasswd": encrypt_password(password, key, iv),
        "connInfo": {
            "appVerVal": APP_VERSION,
            "cellMdlNm": "",
            "connIpVal": "",
            "loginSctCd": LOGIN_SCT_HDC,
            "macAddr": "",
            "osSctCd": OS_SCT_ANDROID,
            "osVerVal": OS_VERSION,
            "uuidVal": device_uuid,
        },
        "iv": iv,
        "otsdLinkInfo": {"otsdCertId": ""},
    }


async def login(
    transport, login_id, password, device_uuid, key=DEFAULT_KEY, iv=DEFAULT_IV
):
    """Perform UNI0001 and return ``{"member", "refresh", "session"}``.

    ``member`` is the numeric member number from the response. Raises
    :class:`LoginRequired` on bad credentials, a dormant account, or a
    response without a numeric member and refresh token.
    """
    result = await transport.post(
        "UNI0001",
        {"info_text": ""},
        login_body(login_id, password, device_uuid, key, iv),
    )
    tokens = result.get("tokenInfo")
    base = result.get("mbrBaseInfo")
    if not isinstance(tokens, dict) or not isinstance(base, dict):
        raise LoginRequired
    member = text(base.get("mbrId"))
    refresh = text(tokens.get("refreshTknVal"))
    session = text(tokens.get("tknVal"))
    if not refresh or not (member.isascii() and member.isdigit()):
        raise LoginRequired
    # Use the raw status: a present but non-"10" value (any type) is not active.
    status = base.get("mbrAdmsStatCd")  # 10:active 20:dormant
    if status not in (None, "") and status != "10":
        raise LoginRequired
    return {"member": member, "refresh": refresh, "session": session}
