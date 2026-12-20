"""Live video from the AN1912 through the LiveCloud relay ("NVS").

Unofficial. Reverse engineered from libCameraControl_jni.so and the
VideoForMap screen of the Door Intercom Android app (v3.2.1). Standard
library only, so the command-line tool can use it without Home Assistant.

How the app opens live video for a phone (SMS) login:

1. It builds a 48-byte *access ticket* itself (UserSysClient.RequestDevAccessTicket):
   ``dev_id (u32 LE) | unix time (u32 LE) | dev_sn padded to 32 | "NVS2.0" padded to 8``,
   encrypted with AES-128/ECB/NoPadding. The key is MD5 of the account
   secret, which for SMS logins is ``lc_sess_key + "\\n"``.
2. It opens TCP to the device's relay, ``dev_login_addr`` from the device
   list, on port 500.
3. It sends a "connect to camera" request (VIFs message type 9) carrying the
   device's ``dev_nvs`` id, the user name ``"@:" + user_id`` (plus ``":!"``
   when the user owns the device rather than having it shared) and the ticket.
4. The relay answers with type 10. A result of 0 means the TCP stream now
   carries the camera's own "VIF" messages.
5. The app asks for video with a 6-byte VIF message of type 0x0E, and repeats
   it every 5 seconds. When the requests stop, so does the video, which is
   what keeps a preview short.

Two framings are in play:

* VIFs (relay) messages: 18-byte header, little endian:
  ``u16 2 | u16 1 | u16 type | u32 body length | u32 sequence | u32 session``
  then the body.
* VIF (camera) messages: ``u32 total size | u8 type | ...``. Video frames are
  type 9 / 7 (H.264, key / other) or 0x81 / 0x7F (H.265, key / other), with a
  u32 timestamp at offset 7 and the frame data from offset 15.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import logging
import random
import struct
import time
from typing import AsyncIterator

try:
    from .aes import aes128_ecb_encrypt
except ImportError:  # run from the command-line tool, outside the package
    from aes import aes128_ecb_encrypt  # type: ignore[no-redef]

_LOGGER = logging.getLogger(__name__)

RELAY_PORT = 500
CONNECT_TIMEOUT = 15.0
VIDEO_REQUEST_INTERVAL = 5.0  # the app repeats its video request this often
HEARTBEAT_INTERVAL = 10.0

# VIFs (relay) message types
VIFS_CONNECT_NVT_REQ = 9
VIFS_CONNECT_NVT_RES = 10
VIFS_PROXY_AUTH_RES = 0x1002
VIFS_COMMON_ERROR = 0xFFF

# VIF (camera) message types, 6-byte requests
VIF_HEARTBEAT = 0x0B
VIF_AUDIO_START = 0x0C
VIF_AUDIO_STOP = 0x0D
VIF_VIDEO_START = 0x0E
VIF_VIDEO_STOP = 0x0F

# VIF frame types
VIF_AUDIO_FRAME = 0x01
VIF_H264_OTHER = 0x07
VIF_H264_KEY = 0x09
VIF_H265_OTHER = 0x7F
VIF_H265_KEY = 0x81
VIDEO_TYPES = {
    VIF_H264_KEY: ("h264", True),
    VIF_H264_OTHER: ("h264", False),
    VIF_H265_KEY: ("hevc", True),
    VIF_H265_OTHER: ("hevc", False),
}
VIF_VIDEO_DATA_OFFSET = 15
VIF_ALIVE_TYPES = {0x0B, 0x0A}


class VideoError(Exception):
    """The relay or the intercom refused the video session."""


@dataclass
class RelayTarget:
    """Everything the relay needs to know about one intercom."""

    device_id: int
    serial: str
    nvs_id: int
    relay_host: str
    shared: bool = True
    relay_port: int = RELAY_PORT

    @classmethod
    def from_dev_list_entry(cls, entry: dict, port: int = RELAY_PORT) -> "RelayTarget":
        """Build from one ``dev_list`` entry of ``get_dev_list.do``."""
        return cls(
            relay_port=port,
            device_id=int(entry["dev_id"]),
            serial=str(entry["dev_sn"]),
            nvs_id=int(entry["dev_nvs"]),
            relay_host=str(entry["dev_login_addr"]),
            # op_type 0 = the user's own device; anything else was shared to them
            shared=int(entry.get("op_type") or 0) != 0,
        )


@dataclass
class VideoFrame:
    codec: str  # "h264" or "hevc"
    keyframe: bool
    timestamp: int
    data: bytes


@dataclass
class SessionStats:
    messages: dict[int, int] = field(default_factory=dict)
    video_frames: int = 0
    video_bytes: int = 0
    total_bytes: int = 0


def build_ticket(
    secret: str, device_id: int, serial: str, now: int | None = None
) -> bytes:
    """Return the 48-byte encrypted relay ticket.

    ``secret`` is what the app passes to AESPlus: ``lc_sess_key + "\\n"`` for
    an SMS login.
    """
    plain = struct.pack("<II", device_id & 0xFFFFFFFF, int(now if now is not None else time.time()))
    plain += serial.encode()[:32].ljust(32, b"\0")
    plain += b"NVS2.0".ljust(8, b"\0")
    key = hashlib.md5(secret.encode("utf-8")).digest()
    return aes128_ecb_encrypt(key, plain)


def relay_user_name(user_id: str, shared: bool) -> str:
    """The user name the app sends to the relay (VideoForMap)."""
    name = "@:" + user_id[:19]
    return name if shared else name + ":!"


def vifs_message(msg_type: int, body: bytes, session: int = 0xFFFFFFFF) -> bytes:
    """Frame a VIFs (relay) message."""
    header = struct.pack(
        "<HHHIII", 2, 1, msg_type, len(body), random.getrandbits(31), session
    )
    return header + body


def connect_request(nvs_id: int, user_name: str, ticket: bytes) -> bytes:
    """VIFs type 9: connect to a camera through the relay (NVDClient::OnConnected)."""
    if len(ticket) != 48:
        raise ValueError("ticket must be 48 bytes")
    body = struct.pack("<I", nvs_id & 0xFFFFFFFF)
    body += user_name.encode()[:23].ljust(24, b"\0")
    body += ticket
    return vifs_message(VIFS_CONNECT_NVT_REQ, body)


def vif_command(msg_type: int) -> bytes:
    """A 6-byte VIF request: u32 size 6, u8 type, u8 0."""
    return struct.pack("<IBB", 6, msg_type, 0)


def parse_vifs_header(data: bytes) -> tuple[int, int, int, int]:
    """Return (type, body length, sequence, session) of a VIFs header."""
    _, _, msg_type, length, seq, session = struct.unpack_from("<HHHIII", data)
    return msg_type, length, seq, session


class VideoSession:
    """One short live-video session with the intercom."""

    def __init__(
        self,
        target: RelayTarget,
        user_id: str,
        secret: str,
        *,
        debug_dump: list[bytes] | None = None,
    ) -> None:
        self._target = target
        self._user_id = user_id
        self._secret = secret
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._dump = debug_dump
        self.stats = SessionStats()

    async def connect(self) -> None:
        """Open the relay connection and attach to the camera."""
        t = self._target
        _LOGGER.debug("Connecting to relay %s:%s", t.relay_host, t.relay_port)
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(t.relay_host, t.relay_port), CONNECT_TIMEOUT
            )
        except (OSError, asyncio.TimeoutError) as err:
            raise VideoError(f"can't reach relay {t.relay_host}:{t.relay_port}: {err}") from err

        ticket = build_ticket(self._secret, t.device_id, t.serial)
        user_name = relay_user_name(self._user_id, t.shared)
        self._send(connect_request(t.nvs_id, user_name, ticket))

        while True:
            header = await self._read_exact(18, "relay reply header")
            msg_type, length, _seq, _session = parse_vifs_header(header)
            body = await self._read_exact(length, "relay reply body") if length else b""
            if self._dump is not None:
                self._dump.append(header + body)
            result = struct.unpack_from("<i", body)[0] if len(body) >= 4 else None
            _LOGGER.debug("Relay reply type %s, %s bytes, result %s", msg_type, length, result)
            if msg_type == VIFS_CONNECT_NVT_RES:
                if result != 0:
                    raise VideoError(f"relay refused the camera connection (result {result})")
                return
            if msg_type == VIFS_COMMON_ERROR:
                raise VideoError(f"relay error (body {body[:32].hex()})")
            # anything else (for example a proxy-auth reply) is logged and skipped

    async def frames(self, seconds: float) -> AsyncIterator[VideoFrame]:
        """Request video and yield frames for ``seconds``, then stop."""
        if self._writer is None:
            raise VideoError("not connected")
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        next_request = 0.0
        next_heartbeat = loop.time() + HEARTBEAT_INTERVAL
        buf = bytearray()
        try:
            while True:
                now = loop.time()
                if now >= end:
                    return
                if now >= next_request:
                    self._send(vif_command(VIF_VIDEO_START))
                    next_request = now + VIDEO_REQUEST_INTERVAL
                if now >= next_heartbeat:
                    self._send(vif_command(VIF_HEARTBEAT))
                    next_heartbeat = now + HEARTBEAT_INTERVAL
                timeout = max(0.05, min(next_request, next_heartbeat, end) - now)
                try:
                    chunk = await asyncio.wait_for(self._reader.read(65536), timeout)
                except asyncio.TimeoutError:
                    continue
                if not chunk:
                    raise VideoError("the relay closed the connection")
                self.stats.total_bytes += len(chunk)
                buf += chunk
                for msg in _split_vif(buf):
                    if self._dump is not None and len(self._dump) < 400:
                        self._dump.append(bytes(msg[:64]))
                    msg_type = msg[4]
                    self.stats.messages[msg_type] = self.stats.messages.get(msg_type, 0) + 1
                    kind = VIDEO_TYPES.get(msg_type)
                    if kind is None or len(msg) <= VIF_VIDEO_DATA_OFFSET:
                        continue
                    data = bytes(msg[VIF_VIDEO_DATA_OFFSET:])
                    self.stats.video_frames += 1
                    self.stats.video_bytes += len(data)
                    yield VideoFrame(
                        codec=kind[0],
                        keyframe=kind[1],
                        timestamp=struct.unpack_from("<I", msg, 7)[0],
                        data=data,
                    )
        finally:
            await self.close()

    async def close(self) -> None:
        """Ask the camera to stop and close the connection."""
        writer, self._writer = self._writer, None
        if writer is None:
            return
        try:
            writer.write(vif_command(VIF_VIDEO_STOP))
            await asyncio.wait_for(writer.drain(), 2)
        except (OSError, asyncio.TimeoutError):
            pass
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 2)
        except (OSError, asyncio.TimeoutError):
            pass

    def _send(self, data: bytes) -> None:
        assert self._writer is not None
        self._writer.write(data)

    async def _read_exact(self, n: int, what: str) -> bytes:
        assert self._reader is not None
        try:
            return await asyncio.wait_for(self._reader.readexactly(n), CONNECT_TIMEOUT)
        except asyncio.IncompleteReadError as err:
            raise VideoError(
                f"relay closed the connection while waiting for {what}"
                f" (got {len(err.partial)} of {n} bytes: {err.partial[:32].hex()})"
            ) from err
        except asyncio.TimeoutError as err:
            raise VideoError(f"no answer from the relay ({what})") from err


def _split_vif(buf: bytearray) -> list[bytearray]:
    """Pop complete VIF messages off the front of ``buf``."""
    out = []
    while len(buf) >= 6:
        size = struct.unpack_from("<I", buf)[0]
        if size < 6 or size > 4 * 1024 * 1024:
            raise VideoError(f"bad VIF message size {size} (data {bytes(buf[:16]).hex()})")
        if len(buf) < size:
            break
        out.append(buf[:size])
        del buf[:size]
    return out
