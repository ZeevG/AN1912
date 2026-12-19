"""Tests for setup, the gate buttons and token renewal."""
from datetime import timedelta

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.an1912.const import CONF_AUTO_LOGIN_TOKEN

PEDESTRIAN = "button.front_gate_intercom_open_pedestrian_gate"
VEHICLE = "button.front_gate_intercom_open_vehicle_gate"


async def _setup(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def _press(hass, entity_id):
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)


async def test_buttons_open_the_right_gate(hass: HomeAssistant, cloud, entry):
    await _setup(hass, entry)
    assert hass.states.get(PEDESTRIAN) is not None
    assert hass.states.get(VEHICLE) is not None

    await _press(hass, PEDESTRIAN)
    await _press(hass, VEHICLE)
    assert cloud.unlocks == [1, 2]


async def test_rotated_token_is_saved(hass: HomeAssistant, cloud, entry):
    await _setup(hass, entry)
    cloud.rotate_to = "tok-2"
    await _press(hass, VEHICLE)
    assert entry.data[CONF_AUTO_LOGIN_TOKEN] == "tok-2"
    # The next press must use the new token.
    await _press(hass, VEHICLE)
    assert cloud.unlocks == [2, 2]


async def test_daily_renewal(hass: HomeAssistant, cloud, entry):
    await _setup(hass, entry)
    cloud.rotate_to = "tok-3"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=25))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data[CONF_AUTO_LOGIN_TOKEN] == "tok-3"


async def test_expired_login_on_press_starts_reauth(hass: HomeAssistant, cloud, entry):
    await _setup(hass, entry)
    cloud.valid_tokens = set()
    with pytest.raises(HomeAssistantError):
        await _press(hass, PEDESTRIAN)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)
    assert cloud.unlocks == []


async def test_setup_retries_when_cloud_down(hass: HomeAssistant, entry, socket_enabled, unused_tcp_port_factory):
    hass_entry_data = {**entry.data, "host": f"127.0.0.1:{unused_tcp_port_factory()}"}
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data=hass_entry_data)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
