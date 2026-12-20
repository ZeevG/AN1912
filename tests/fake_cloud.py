"""A fake LiveCloud server that checks requests the way the real one does."""
from __future__ import annotations

import base64
import hashlib
import hmac

from aiohttp import web

USER_ID = "61412345678"
SMS_CODE = "123456"
DEVICE_ID = "1234567890"


def _sig(key: str, msg: str) -> str:
    return base64.b64encode(hmac.new(key.encode(), msg.encode(), hashlib.sha1).digest()).decode()


class FakeCloud:
    def __init__(self) -> None:
        self.valid_tokens = {"tok-1"}
        self.rotate_to: str | None = None  # next login_auto hands out this token
        self.sess_key = "S" * 28
        self.devices = [
            {
                "dev_id": int(DEVICE_ID),
                "dev_name": "Front gate intercom",
                "op_type": 1,
                "dev_sn": "CN22000000000000",
                "dev_nvs": 2048001,
                "dev_login_addr": "127.0.0.1",
            }
        ]
        self.device_list_works = True
        self.sms_sent: list[str] = []
        self.unlocks: list[int] = []
        self.sessions: dict[str, dict] = {}
        self.app = web.Application()
        r = self.app.router
        r.add_get("/UserWebClient/auth/get_login_sms", self.get_login_sms)
        r.add_post("/UserWebClient/auth/login_by_sms_code", self.login_by_sms)
        r.add_post("/UserWebClient/auth/login_auto", self.login_auto)
        r.add_get("/UserWebClient/auth/get_login_sso_token", self.sso_token)
        r.add_post("/VisualDoorBell/user/login_sso", self.doorbell_login_sso)
        r.add_post("/User-Sys/user_login_sso.do", self.usersys_login_sso)
        r.add_post("/User-Sys/get_dev_list.do", self.dev_list)
        r.add_post("/VisualDoorBell/user/door_bell_unlock", self.unlock)

    def _session(self, request):
        return self.sessions.get(request.cookies.get("JSESSIONID", ""))

    async def get_login_sms(self, request):
        self.sms_sent.append(request.query["user_id"])
        return web.json_response({"result": 0})

    async def login_by_sms(self, request):
        f = await request.post()
        if f["user_id"] != USER_ID or f["sms_code"] != SMS_CODE:
            return web.json_response({"result": -1001})
        return web.json_response(
            {"result": 0, "lc_sess_key": self.sess_key + "\n", "auto_login_token": "tok-1"}
        )

    async def login_auto(self, request):
        f = await request.post()
        for tok in self.valid_tokens:
            if f["signature"] == _sig(tok, f["user_id"] + f["timestamp"]):
                break
        else:
            return web.json_response({"result": -1005})
        sid = f"sid{len(self.sessions)}"
        self.sessions[sid] = {"user": f["user_id"], "doorbell": False, "usersys": False}
        body = {"result": 0, "lc_sess_key": self.sess_key + "\n"}
        if self.rotate_to:
            self.valid_tokens = {self.rotate_to}
            body["auto_login_token"] = self.rotate_to
            self.rotate_to = None
        resp = web.json_response(body)
        resp.set_cookie("JSESSIONID", sid, path="/", httponly=True)
        return resp

    async def sso_token(self, request):
        if not self._session(request):
            return web.json_response({"result": -11002})
        return web.json_response({"result": 0, "sso_token": "sso-" + request.query["sys_name"]})

    async def doorbell_login_sso(self, request):
        s = self._session(request)
        f = await request.post()
        if not s or f["token"] != "sso-VisualDoorBell":
            return web.json_response({"result": -11002})
        s["doorbell"] = True
        return web.json_response({"result": 0})

    async def usersys_login_sso(self, request):
        s = self._session(request)
        f = await request.post()
        key = base64.encodebytes(hashlib.sha1(b"").digest())
        want = base64.encodebytes(hmac.new(key, f["userid"].encode(), hashlib.sha1).digest()).decode()
        if not s or f["sso_token"] != "sso-UserSys" or f["signature"] != want or f["validate_code"] != "":
            return web.json_response({"result": -11002})
        s["usersys"] = True
        return web.json_response({"result": 0, "normal_dev": -2})

    async def dev_list(self, request):
        if not self.device_list_works:
            return web.Response(status=404, text="<html>Not Found</html>")
        s = self._session(request)
        f = await request.post()
        if not s or not s["usersys"] or f["group_id"] != "-1":
            return web.json_response({"result": -11002})
        return web.json_response({"dev_list": self.devices, "sh_gateway_list": []})

    async def unlock(self, request):
        s = self._session(request)
        if not s or not s["doorbell"]:
            return web.json_response({"result": -11002})
        f = await request.post()
        msg = f["user_id"] + f["device_id"] + f["lock_id"] + f["timestamp"]
        if f["signature"] != _sig(self.sess_key + "\n", msg):
            return web.json_response({"result": -1010})
        self.unlocks.append(int(f["lock_id"]))
        return web.json_response({"result": 0})
