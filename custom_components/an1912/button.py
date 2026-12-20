"""Gate buttons for the Aristel AN1912."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AN1912ConfigEntry, save_session
from .api import AN1912AuthError, AN1912Error
from .const import (
    CONF_AUTO_LOGIN_TOKEN,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_USER_ID,
    DOMAIN,
    LOCK_PEDESTRIAN,
    LOCK_VEHICLE,
)


@dataclass(frozen=True, kw_only=True)
class GateButtonDescription(ButtonEntityDescription):
    """A button that opens one of the intercom's two relays."""

    lock_id: int


BUTTONS = (
    GateButtonDescription(
        key="open_pedestrian_gate",
        translation_key="open_pedestrian_gate",
        icon="mdi:gate-open",
        lock_id=LOCK_PEDESTRIAN,
    ),
    GateButtonDescription(
        key="open_vehicle_gate",
        translation_key="open_vehicle_gate",
        icon="mdi:boom-gate-up",
        lock_id=LOCK_VEHICLE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AN1912ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the two gate buttons."""
    async_add_entities(
        [*(AN1912GateButton(entry, desc) for desc in BUTTONS), AN1912VideoButton(entry)]
    )


def _device_info(entry: AN1912ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.data[CONF_DEVICE_ID])},
        name=entry.data.get(CONF_DEVICE_NAME) or "AN1912 intercom",
        manufacturer="Aristel",
        model="AN1912",
    )


class AN1912VideoButton(ButtonEntity):
    """Starts a 30-second live video preview on the camera entity."""

    _attr_has_entity_name = True
    _attr_translation_key = "start_video"
    _attr_icon = "mdi:cctv"

    def __init__(self, entry: AN1912ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.data[CONF_DEVICE_ID]}_start_video"
        self._attr_device_info = _device_info(entry)

    async def async_press(self) -> None:
        """Start the preview. It stops by itself after 30 seconds."""
        await self._entry.runtime_data.preview.start()


class AN1912GateButton(ButtonEntity):
    """Opens a gate when pressed."""

    _attr_has_entity_name = True
    entity_description: GateButtonDescription

    def __init__(self, entry: AN1912ConfigEntry, description: GateButtonDescription) -> None:
        self.entity_description = description
        self._entry = entry
        device_id = entry.data[CONF_DEVICE_ID]
        self._attr_unique_id = f"{device_id}_{description.key}"
        self._attr_device_info = _device_info(entry)

    async def async_press(self) -> None:
        """Send the open command for this gate."""
        entry = self._entry
        data = entry.runtime_data
        async with data.lock:
            try:
                session = await data.client.open_door(
                    entry.data[CONF_USER_ID],
                    entry.data[CONF_AUTO_LOGIN_TOKEN],
                    entry.data[CONF_DEVICE_ID],
                    self.entity_description.lock_id,
                )
            except AN1912AuthError as err:
                entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "The intercom login has expired. Log in again from the notification."
                ) from err
            except AN1912Error as err:
                raise HomeAssistantError(f"Couldn't open the gate: {err}") from err
            save_session(self.hass, entry, session)
