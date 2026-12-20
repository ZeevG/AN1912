"""Constants for the Aristel AN1912 integration."""

DOMAIN = "an1912"

CONF_PHONE = "phone"
CONF_COUNTRY = "country"
CONF_DIAL_CODE = "dial_code"
CONF_SMS_CODE = "sms_code"
CONF_USER_ID = "user_id"
CONF_AUTO_LOGIN_TOKEN = "auto_login_token"
CONF_DEVICE_ID = "device_id"
CONF_DEVICE_NAME = "device_name"

# "SERVER 4" (Australia) in the Door Intercom app, seen in a live capture.
DEFAULT_HOST = "15.134.91.165"
DEFAULT_COUNTRY = "AU"
DEFAULT_DIAL_CODE = "61"

LOCK_PEDESTRIAN = 1
LOCK_VEHICLE = 2

# login_auto keeps the session alive without a new SMS. The token is issued
# for 7 days, so renewing once a day leaves plenty of margin.
TOKEN_RENEW_INTERVAL_HOURS = 24

# Video preview: how long one button press streams for (the intercom is on
# 4G data, so video never runs unattended).
PREVIEW_SECONDS = 30
# Every frame the intercom sends (about 12 per second) is passed on; this is
# only how often the camera's MJPEG stream checks for a new one.
PREVIEW_FPS = 15
