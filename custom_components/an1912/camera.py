"""Camera entity for the AN1912 video preview.

It never opens the intercom's video by itself: the "Show live video" button
starts a 30-second preview, and this entity shows its frames. Between
previews it shows the last frame.
"""
from __future__ import annotations

from aiohttp import web

from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AN1912ConfigEntry
from .const import CONF_DEVICE_ID, CONF_DEVICE_NAME, DOMAIN, PREVIEW_FPS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AN1912ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the preview camera."""
    async_add_entities([AN1912PreviewCamera(entry)])


class AN1912PreviewCamera(Camera):
    """Shows frames from the most recent video preview."""

    _attr_has_entity_name = True
    _attr_translation_key = "preview"
    _attr_frame_interval = 1 / PREVIEW_FPS

    def __init__(self, entry: AN1912ConfigEntry) -> None:
        super().__init__()
        self._entry = entry
        self._preview = entry.runtime_data.preview
        device_id = entry.data[CONF_DEVICE_ID]
        self._attr_unique_id = f"{device_id}_preview"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.data.get(CONF_DEVICE_NAME) or "AN1912 intercom",
            manufacturer="Aristel",
            model="AN1912",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._preview.add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def is_streaming(self) -> bool:
        return self._preview.active

    @property
    def extra_state_attributes(self) -> dict:
        return {"preview_running": self._preview.active}

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return the latest frame. Never starts the video."""
        return self._preview.latest_jpeg

    async def handle_async_mjpeg_stream(
        self, request: web.Request
    ) -> web.StreamResponse | None:
        """Serve the latest frames as MJPEG. Never starts the video."""
        return await self.handle_async_still_stream(request, self.frame_interval)
