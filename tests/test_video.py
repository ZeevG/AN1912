"""Tests for the relay video client against a fake relay."""
import asyncio
import hashlib
import struct

import pytest

from custom_components.an1912 import video as v
from custom_components.an1912.aes import aes128_ecb_encrypt

USER_ID = "61400000000"
SESS_KEY = "abcdefghijklmnopqrstuvwxyz12"
DEVICE_ID = 1905000000
SERIAL = "CN22000000000000"
NVS_ID = 2048001


def test_aes_known_answer():
    # FIPS-197 appendix C.1
    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    out = aes128_ecb_encrypt(key, bytes.fromhex("00112233445566778899aabbccddeeff"))
    assert out.hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"


def _decrypt_ticket(ticket: bytes, secret: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key = hashlib.md5(secret.encode()).digest()
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return dec.update(ticket) + dec.finalize()


def test_ticket_layout():
    ticket = v.build_ticket(SESS_KEY + "\n", DEVICE_ID, SERIAL, now=1700000000)
    plain = _decrypt_ticket(ticket, SESS_KEY + "\n")
    assert struct.unpack_from("<II", plain) == (DEVICE_ID, 1700000000)
    assert plain[8:40] == SERIAL.encode().ljust(32, b"\0")
    assert plain[40:48] == b"NVS2.0\0\0"


def test_user_name():
    assert v.relay_user_name(USER_ID, shared=True) == "@:" + USER_ID
    assert v.relay_user_name(USER_ID, shared=False) == "@:" + USER_ID + ":!"


def test_connect_request_layout():
    ticket = bytes(range(48))
    msg = v.connect_request(NVS_ID, "@:" + USER_ID, ticket)
    assert len(msg) == 18 + 0x4C
    assert struct.unpack_from("<HHHI", msg) == (2, 1, 9, 0x4C)
    assert struct.unpack_from("<I", msg, 14)[0] == 0xFFFFFFFF
    assert struct.unpack_from("<I", msg, 18)[0] == NVS_ID
    assert msg[22:46].rstrip(b"\0") == ("@:" + USER_ID).encode()
    assert msg[46:] == ticket


class FakeRelay:
    """Accepts one camera connection and streams a few H.265 frames."""

    def __init__(self, result: int = 0) -> None:
        self.result = result
        self.requests: list[int] = []
        self.connect_body = b""

    async def handle(self, reader, writer):
        header = await reader.readexactly(18)
        msg_type, length, _, _ = v.parse_vifs_header(header)
        assert msg_type == 9
        self.connect_body = await reader.readexactly(length)
        reply = struct.pack("<iII", self.result, 0, 0)
        writer.write(struct.pack("<HHHIII", 2, 1, 10, len(reply), 1, 0xFFFFFFFF) + reply)
        await writer.drain()
        if self.result:
            writer.close()
            return
        try:
            while True:
                cmd = await reader.readexactly(6)
                size, ctype, _ = struct.unpack("<IBB", cmd)
                assert size == 6
                self.requests.append(ctype)
                if ctype == v.VIF_VIDEO_START:
                    for i in range(3):
                        frame_type = v.VIF_H265_KEY if i == 0 else v.VIF_H265_OTHER
                        payload = b"\x00\x00\x00\x01" + bytes([i]) * 20
                        msg = struct.pack("<IBBBI", 15 + len(payload), frame_type, 0, 0, 1000 + i)
                        msg += b"\0" * 4 + payload
                        # also send an unrelated message in between
                        writer.write(msg + struct.pack("<IBB", 6, 0x0B, 0))
                    await writer.drain()
                if ctype == v.VIF_VIDEO_STOP:
                    break
        except asyncio.IncompleteReadError:
            pass
        writer.close()


async def _run(relay: FakeRelay, seconds: float):
    server = await asyncio.start_server(relay.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    target = v.RelayTarget(DEVICE_ID, SERIAL, NVS_ID, "127.0.0.1", shared=True, relay_port=port)
    session = v.VideoSession(target, USER_ID, SESS_KEY + "\n")
    frames = []
    try:
        await session.connect()
        async for frame in session.frames(seconds):
            frames.append(frame)
    finally:
        server.close()
    return session, frames


async def test_session_streams_frames(socket_enabled):
    relay = FakeRelay()
    session, frames = await _run(relay, 0.3)
    assert len(frames) == 3
    assert frames[0].codec == "hevc" and frames[0].keyframe
    assert not frames[1].keyframe
    assert frames[0].timestamp == 1000
    assert frames[0].data.startswith(b"\x00\x00\x00\x01")
    assert session.stats.messages[0x0B] == 3
    # the ticket in the connect request decrypts to the right device
    plain = _decrypt_ticket(relay.connect_body[28:], SESS_KEY + "\n")
    assert struct.unpack_from("<I", plain)[0] == DEVICE_ID
    await asyncio.sleep(0.05)
    assert relay.requests[0] == v.VIF_VIDEO_START
    assert relay.requests[-1] == v.VIF_VIDEO_STOP


async def test_session_refused(socket_enabled):
    with pytest.raises(v.VideoError, match="-606"):
        await _run(FakeRelay(result=-606), 0.3)
