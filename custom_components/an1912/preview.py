"""Short on-demand video previews, turned into JPEG frames with ffmpeg.

The intercom runs on 4G data, so video only flows while a preview is
running: a button press or opening the camera's live view starts one, it
stops by itself after PREVIEW_SECONDS, and nothing else (dashboard cards,
the camera's still image) ever opens the stream. The last frame stays as the camera's still image.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import time

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .api import AN1912AuthError, AN1912Error
from .const import (
    CONF_AUTO_LOGIN_TOKEN,
    CONF_COUNTRY,
    CONF_DEVICE_ID,
    CONF_USER_ID,
    DEFAULT_COUNTRY,
    PREVIEW_SECONDS,
)
from .video import RELAY_PORT, RelayTarget, VideoError, VideoSession

_LOGGER = logging.getLogger(__name__)

JPEG_END = b"\xff\xd9"


class VideoPreview:
    """Runs at most one preview at a time for a config entry."""

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self._hass = hass
        self._entry = entry
        self._task: asyncio.Task | None = None
        self._listeners: list[Callable[[], None]] = []
        self.latest_jpeg: bytes | None = None
        self.last_frame_time: float | None = None
        self.ends_at: float | None = None
        self._started = 0.0
        self._running = False
        self.relay_port = RELAY_PORT

    @property
    def active(self) -> bool:
        return self._running

    @callback
    def add_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    async def start(self, seconds: float = PREVIEW_SECONDS) -> None:
        """Connect to the camera and stream in the background.

        Returns once the relay accepted the connection, so errors reach the
        button press. Does nothing if a preview is already running.
        """
        if self._running:
            _LOGGER.debug("Video preview already running")
            return
        self._running = True  # also blocks a second press while connecting
        try:
            session = await self._connect()
        except BaseException:
            self._running = False
            raise
        self.ends_at = time.monotonic() + seconds
        self._started = time.time()
        self._task = self._entry.async_create_background_task(
            self._hass, self._run(session, seconds), "an1912 video preview"
        )
        self._notify()

    @property
    def has_fresh_frame(self) -> bool:
        """True once the current (or last) preview has produced a frame."""
        return self.last_frame_time is not None and self.last_frame_time >= self._started

    async def wait_for_frame(self, timeout: float) -> None:
        """Wait until the running preview shows its first frame, or it ends."""
        deadline = time.monotonic() + timeout
        while self._running and not self.has_fresh_frame and time.monotonic() < deadline:
            await asyncio.sleep(0.2)

    async def stop(self) -> None:
        """Stop a running preview (used on unload)."""
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _connect(self) -> VideoSession:
        # Imported here to avoid a circular import with __init__.
        from . import save_session

        entry = self._entry
        data = entry.runtime_data
        async with data.lock:
            try:
                session, dev = await data.client.video_login(
                    entry.data[CONF_USER_ID],
                    entry.data[CONF_AUTO_LOGIN_TOKEN],
                    entry.data.get(CONF_COUNTRY, DEFAULT_COUNTRY),
                    entry.data[CONF_DEVICE_ID],
                )
            except AN1912AuthError as err:
                entry.async_start_reauth(self._hass)
                raise HomeAssistantError(
                    "The intercom login has expired. Log in again from the notification."
                ) from err
            except AN1912Error as err:
                raise HomeAssistantError(f"Couldn't start the video: {err}") from err
            save_session(self._hass, entry, session)
            try:
                target = RelayTarget.from_dev_list_entry(dev, self.relay_port)
            except (KeyError, TypeError, ValueError) as err:
                raise HomeAssistantError(
                    f"The intercom's video details are missing from the cloud ({err})"
                ) from err
            video = VideoSession(target, session.user_id, session.lc_sess_key + "\n")
            try:
                await video.connect()
            except VideoError as err:
                await video.close()
                raise HomeAssistantError(f"Couldn't start the video: {err}") from err
        return video

    async def _run(self, video: VideoSession, seconds: float) -> None:
        ffmpeg: asyncio.subprocess.Process | None = None
        reader: asyncio.Task | None = None
        try:
            async for frame in video.frames(seconds):
                if ffmpeg is None:
                    ffmpeg = await self._start_ffmpeg(frame.codec)
                    reader = asyncio.create_task(self._read_jpegs(ffmpeg))
                if ffmpeg.stdin is None or ffmpeg.stdin.is_closing():
                    break
                ffmpeg.stdin.write(frame.data)
                await ffmpeg.stdin.drain()
        except VideoError as err:
            _LOGGER.warning("Video preview ended early: %s", err)
        except (BrokenPipeError, ConnectionResetError):
            _LOGGER.warning("ffmpeg stopped during the video preview")
        finally:
            await video.close()
            stats = video.stats
            _LOGGER.debug(
                "Preview done: %s frames, %s bytes received",
                stats.video_frames,
                stats.total_bytes,
            )
            if ffmpeg is not None:
                if ffmpeg.stdin and not ffmpeg.stdin.is_closing():
                    ffmpeg.stdin.close()
                try:
                    await asyncio.wait_for(ffmpeg.wait(), 10)
                except asyncio.TimeoutError:
                    ffmpeg.kill()
            if reader is not None:
                try:
                    await asyncio.wait_for(reader, 5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    reader.cancel()
            self.ends_at = None
            self._running = False
            self._notify()

    async def _start_ffmpeg(self, codec: str) -> asyncio.subprocess.Process:
        binary = "ffmpeg"
        try:
            from homeassistant.components.ffmpeg import get_ffmpeg_manager

            binary = get_ffmpeg_manager(self._hass).binary
        except Exception:  # noqa: BLE001 - ffmpeg integration not loaded
            pass
        return await asyncio.create_subprocess_exec(
            binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-use_wallclock_as_timestamps",
            "1",
            "-f",
            codec,
            "-i",
            "pipe:0",
            "-fps_mode",
            "passthrough",  # one JPEG per intercom frame, no duplicates
            "-q:v",
            "5",
            "-f",
            "image2pipe",
            "-c:v",
            "mjpeg",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

    async def _read_jpegs(self, ffmpeg: asyncio.subprocess.Process) -> None:
        assert ffmpeg.stdout is not None
        buf = bytearray()
        while chunk := await ffmpeg.stdout.read(65536):
            buf += chunk
            for jpeg in split_jpegs(buf):
                first = not self.has_fresh_frame
                self.latest_jpeg = jpeg
                self.last_frame_time = time.time()
                if first:
                    self._notify()


def split_jpegs(buf: bytearray) -> list[bytes]:
    """Pop complete JPEG images (SOI..EOI) off the front of ``buf``.

    0xFFD9 can't occur inside JPEG entropy data (0xFF is byte-stuffed), and
    ffmpeg's mjpeg encoder writes no embedded thumbnails, so the first EOI
    ends the image.
    """
    out = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            buf.clear()
            break
        end = buf.find(JPEG_END, start + 2)
        if end < 0:
            del buf[:start]
            break
        out.append(bytes(buf[start : end + 2]))
        del buf[: end + 2]
    return out
