"""Tests for the config flow."""
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.an1912.const import CONF_AUTO_LOGIN_TOKEN, CONF_DEVICE_ID, DOMAIN

from .fake_cloud import DEVICE_ID, SMS_CODE, USER_ID


async def _start(hass, cloud):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"phone": "0412 345 678", "country": "AU", "dial_code": "61", "host": cloud.host},
    )


async def test_full_flow_discovers_device(hass: HomeAssistant, cloud):
    result = await _start(hass, cloud)
    assert result["step_id"] == "sms"
    assert cloud.sms_sent == [USER_ID]

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"sms_code": "999999"})
    assert result["errors"] == {"base": "invalid_code"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"sms_code": SMS_CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Front gate intercom"
    assert result["data"][CONF_DEVICE_ID] == DEVICE_ID
    assert result["data"][CONF_AUTO_LOGIN_TOKEN] == "tok-1"
    assert result["result"].unique_id == f"{USER_ID}_{DEVICE_ID}"


async def test_flow_manual_device_when_list_unavailable(hass: HomeAssistant, cloud):
    cloud.device_list_works = False
    result = await _start(hass, cloud)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"sms_code": SMS_CODE})
    assert result["step_id"] == "device_manual"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"device_id": "abc"})
    assert result["errors"] == {"device_id": "invalid_device"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"device_id": DEVICE_ID})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_ID] == DEVICE_ID


async def test_flow_pick_from_several(hass: HomeAssistant, cloud):
    cloud.devices.append({"dev_id": 42, "dev_name": "Back door"})
    result = await _start(hass, cloud)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"sms_code": SMS_CODE})
    assert result["step_id"] == "device"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"device_id": "42"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Back door"


async def test_flow_cannot_connect(hass: HomeAssistant, socket_enabled, unused_tcp_port_factory):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"phone": "0412345678", "country": "AU", "dial_code": "61",
         "host": f"127.0.0.1:{unused_tcp_port_factory()}"},
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth(hass: HomeAssistant, cloud, entry):
    entry.add_to_hass(hass)
    cloud.valid_tokens = set()  # saved token has expired
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1 and flows[0]["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    assert result["step_id"] == "reauth_sms"

    cloud.valid_tokens = {"tok-1"}
    entry_data = dict(entry.data)
    hass.config_entries.async_update_entry(entry, data={**entry_data, CONF_AUTO_LOGIN_TOKEN: "dead"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"sms_code": SMS_CODE})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_AUTO_LOGIN_TOKEN] == "tok-1"
    assert entry.state is config_entries.ConfigEntryState.LOADED
