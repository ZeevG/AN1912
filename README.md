# Aristel AN1912 Door Intercom for Home Assistant

> **Unofficial.** This project is not affiliated with, endorsed by or supported by Aristel or LiveCloud. Use it at your own risk.

An unofficial Home Assistant integration for the Aristel AN1912 4G door intercom. It adds:

- **Open pedestrian gate** (door 1) button
- **Open vehicle gate** (door 2) button
- **Show live video** button and a **Live video** camera: a press streams the intercom's camera for 30 seconds, then stops

It talks to the same cloud as the Door Intercom phone app (`my.fun.cam.doorintercom`, the LiveCloud platform). The API was reverse engineered from the app and is not documented or supported by Aristel, so it may stop working if they change their cloud.

## Install with HACS

1. In HACS, open the menu (three dots, top right) and choose **Custom repositories**.
2. Add `https://github.com/ZeevG/AN1912` with the type **Integration**.
3. Find **Aristel AN1912 Door Intercom** in HACS, download it, and restart Home Assistant.

To install by hand instead, copy `custom_components/an1912` into your Home Assistant `config/custom_components/` folder and restart.

## Set up

1. Go to **Settings > Devices & services > Add integration** and pick **Aristel AN1912 Door Intercom**.
2. Enter the phone number you use to log in to the Door Intercom app. The country (`AU`), dialling code (`61`) and cloud server (`15.134.91.165`, "Server 4" in the app) are filled in for Australia.
3. Enter the SMS code the cloud texts you.
4. The integration looks up your intercom. If it can't read the device list, it asks for the device ID, which is the number shown under the intercom's name in the app.

## How the login is kept

The SMS login gives a 7-day auto-login token. The integration stores it in the config entry and renews the login once a day and before every gate open, saving any new token the cloud hands back, so you shouldn't need another SMS. If the cloud ever rejects the saved token, Home Assistant shows a **Reconfigure / re-authenticate** notice that sends a fresh SMS code.

## Notes

- Each button press makes 4 small HTTP requests to the cloud (renew login, get a doorbell token, log in to the doorbell service, unlock). Nothing is polled, so it uses almost no data.
- The cloud API is plain HTTP on port 8080, as the phone app uses it.
- Video only runs for 30 seconds after you press **Show live video**, because the intercom is on 4G data (about 2.5 MB per preview at 1080p). Opening the camera, dashboards and still images never start it; between previews the camera shows the last frame. Pressing the button again while a preview runs does nothing.
- Video needs `ffmpeg`, which Home Assistant OS and the container image include. It turns the intercom's H.265 stream into JPEG frames for the camera at the intercom's own rate, about 12 per second.
- Doorbell ring alerts aren't supported yet.

## Debugging

Add this to `configuration.yaml` to see each cloud call and its result code:

```yaml
logger:
  logs:
    custom_components.an1912: debug
```

`tools/an1912_cli.py` is a standalone, standard-library-only test client for the same API (`sms-request`, `sms-login`, `refresh`, `devices`, `open`, `video`). `video --device <id> --seconds 30` saves a raw H.265 clip you can open in VLC.

## Development

```sh
pip install -r requirements_test.txt
pytest
```

The tests run against a fake cloud server (`tests/fake_cloud.py`) that checks the session cookie and the request signatures.

## License

MIT. See [LICENSE](LICENSE).
