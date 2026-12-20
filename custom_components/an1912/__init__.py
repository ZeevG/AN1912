"""The Aristel AN1912 door intercom integration."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval

from .api import AN1912AuthError, AN1912Client, AN1912ConnectionError, AN1912Error, Session
from .preview import VideoPreview
from .const import (
    CONF_AUTO_LOGIN_TOKEN,
    CONF_USER_ID,
    DEFAULT_HOST,
    TOKEN_RENEW_INTERVAL_HOURS,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BUTTON, Platform.CAMERA]


@dataclass
class AN1912Data:
    """Runtime state for one config entry."""

    client: AN1912Client
    preview: VideoPreview
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


type AN1912ConfigEntry = ConfigEntry[AN1912Data]


def save_session(hass: HomeAssistant, entry: AN1912ConfigEntry, session: Session) -> None:
    """Store a rotated auto-login token so the next renewal uses it."""
    if session.auto_login_token != entry.data[CONF_AUTO_LOGIN_TOKEN]:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_AUTO_LOGIN_TOKEN: session.auto_login_token}
        )


async def async_renew(hass: HomeAssistant, entry: AN1912ConfigEntry) -> None:
    """Renew the login with the saved token and save any new token."""
    data = entry.runtime_data
    async with data.lock:
        session = await data.client.renew(
            entry.data[CONF_USER_ID], entry.data[CONF_AUTO_LOGIN_TOKEN]
        )
        save_session(hass, entry, session)


async def async_setup_entry(hass: HomeAssistant, entry: AN1912ConfigEntry) -> bool:
    """Set up the intercom from a config entry."""
    entry.runtime_data = AN1912Data(
        client=AN1912Client(entry.data.get(CONF_HOST, DEFAULT_HOST)),
        preview=VideoPreview(hass, entry),
    )

    try:
        await async_renew(hass, entry)
    except AN1912AuthError as err:
        raise ConfigEntryAuthFailed("The saved login has expired. Log in again with an SMS code.") from err
    except AN1912ConnectionError as err:
        raise ConfigEntryNotReady(f"Can't reach the intercom cloud: {err}") from err
    except AN1912Error as err:
        raise ConfigEntryNotReady(str(err)) from err

    async def _scheduled_renew(_now) -> None:
        try:
            await async_renew(hass, entry)
        except AN1912AuthError:
            _LOGGER.warning("AN1912 login expired; asking to log in again")
            entry.async_start_reauth(hass)
        except AN1912Error as err:
            # Try again at the next interval; the token lasts 7 days.
            _LOGGER.warning("Couldn't renew the AN1912 login: %s", err)

    entry.async_on_unload(
        async_track_time_interval(
            hass, _scheduled_renew, timedelta(hours=TOKEN_RENEW_INTERVAL_HOURS)
        )
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AN1912ConfigEntry) -> bool:
    """Unload a config entry."""
    await entry.runtime_data.preview.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
