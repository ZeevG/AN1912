"""Config flow for the Aristel AN1912: phone number, then SMS code."""
from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST

from .api import (
    AN1912AuthError,
    AN1912Client,
    AN1912ConnectionError,
    AN1912Error,
    Device,
    Session,
    user_id_from_phone,
)
from .const import (
    CONF_AUTO_LOGIN_TOKEN,
    CONF_COUNTRY,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_DIAL_CODE,
    CONF_PHONE,
    CONF_SMS_CODE,
    CONF_USER_ID,
    DEFAULT_COUNTRY,
    DEFAULT_DIAL_CODE,
    DEFAULT_HOST,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class AN1912ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Log in by SMS code and pick the intercom."""

    VERSION = 1

    def __init__(self) -> None:
        self._host = DEFAULT_HOST
        self._country = DEFAULT_COUNTRY
        self._user_id: str | None = None
        self._session: Session | None = None
        self._devices: list[Device] = []

    def _client(self) -> AN1912Client:
        return AN1912Client(self._host)

    async def _send_sms(self) -> str | None:
        """Ask the cloud to text a code. Returns an error key or None."""
        try:
            await self._client().request_sms_code(self._user_id, self._country)
        except AN1912ConnectionError:
            return "cannot_connect"
        except AN1912Error as err:
            _LOGGER.warning("SMS request refused: %s", err)
            return "sms_failed"
        return None

    # ---- Setup -------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the phone number and send the SMS code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            self._country = user_input[CONF_COUNTRY].strip().upper()
            try:
                self._user_id = user_id_from_phone(
                    user_input[CONF_PHONE], user_input[CONF_DIAL_CODE].strip().lstrip("+")
                )
            except ValueError:
                errors[CONF_PHONE] = "invalid_phone"
            else:
                if error := await self._send_sms():
                    errors["base"] = error
                else:
                    return await self.async_step_sms()

        schema = vol.Schema(
            {
                vol.Required(CONF_PHONE): str,
                vol.Required(CONF_COUNTRY, default=DEFAULT_COUNTRY): str,
                vol.Required(CONF_DIAL_CODE, default=DEFAULT_DIAL_CODE): str,
                vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_sms(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Check the SMS code, then find the intercom."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = self._client()
            try:
                self._session = await client.login_with_sms_code(
                    self._user_id, user_input[CONF_SMS_CODE], self._country
                )
                # list_devices renews the login, which also proves the token works.
                self._session, self._devices = await client.list_devices(
                    self._user_id, self._session.auto_login_token, self._country
                )
            except AN1912AuthError:
                errors["base"] = "invalid_code"
            except AN1912ConnectionError:
                errors["base"] = "cannot_connect"
            except AN1912Error:
                _LOGGER.exception("Unexpected reply while logging in")
                errors["base"] = "unknown"
            else:
                if len(self._devices) == 1:
                    dev = self._devices[0]
                    return await self._async_create(dev.device_id, dev.name)
                return await self.async_step_device()

        return self.async_show_form(
            step_id="sms",
            data_schema=vol.Schema({vol.Required(CONF_SMS_CODE): str}),
            errors=errors,
            description_placeholders={"user_id": self._user_id or ""},
        )

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the intercom, or type its id if the list wasn't available."""
        errors: dict[str, str] = {}
        if user_input is not None:
            device_id = str(user_input[CONF_DEVICE_ID]).strip()
            if not device_id.isdigit():
                errors[CONF_DEVICE_ID] = "invalid_device"
            else:
                names = {d.device_id: d.name for d in self._devices}
                return await self._async_create(device_id, names.get(device_id))

        if self._devices:
            schema = vol.Schema(
                {
                    vol.Required(CONF_DEVICE_ID): vol.In(
                        {d.device_id: f"{d.name} ({d.device_id})" for d in self._devices}
                    )
                }
            )
        else:
            schema = vol.Schema({vol.Required(CONF_DEVICE_ID): str})
        return self.async_show_form(
            step_id="device" if self._devices else "device_manual",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_device_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Same as the device step, with text that explains where to find the id."""
        return await self.async_step_device(user_input)

    async def _async_create(self, device_id: str, name: str | None) -> ConfigFlowResult:
        await self.async_set_unique_id(f"{self._user_id}_{device_id}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=name or f"AN1912 {device_id}",
            data={
                CONF_HOST: self._host,
                CONF_COUNTRY: self._country,
                CONF_USER_ID: self._user_id,
                CONF_AUTO_LOGIN_TOKEN: self._session.auto_login_token,
                CONF_DEVICE_ID: device_id,
                CONF_DEVICE_NAME: name,
            },
        )

    # ---- Reauth (saved token expired) ---------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start a new SMS login for an existing entry."""
        self._host = entry_data.get(CONF_HOST, DEFAULT_HOST)
        self._country = entry_data.get(CONF_COUNTRY, DEFAULT_COUNTRY)
        self._user_id = entry_data[CONF_USER_ID]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Send a new SMS code when the user is ready."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if error := await self._send_sms():
                errors["base"] = error
            else:
                return await self.async_step_reauth_sms()
        return self.async_show_form(
            step_id="reauth_confirm",
            errors=errors,
            description_placeholders={"user_id": self._user_id or ""},
        )

    async def async_step_reauth_sms(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Check the new code and save the new token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                session = await self._client().login_with_sms_code(
                    self._user_id, user_input[CONF_SMS_CODE], self._country
                )
            except AN1912AuthError:
                errors["base"] = "invalid_code"
            except AN1912ConnectionError:
                errors["base"] = "cannot_connect"
            except AN1912Error:
                _LOGGER.exception("Unexpected reply while logging in")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(),
                    data_updates={CONF_AUTO_LOGIN_TOKEN: session.auto_login_token},
                )
        return self.async_show_form(
            step_id="reauth_sms",
            data_schema=vol.Schema({vol.Required(CONF_SMS_CODE): str}),
            errors=errors,
            description_placeholders={"user_id": self._user_id or ""},
        )
