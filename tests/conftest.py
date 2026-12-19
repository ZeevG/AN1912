"""Fixtures for AN1912 tests."""
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.an1912.const import (
    CONF_AUTO_LOGIN_TOKEN,
    CONF_COUNTRY,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_USER_ID,
    DOMAIN,
)

from .fake_cloud import DEVICE_ID, USER_ID, FakeCloud

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def cloud(aiohttp_server, socket_enabled):
    fake = FakeCloud()
    server = await aiohttp_server(fake.app)
    fake.host = f"127.0.0.1:{server.port}"
    return fake


@pytest.fixture
def entry(cloud):
    return MockConfigEntry(
        domain=DOMAIN,
        title="Front gate intercom",
        unique_id=f"{USER_ID}_{DEVICE_ID}",
        data={
            "host": cloud.host,
            CONF_COUNTRY: "AU",
            CONF_USER_ID: USER_ID,
            CONF_AUTO_LOGIN_TOKEN: "tok-1",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Front gate intercom",
        },
    )
