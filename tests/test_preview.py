"""End-to-end test of the video preview: button -> fake relay -> ffmpeg -> camera."""
import asyncio
import shutil
import struct
import subprocess

import pytest

from homeassistant.core import HomeAssistant

from custom_components.an1912 import video as v

from .fake_cloud import USER_ID

BUTTON = "button.front_gate_intercom_show_live_video"
CAMERA = "camera.front_gate_intercom_live_video"

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _sample_hevc() -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
         "-t", "4", "-c:v", "libx265", "-x265-params", "log-level=none", "-f", "hevc", "pipe:1"],
        check=True, capture_output=True,
    ).stdout


class Relay:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.user_name = b""
        self.requests: list[int] = []

    async def handle(self, reader, writer):
        header = await reader.readexactly(18)
        _, length, _, _ = v.parse_vifs_header(header)
        body = await reader.readexactly(length)
        self.user_name = body[4:28].rstrip(b"\0")
        writer.write(struct.pack("<HHHIII", 2, 1, 10, 8, 1, 0xFFFFFFFF) + struct.pack("<iI", 0, 0))
        sent = False
        try:
            while True:
                size, ctype, _ = struct.unpack("<IBB", await reader.readexactly(6))
                self.requests.append(ctype)
                if ctype == v.VIF_VIDEO_START and not sent:
                    sent = True
                    for i in range(0, len(self.payload), 2000):
                        chunk = self.payload[i : i + 4000]
                        writer.write(struct.pack("<IBBBII", 15 + len(chunk), 0x81, 0, 1, i, 0) + chunk)
                        await writer.drain()
                        await asyncio.sleep(0.05)
                if ctype == v.VIF_VIDEO_STOP:
                    break
        except asyncio.IncompleteReadError:
            pass
        writer.close()


async def test_button_runs_a_short_preview(hass: HomeAssistant, cloud, entry, socket_enabled):
    relay = Relay(_sample_hevc())
    server = await asyncio.start_server(relay.handle, "127.0.0.1", 0)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    preview = entry.runtime_data.preview
    preview.relay_port = server.sockets[0].getsockname()[1]

    assert hass.states.get(CAMERA).state == "idle"
    assert preview.latest_jpeg is None

    await hass.services.async_call("button", "press", {"entity_id": BUTTON}, blocking=True)
    assert preview.active
    assert hass.states.get(CAMERA).state == "streaming"
    # a second press while running doesn't open another session
    await hass.services.async_call("button", "press", {"entity_id": BUTTON}, blocking=True)

    for _ in range(100):
        if preview.latest_jpeg:
            break
        await asyncio.sleep(0.1)
    assert preview.latest_jpeg and preview.latest_jpeg.startswith(b"\xff\xd8")
    assert relay.user_name == ("@:" + USER_ID).encode()

    await preview.stop()
    await hass.async_block_till_done()
    assert not preview.active
    assert hass.states.get(CAMERA).state == "idle"
    assert relay.requests[0] == v.VIF_VIDEO_START
    server.close()


async def test_opening_live_view_starts_preview(
    hass: HomeAssistant, cloud, entry, socket_enabled, hass_client
):
    relay = Relay(_sample_hevc())
    server = await asyncio.start_server(relay.handle, "127.0.0.1", 0)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    preview = entry.runtime_data.preview
    preview.relay_port = server.sockets[0].getsockname()[1]
    client = await hass_client()

    # a still image (dashboard card) never opens the video
    resp = await client.get(f"/api/camera_proxy/{CAMERA}")
    assert not preview.active
    assert not relay.requests

    # the popup's live view asks for MJPEG, which starts a preview
    resp = await client.get(f"/api/camera_proxy_stream/{CAMERA}")
    assert resp.status == 200
    first = await asyncio.wait_for(resp.content.read(20000), 10)
    assert b"--frameboundary" in first and b"\xff\xd8" in first
    assert preview.active
    assert relay.requests[0] == v.VIF_VIDEO_START
    resp.close()

    await preview.stop()
    await hass.async_block_till_done()
    server.close()
