"""Tests for the cloud client."""
import pytest

from custom_components.an1912.api import (
    AN1912AuthError,
    AN1912Client,
    AN1912ConnectionError,
    user_id_from_phone,
)

from .fake_cloud import DEVICE_ID, SMS_CODE, USER_ID


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("0412 345 678", "61412345678"),
        ("412345678", "61412345678"),
        ("+61 412 345 678", "61412345678"),
        ("61412345678", "61412345678"),
    ],
)
def test_user_id_from_phone(phone, expected):
    assert user_id_from_phone(phone, "61") == expected


async def test_sms_login_and_open(cloud):
    client = AN1912Client(cloud.host)
    await client.request_sms_code(USER_ID, "AU")
    assert cloud.sms_sent == [USER_ID]

    session = await client.login_with_sms_code(USER_ID, SMS_CODE, "AU")
    assert session.auto_login_token == "tok-1"
    assert session.lc_sess_key == "S" * 28

    # Session cookie from an IP host must be kept, and the signature must match.
    await client.open_door(USER_ID, "tok-1", DEVICE_ID, 2)
    await client.open_door(USER_ID, "tok-1", DEVICE_ID, 1)
    assert cloud.unlocks == [2, 1]


async def test_bad_sms_code(cloud):
    with pytest.raises(AN1912AuthError):
        await AN1912Client(cloud.host).login_with_sms_code(USER_ID, "000000", "AU")


async def test_expired_token(cloud):
    with pytest.raises(AN1912AuthError):
        await AN1912Client(cloud.host).open_door(USER_ID, "old", DEVICE_ID, 1)
    assert cloud.unlocks == []


async def test_rotated_token_is_returned(cloud):
    cloud.rotate_to = "tok-2"
    session = await AN1912Client(cloud.host).renew(USER_ID, "tok-1")
    assert session.auto_login_token == "tok-2"


async def test_device_list(cloud):
    _, devices = await AN1912Client(cloud.host).list_devices(USER_ID, "tok-1", "AU")
    assert [(d.device_id, d.name) for d in devices] == [(DEVICE_ID, "Front gate intercom")]


async def test_device_list_unavailable(cloud):
    cloud.device_list_works = False
    session, devices = await AN1912Client(cloud.host).list_devices(USER_ID, "tok-1", "AU")
    assert devices == []
    assert session.auto_login_token == "tok-1"


async def test_unreachable(socket_enabled, unused_tcp_port_factory):
    with pytest.raises(AN1912ConnectionError):
        await AN1912Client(f"127.0.0.1:{unused_tcp_port_factory()}").renew(USER_ID, "tok-1")
