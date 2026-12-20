"""Async client for the LiveCloud "Door Intercom" cloud used by the Aristel AN1912.

Unofficial and reverse engineered from the Android app (my.fun.cam.doorintercom).
Every call goes over plain HTTP on port 8080 and answers JSON with a
``result`` field, where 0 means success.

A gate open needs a fresh web session, built the same way the app does it:

1. ``login_auto``: renews the login with the stored auto-login token and sets
   the session cookie. Returns a new ``lc_sess_key`` (and sometimes a new
   auto-login token).
2. ``get_login_sso_token`` for the VisualDoorBell service.
3. ``VisualDoorBell/user/login_sso`` with that token.
4. ``door_bell_unlock``, signed with HMAC-SHA1 keyed by ``lc_sess_key + "\\n"``.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

APP_ID = "10006"
TOKEN_TTL_SECONDS = "604800"  # 7 days, what the app asks for
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20)

# The app treats these unlock replies as success as well as 0.
UNLOCK_OK_RESULTS = {0, -141, 142}


class AN1912Error(Exception):
    """The cloud refused a request or answered something unexpected."""

    def __init__(self, step: str, result: Any = None, message: str | None = None) -> None:
        self.step = step
        self.result = result
        super().__init__(message or f"{step} failed (result {result})")


class AN1912AuthError(AN1912Error):
    """The saved login was rejected. A new SMS code is needed."""


class AN1912ConnectionError(AN1912Error):
    """The cloud could not be reached."""


@dataclass
class Session:
    """The tokens returned by a login."""

    user_id: str
    lc_sess_key: str
    auto_login_token: str


@dataclass
class Device:
    """One intercom from the account's device list."""

    device_id: str
    name: str


def sign(key: str, msg: str) -> str:
    """Return base64(HMAC-SHA1(key, msg)) without line wrapping."""
    digest = hmac.new(key.encode(), msg.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def usersys_login_signature(user_id: str, password: str = "", validate_code: str = "") -> str:
    """Signature for User-Sys/user_login_sso.do.

    base64(HMAC-SHA1(key=base64(sha1(password)), msg=userid + validate_code)),
    where both base64 strings use Android's default flag and so end in a
    newline. SMS accounts log in with an empty password and code.
    """
    key = base64.encodebytes(hashlib.sha1(password.encode()).digest())
    digest = hmac.new(key, (user_id + validate_code).encode(), hashlib.sha1).digest()
    return base64.encodebytes(digest).decode()


def user_id_from_phone(phone: str, dial_code: str) -> str:
    """Turn a local or international phone number into the cloud's user id.

    The id is the dialling code followed by the number without its leading 0,
    for example 0412 345 678 in Australia becomes 61412345678.
    """
    digits = "".join(c for c in phone if c.isdigit())
    if not digits:
        raise ValueError("phone number has no digits")
    if phone.strip().startswith("+") or (
        digits.startswith(dial_code) and len(digits) > 10
    ):
        return digits
    if digits.startswith("0"):
        return dial_code + digits[1:]
    return dial_code + digits


def _now() -> str:
    return str(int(time.time()))


class AN1912Client:
    """Talks to one LiveCloud API host.

    Each public method that needs a logged-in session opens its own HTTP
    session with its own cookie jar, so presses never share stale cookies.
    """

    def __init__(self, host: str) -> None:
        host = host.strip().rstrip("/")
        if host.startswith(("http://", "https://")):
            self._base = host
        elif ":" in host:
            self._base = f"http://{host}"
        else:
            self._base = f"http://{host}:8080"

    def _new_http(self) -> aiohttp.ClientSession:
        # unsafe=True: the API host is a bare IP address, and aiohttp's
        # default cookie jar drops cookies set by IP hosts. Without the
        # session cookie the doorbell service answers -11002.
        return aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=REQUEST_TIMEOUT
        )

    async def _call(
        self,
        http: aiohttp.ClientSession,
        step: str,
        path: str,
        form: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = self._base + path
        try:
            if form is None:
                resp_ctx = http.get(url, params=query)
            else:
                resp_ctx = http.post(url, params=query, data=form)
            async with resp_ctx as resp:
                body = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AN1912ConnectionError(step, message=f"{step}: {err}") from err
        try:
            data = _parse_json(body)
        except ValueError as err:
            raise AN1912Error(
                step, message=f"{step}: HTTP {status}, not JSON: {body[:120]!r}"
            ) from err
        _LOGGER.debug("%s -> result %s", step, data.get("result"))
        return data

    # ---- SMS login (config flow) -------------------------------------

    async def request_sms_code(self, user_id: str, country: str) -> None:
        """Ask the cloud to text a login code to the phone."""
        async with self._new_http() as http:
            data = await self._call(
                http,
                "get_login_sms",
                "/UserWebClient/auth/get_login_sms",
                query={"user_id": user_id, "country_code": country},
            )
        if data.get("result") != 0:
            raise AN1912Error("get_login_sms", data.get("result"))

    async def login_with_sms_code(
        self, user_id: str, code: str, country: str
    ) -> Session:
        """Exchange the texted code for a session and an auto-login token."""
        async with self._new_http() as http:
            data = await self._call(
                http,
                "login_by_sms_code",
                "/UserWebClient/auth/login_by_sms_code",
                form={
                    "user_id": user_id,
                    "sms_code": code.strip(),
                    "country_code": country,
                    "tk_ttl": TOKEN_TTL_SECONDS,
                    "timestamp": _now(),
                },
            )
        if data.get("result") != 0 or not data.get("auto_login_token"):
            raise AN1912AuthError("login_by_sms_code", data.get("result"))
        return Session(
            user_id=user_id,
            lc_sess_key=str(data.get("lc_sess_key", "")).rstrip("\n"),
            auto_login_token=data["auto_login_token"],
        )

    # ---- Renewal -----------------------------------------------------

    async def _login_auto(
        self, http: aiohttp.ClientSession, user_id: str, auto_login_token: str
    ) -> Session:
        ts = _now()
        data = await self._call(
            http,
            "login_auto",
            "/UserWebClient/auth/login_auto",
            form={
                "user_id": user_id,
                "timestamp": ts,
                "signature": sign(auto_login_token, user_id + ts),
            },
        )
        if data.get("result") != 0 or not data.get("lc_sess_key"):
            raise AN1912AuthError("login_auto", data.get("result"))
        return Session(
            user_id=user_id,
            lc_sess_key=str(data["lc_sess_key"]).rstrip("\n"),
            auto_login_token=data.get("auto_login_token") or auto_login_token,
        )

    async def renew(self, user_id: str, auto_login_token: str) -> Session:
        """Log in again with the auto-login token. No SMS needed."""
        async with self._new_http() as http:
            return await self._login_auto(http, user_id, auto_login_token)

    # ---- Devices -----------------------------------------------------

    async def list_devices(
        self, user_id: str, auto_login_token: str, country: str
    ) -> tuple[Session, list[Device]]:
        """Return the intercoms on the account, including ones shared to it.

        Mirrors the app's SMS-login path (UserSysClient.RequestUserLogin with
        isPhoneSMSLogin=1, then RequestGetDevList(-1)):

        1. ``login_auto`` for the web session.
        2. ``get_login_sso_token?sys_name=UserSys``.
        3. ``User-Sys/user_login_sso.do`` with that token. SMS accounts have
           no password, so the signature is keyed by base64(sha1("")).
        4. ``User-Sys/get_dev_list.do`` with ``group_id=-1`` (all groups).

        Returns an empty list if the cloud refuses any of the device-list
        steps, so the config flow can fall back to asking for the id.
        """
        async with self._new_http() as http:
            session = await self._login_auto(http, user_id, auto_login_token)
            try:
                entries = await self._dev_list_entries(http, user_id, country)
            except AN1912ConnectionError:
                raise
            except AN1912Error as err:
                _LOGGER.warning("Couldn't read the intercom list: %s", err)
                return session, []
            devices = [
                Device(str(entry["dev_id"]), entry.get("dev_name") or f"Intercom {entry['dev_id']}")
                for entry in entries
                if entry.get("dev_id") is not None
            ]
            if not devices:
                _LOGGER.warning("Intercom list was empty")
            return session, devices

    async def video_login(
        self, user_id: str, auto_login_token: str, country: str, device_id: str
    ) -> tuple[Session, dict[str, Any]]:
        """Renew the login and return the device-list entry for one intercom.

        The entry has what the video relay needs (``dev_login_addr``,
        ``dev_nvs``, ``dev_sn``, ``op_type``). The relay ticket is keyed by
        the ``lc_sess_key`` of the returned session, so use it right away.
        """
        async with self._new_http() as http:
            session = await self._login_auto(http, user_id, auto_login_token)
            entries = await self._dev_list_entries(http, user_id, country)
        for entry in entries:
            if str(entry.get("dev_id")) == str(device_id):
                return session, entry
        raise AN1912Error("get_dev_list", message=f"intercom {device_id} isn't on this account")

    async def _dev_list_entries(
        self, http: aiohttp.ClientSession, user_id: str, country: str
    ) -> list[dict[str, Any]]:
        """Log in to UserSys over SSO and return the raw ``dev_list``."""
        sso = await self._call(
            http,
            "get_login_sso_token UserSys",
            "/UserWebClient/auth/get_login_sso_token",
            query={"sys_name": "UserSys"},
        )
        if sso.get("result") != 0 or not sso.get("sso_token"):
            raise AN1912Error("get_login_sso_token UserSys", sso.get("result"))
        login = await self._call(
            http,
            "user_login_sso",
            "/User-Sys/user_login_sso.do",
            form={
                "userid": user_id,
                "validate_code": "",
                "phone_key": f"doorintercom_{uuid.uuid4()}",
                "os_type": "android",
                "country": country,
                "sso_token": sso["sso_token"],
                "signature": usersys_login_signature(user_id),
            },
        )
        # The app treats -129 as success here too.
        if login.get("result") not in (0, -129):
            raise AN1912Error("user_login_sso", login.get("result"))
        data = await self._call(
            http, "get_dev_list", "/User-Sys/get_dev_list.do", form={"group_id": "-1"}
        )
        if "dev_list" not in data:
            raise AN1912Error("get_dev_list", data.get("result"))
        return data.get("dev_list") or []

    # ---- Gate --------------------------------------------------------

    async def open_door(
        self, user_id: str, auto_login_token: str, device_id: str, lock_id: int
    ) -> Session:
        """Open door 1 (lock_id 1) or door 2 (lock_id 2).

        Returns the renewed session so the caller can save a rotated token.
        """
        async with self._new_http() as http:
            session = await self._login_auto(http, user_id, auto_login_token)

            sso = await self._call(
                http,
                "get_login_sso_token",
                "/UserWebClient/auth/get_login_sso_token",
                query={"sys_name": "VisualDoorBell"},
            )
            if sso.get("result") != 0 or not sso.get("sso_token"):
                raise AN1912Error("get_login_sso_token", sso.get("result"))

            login = await self._call(
                http,
                "VisualDoorBell login_sso",
                "/VisualDoorBell/user/login_sso",
                form={"token": sso["sso_token"], "app_id": APP_ID, "timestamp": _now()},
            )
            if login.get("result") != 0:
                raise AN1912Error("VisualDoorBell login_sso", login.get("result"))

            ts = _now()
            key = session.lc_sess_key + "\n"  # SMS accounts sign with lc_sess_key + newline
            msg = f"{user_id}{device_id}{lock_id}{ts}"
            data = await self._call(
                http,
                "door_bell_unlock",
                "/VisualDoorBell/user/door_bell_unlock",
                form={
                    "user_id": user_id,
                    "device_id": str(device_id),
                    "lock_id": str(lock_id),
                    "timestamp": ts,
                    "sub_id": "",
                    "signature": sign(key, msg),
                },
            )
            if data.get("result") not in UNLOCK_OK_RESULTS:
                raise AN1912Error("door_bell_unlock", data.get("result"))
            return session


def _parse_json(body: str) -> dict[str, Any]:
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data
