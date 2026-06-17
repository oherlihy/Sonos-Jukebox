# Sonos Jukebox

Local iPad-friendly Sonos jukebox for kids.

- Port: `5052`
- Song source: live Sonos playlist named `Jukebox`
- Room source: fixed Sonos IP map in `data/rooms.json`
- Safety model: the browser can only request song IDs from the live `Jukebox` playlist; the backend never accepts free-form searches or arbitrary room names. Volume is clamped to 5-50.

## Setup

Create your local room config from the example:

```bash
cp data/rooms.example.json data/rooms.json
```

Edit `data/rooms.json` with the room names and Sonos speaker IPs you want to expose. This file is ignored by git so local network details do not get published.

Optional local UI settings can be copied the same way:

```bash
cp data/settings.example.json data/settings.json
```

You can also configure the app with environment variables:

- `JUKEBOX_ROOMS_PATH`
- `JUKEBOX_SETTINGS_PATH`
- `JUKEBOX_PLAY_COUNTS_PATH`
- `JUKEBOX_DEFAULT_ROOM`
- `JUKEBOX_PLAYLIST`
- `JUKEBOX_TITLE`
- `JUKEBOX_HEADER_IMAGE`
- `JUKEBOX_VOLUME_MIN`
- `JUKEBOX_VOLUME_DEFAULT`
- `JUKEBOX_VOLUME_MAX`
- `SONOS_BIN`

Run locally:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/waitress-serve --listen=0.0.0.0:5052 app:app
```
