#!/usr/bin/env python3
"""Minimal test client for the Aristel AN1912 / LiveCloud "Door Intercom" cloud.

Reverse engineered from the Android app (my.fun.cam.doorintercom v3.2.1) and one
logcat capture. Unofficial. Standard library only, Python 3.8+.

Usage:
  python3 an1912_cli.py sms-request --phone 0438xxxxxx          # texts you a code
  python3 an1912_cli.py sms-login --phone 0438xxxxxx --code 123456
  python3 an1912_cli.py refresh                                  # new session, no SMS
  python3 an1912_cli.py devices                                  # list intercoms
  python3 an1912_cli.py open --device 1234567890 --lock 1        # 1 = door 1, 2 = door 2
  python3 an1912_cli.py video --device 1234567890 --seconds 30   # save a short clip

Tokens are kept in ~/.an1912.json (readable only by you).
"""
import argparse, base64, hashlib, hmac, http.cookiejar, json, os, sys, time
import urllib.parse, urllib.request

# The video code lives with the Home Assistant integration; it only needs the
# standard library, so load it straight from the integration folder.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "custom_components", "an1912"))

DEFAULT_HOST = "15.134.91.165"   # "SERVER 4" (AU) API host seen in the capture
STATE = os.path.expanduser("~/.an1912.json")
APP_ID = "10006"
COOKIES = []

def now() -> str:
    return str(int(time.time()))

def sign(key: str, msg: str) -> str:
    """base64(HMAC-SHA1(key, msg)), no line wrap (Android Base64 flag 2)."""
    return base64.b64encode(hmac.new(key.encode(), msg.encode(), hashlib.sha1).digest()).decode()

class Client:
    def __init__(self, host: str):
        self.base = f"http://{host}:8080"
        self.jar = http.cookiejar.CookieJar()
        global COOKIES
        COOKIES = self.jar
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _call(self, path, form=None, query=None):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        # Note: don't set a Cookie header by hand. urllib then skips the session cookie.
        req = urllib.request.Request(url, data=data)
        with self.opener.open(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
        try:
            return json.loads(body)
        except ValueError:
            raise SystemExit(f"Non-JSON reply from {path}: {body[:200]}")

    def get_login_sms(self, user_id, country):
        return self._call("/UserWebClient/auth/get_login_sms", query={"user_id": user_id, "country_code": country})

    def login_by_sms(self, user_id, code, country):
        return self._call("/UserWebClient/auth/login_by_sms_code", {
            "user_id": user_id, "sms_code": code, "country_code": country,
            "tk_ttl": "604800", "timestamp": now()})

    def login_auto(self, user_id, auto_token):
        ts = now()
        return self._call("/UserWebClient/auth/login_auto", {
            "user_id": user_id, "timestamp": ts, "signature": sign(auto_token, user_id + ts)})

    def sso_token(self, sys_name):
        return self._call("/UserWebClient/auth/get_login_sso_token", query={"sys_name": sys_name})

    def doorbell_login_sso(self, token):
        return self._call("/VisualDoorBell/user/login_sso", {"token": token, "app_id": APP_ID, "timestamp": now()})

    def usersys_login_sso(self, user_id, country, token):
        key = base64.encodebytes(hashlib.sha1(b"").digest())   # SMS accounts: empty password
        sig = base64.encodebytes(hmac.new(key, user_id.encode(), hashlib.sha1).digest()).decode()
        return self._call("/User-Sys/user_login_sso.do", {
            "userid": user_id, "validate_code": "", "phone_key": "doorintercom_cli",
            "os_type": "android", "country": country, "sso_token": token, "signature": sig})

    def dev_list(self):
        return self._call("/User-Sys/get_dev_list.do", {"group_id": "-1"})

    def unlock(self, user_id, sess_key, device_id, lock_id, sub_id=""):
        ts = now()
        key = sess_key + "\n"          # SMS accounts: lc_sess_key plus newline (app shows key length 29)
        msg = f"{user_id}{device_id}{lock_id}{ts}"
        return self._call("/VisualDoorBell/user/door_bell_unlock", {
            "user_id": user_id, "device_id": str(device_id), "lock_id": str(lock_id),
            "timestamp": ts, "sub_id": sub_id, "signature": sign(key, msg)})

def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        raise SystemExit("No saved login. Run sms-request and sms-login first.")

def save(state):
    fd = os.open(STATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)

def user_id_from(phone, dial):
    p = "".join(c for c in phone if c.isdigit())
    return dial + p[1:] if p.startswith("0") else (p if p.startswith(dial) else dial + p)

def check(step, r):
    print(f"{step}: result {r.get('result')}")
    if r.get("result") != 0:
        if os.environ.get("AN1912_DEBUG"):
            print("cookies sent:", [c.name for c in COOKIES])
        raise SystemExit(f"{step} failed: {r}")
    return r

def refresh(c, st):
    r = check("login_auto", c.login_auto(st["user_id"], st["auto_login_token"]))
    if r.get("lc_sess_key"):
        st["lc_sess_key"] = r["lc_sess_key"].rstrip("\n")
    if r.get("auto_login_token"):
        st["auto_login_token"] = r["auto_login_token"]
    st["refreshed"] = int(time.time())
    save(st)

def device_entries(c, st):
    """Log in to UserSys and return the raw dev_list entries."""
    tok = check("get_login_sso_token", c.sso_token("UserSys"))["sso_token"]
    check("user_login_sso", c.usersys_login_sso(st["user_id"], st.get("country", "AU"), tok))
    return c.dev_list().get("dev_list") or []

def video(c, st, device, seconds, out_base):
    import asyncio
    import video as v   # custom_components/an1912/video.py

    entries = device_entries(c, st)
    entry = next((d for d in entries if str(d.get("dev_id")) == str(device)), None)
    if entry is None:
        raise SystemExit(f"Device {device} isn't in your device list: {[d.get('dev_id') for d in entries]}")
    target = v.RelayTarget.from_dev_list_entry(entry)
    print(f"relay {target.relay_host}:{target.relay_port}  nvs_id {target.nvs_id}  "
          f"shared={target.shared}  user {v.relay_user_name(st['user_id'], target.shared)}")
    dump = []

    async def run():
        sess = v.VideoSession(target, st["user_id"], st["lc_sess_key"] + "\n", debug_dump=dump)
        await sess.connect()
        print("relay accepted the camera connection; asking for video")
        out = None
        try:
            async for fr in sess.frames(seconds):
                if out is None:
                    name = f"{out_base}.{'h265' if fr.codec == 'hevc' else 'h264'}"
                    out = open(name, "wb")
                    print(f"first frame: {fr.codec} key={fr.keyframe} {len(fr.data)} bytes, "
                          f"starts {fr.data[:16].hex()}  -> writing {name}")
                out.write(fr.data)
        finally:
            if out:
                out.close()
            s = sess.stats
            print(f"received {s.total_bytes} bytes, {s.video_frames} video frames "
                  f"({s.video_bytes} bytes), message types {dict(sorted(s.messages.items()))}")

    try:
        asyncio.run(run())
    except v.VideoError as err:
        print(f"video failed: {err}")
    finally:
        with open(out_base + "_debug.txt", "w") as f:
            for m in dump:
                f.write(m.hex() + "\n")
        print(f"debug dump (first bytes of each message, no secrets): {out_base}_debug.txt")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=DEFAULT_HOST)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sms-request", "sms-login"):
        s = sub.add_parser(name)
        s.add_argument("--phone", required=True)
        s.add_argument("--country", default="AU")
        s.add_argument("--dial", default="61")
        if name == "sms-login":
            s.add_argument("--code", required=True)
    sub.add_parser("refresh")
    sub.add_parser("devices")
    o = sub.add_parser("open")
    o.add_argument("--device", required=True)
    o.add_argument("--lock", type=int, choices=(1, 2), required=True)
    vd = sub.add_parser("video")
    vd.add_argument("--device", required=True)
    vd.add_argument("--seconds", type=float, default=30)
    vd.add_argument("--out", default="an1912_video")
    a = ap.parse_args()
    c = Client(a.host)

    if a.cmd == "sms-request":
        check("get_login_sms", c.get_login_sms(user_id_from(a.phone, a.dial), a.country))
        print("SMS sent. Now run sms-login with the code.")
    elif a.cmd == "sms-login":
        uid = user_id_from(a.phone, a.dial)
        r = check("login_by_sms_code", c.login_by_sms(uid, a.code, a.country))
        save({"user_id": uid, "country": a.country, "lc_sess_key": r["lc_sess_key"].rstrip("\n"),
              "auto_login_token": r["auto_login_token"], "refreshed": int(time.time())})
        print(f"Saved login to {STATE}.")
    elif a.cmd == "refresh":
        refresh(c, load())
    elif a.cmd == "devices":
        st = load()
        refresh(c, st)
        for d in device_entries(c, st):
            print(f"{d.get('dev_id')}  {d.get('dev_name')}  online={d.get('dev_online')}")
    elif a.cmd == "open":
        st = load()
        refresh(c, st)                                     # fresh session + cookie, like the app
        tok = check("get_login_sso_token", c.sso_token("VisualDoorBell"))["sso_token"]
        check("VisualDoorBell login_sso", c.doorbell_login_sso(tok))
        check("door_bell_unlock", c.unlock(st["user_id"], st["lc_sess_key"], a.device, a.lock))
        print(f"Door {a.lock} open command accepted.")
    elif a.cmd == "video":
        st = load()
        refresh(c, st)                                     # the ticket is keyed by the new lc_sess_key
        video(c, st, a.device, a.seconds, a.out)

if __name__ == "__main__":
    main()
