import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request, send_from_directory
from soco import SoCo

APP_DIR = Path(__file__).resolve().parent
ROOMS_PATH = Path(os.environ.get("JUKEBOX_ROOMS_PATH", APP_DIR / "data" / "rooms.json"))
SETTINGS_PATH = Path(os.environ.get("JUKEBOX_SETTINGS_PATH", APP_DIR / "data" / "settings.json"))
PLAY_COUNTS_PATH = Path(os.environ.get("JUKEBOX_PLAY_COUNTS_PATH", APP_DIR / "data" / "play_counts.json"))
SONOS_BIN = os.environ.get("SONOS_BIN", "sonos")
DEFAULT_ROOM_ID = os.environ.get("JUKEBOX_DEFAULT_ROOM", "kitchen")
PLAYLIST_NAME = os.environ.get("JUKEBOX_PLAYLIST", "Jukebox")
VOLUME_MIN = int(os.environ.get("JUKEBOX_VOLUME_MIN", "5"))
VOLUME_DEFAULT = int(os.environ.get("JUKEBOX_VOLUME_DEFAULT", "20"))
VOLUME_MAX = int(os.environ.get("JUKEBOX_VOLUME_MAX", "50"))
COMMAND_TIMEOUT = 12
PLAY_DEBOUNCE_SECONDS = 2.5
SONG_COLORS = [
    "#d9822b",
    "#f36f8f",
    "#f2a23a",
    "#46a987",
    "#3b82c4",
    "#9167c9",
    "#d45b4f",
    "#4e7a50",
    "#20845d",
    "#c96b38",
]

app = Flask(__name__)
last_play_at = 0.0
play_counts_lock = threading.Lock()


def load_settings() -> dict[str, Any]:
    settings = {
        "title": os.environ.get("JUKEBOX_TITLE", "Kids Jukebox"),
        "header_image": os.environ.get("JUKEBOX_HEADER_IMAGE", ""),
    }
    if SETTINGS_PATH.exists():
        with SETTINGS_PATH.open(encoding="utf-8") as handle:
            local_settings = json.load(handle)
        settings.update({key: value for key, value in local_settings.items() if value is not None})
    return settings


def stable_song_id(raw: str) -> str:
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def sonos_device(ip: str) -> SoCo:
    return SoCo(ip)


def playlist_source_device() -> SoCo:
    return sonos_device(str(load_room(DEFAULT_ROOM_ID)["ip"]))


def find_playlist(device: SoCo):
    playlists = device.get_sonos_playlists(complete_result=True)
    for playlist in playlists:
        if str(getattr(playlist, "title", "")).casefold() == PLAYLIST_NAME.casefold():
            return playlist
    return None


def playlist_tracks() -> list[Any]:
    source = playlist_source_device()
    playlist = find_playlist(source)
    if playlist is None:
        raise RuntimeError(f'Sonos playlist "{PLAYLIST_NAME}" was not found.')

    tracks: list[Any] = []
    start = 0
    while True:
        page = source.music_library.browse(
            playlist,
            start=start,
            max_items=100,
            full_album_art_uri=True,
        )
        tracks.extend(page)
        total = int(getattr(page, "total_matches", len(tracks)) or len(tracks))
        if len(tracks) >= total or len(page) == 0:
            return tracks
        start += len(page)


def song_from_playlist_item(item: Any, index: int) -> dict[str, Any]:
    uri = ""
    resources = list(getattr(item, "resources", []) or [])
    if resources:
        uri = str(getattr(resources[0], "uri", "") or "")
    item_id = str(getattr(item, "item_id", "") or uri or getattr(item, "title", ""))
    album_art = str(getattr(item, "album_art_uri", "") or "")
    return {
        "id": stable_song_id(item_id),
        "title": str(getattr(item, "title", "") or "Untitled"),
        "artist": str(getattr(item, "creator", "") or getattr(item, "album", "") or "Unknown artist"),
        "album": str(getattr(item, "album", "") or ""),
        "type": "sonos_playlist_item",
        "sonos_item_id": item_id,
        "uri": uri,
        "image_url": album_art,
        "image_version": "playlist",
        "color": SONG_COLORS[index % len(SONG_COLORS)],
        "_sonos_item": item,
    }


def load_play_counts() -> dict[str, int]:
    if not PLAY_COUNTS_PATH.exists():
        return {}
    try:
        with PLAY_COUNTS_PATH.open(encoding="utf-8") as handle:
            raw = json.load(handle)
    except (json.JSONDecodeError, OSError):
        return {}
    counts: dict[str, int] = {}
    for song_id, count in raw.items():
        if not isinstance(song_id, str):
            continue
        try:
            counts[song_id] = max(0, int(count))
        except (TypeError, ValueError):
            continue
    return counts


def save_play_counts(counts: dict[str, int]) -> None:
    PLAY_COUNTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = PLAY_COUNTS_PATH.with_suffix(".json.tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(dict(sorted(counts.items())), handle, indent=2)
        handle.write("\n")
    temp_path.replace(PLAY_COUNTS_PATH)


def increment_play_count(song_id: str) -> int:
    with play_counts_lock:
        counts = load_play_counts()
        counts[song_id] = counts.get(song_id, 0) + 1
        save_play_counts(counts)
        return counts[song_id]


def attach_play_counts(songs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = load_play_counts()
    for song in songs:
        song["play_count"] = counts.get(str(song.get("id", "")), 0)
    return songs


def public_song(song: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "id",
        "title",
        "artist",
        "album",
        "image_url",
        "image_version",
        "color",
        "play_count",
    }
    return {key: value for key, value in song.items() if key in allowed}


def load_songs() -> list[dict[str, Any]]:
    songs = [song_from_playlist_item(item, index) for index, item in enumerate(playlist_tracks())]
    return attach_play_counts(songs)


@app.after_request
def avoid_stale_kid_ui(response):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def load_rooms() -> list[dict[str, Any]]:
    with ROOMS_PATH.open(encoding="utf-8") as handle:
        rooms = json.load(handle)
    return [room for room in rooms if room.get("enabled", False)]


def load_room(room_id: str | None = None) -> dict[str, Any]:
    selected = room_id or DEFAULT_ROOM_ID
    for room in load_rooms():
        if room.get("id") == selected:
            return room
    raise ValueError(f"Room {selected!r} is not approved for this jukebox.")


def room_from_request() -> dict[str, Any]:
    payload = request.get_json(silent=True) or {}
    room_id = request.args.get("room") or payload.get("room") or DEFAULT_ROOM_ID
    return load_room(str(room_id))


def find_song(song_id: str) -> dict[str, Any] | None:
    return next((song for song in load_songs() if song.get("id") == song_id), None)


def run_sonos(args: list[str], timeout: int = COMMAND_TIMEOUT) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"),
    }
    return subprocess.run(
        [SONOS_BIN, *args],
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
        env=env,
    )


def sonos_json(args: list[str]) -> tuple[dict[str, Any] | None, str | None]:
    result = run_sonos([*args, "--format", "json"])
    if result.returncode != 0:
        return None, (result.stderr or result.stdout or "Sonos command failed.").strip()
    try:
        return json.loads(result.stdout), None
    except json.JSONDecodeError:
        return None, "Sonos returned an unexpected response."


def public_status(room: dict[str, Any]) -> dict[str, Any]:
    room_name = str(room["name"])
    data, error = sonos_json(["status", "--ip", str(room["ip"])])
    if error:
        return {
            "ok": False,
            "room": room_name,
            "roomId": room["id"],
            "state": "UNKNOWN",
            "volume": None,
            "nowPlaying": None,
            "error": error,
        }
    return {
        "ok": True,
        "room": room_name,
        "roomId": room["id"],
        "state": data.get("transport", {}).get("State", "UNKNOWN"),
        "volume": data.get("volume"),
        "nowPlaying": data.get("nowPlaying") or {},
        "albumArtURL": data.get("albumArtURL"),
    }


def play_song(song: dict[str, Any], room: dict[str, Any]) -> tuple[bool, str]:
    room_name = str(room["name"])
    ip = str(room["ip"])
    kind = song.get("type", "favorite")
    if kind == "sonos_playlist_item":
        try:
            speaker = sonos_device(ip)
            speaker.clear_queue()
            speaker.add_to_queue(song["_sonos_item"])
            speaker.play_from_queue(0)
        except Exception as exc:
            return False, f"Could not play {song.get('title', 'that song')}: {exc}"
        return True, f"Playing {song.get('title', 'song')} in {room_name}."
    elif kind == "favorite":
        title = song.get("favorite_title") or song.get("title")
        result = run_sonos(["favorites", "open", "--ip", ip, str(title)])
    elif kind == "uri":
        result = run_sonos(
            [
                "play-uri",
                "--ip",
                ip,
                "--title",
                str(song.get("title", "Approved song")),
                str(song.get("uri", "")),
            ]
        )
    else:
        return False, "Song type is not supported."

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Could not play that song.").strip()
        if kind == "favorite" and "not found" in detail.lower():
            return False, f"{song.get('title', 'That song')} needs to be added as a Sonos Favorite."
        return False, detail
    return True, f"Playing {song.get('title', 'song')} in {room_name}."


@app.get("/")
def index():
    try:
        songs = [public_song(song) for song in load_songs()]
    except Exception:
        songs = []
    settings = load_settings()
    return render_template(
        "index.html",
        app_title=settings["title"],
        header_image=settings.get("header_image", ""),
        songs=songs,
        rooms=load_rooms(),
        default_room_id=DEFAULT_ROOM_ID,
        default_room_name=load_room(DEFAULT_ROOM_ID)["name"],
        volume_min=VOLUME_MIN,
        volume_default=VOLUME_DEFAULT,
        volume_max=VOLUME_MAX,
    )


@app.get("/favicon.ico")
def favicon_ico():
    return send_from_directory(APP_DIR / "static", "favicon.ico", mimetype="image/vnd.microsoft.icon")


@app.get("/api/status")
def api_status():
    try:
        room = room_from_request()
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify(public_status(room))


@app.get("/api/songs")
def api_songs():
    try:
        songs = [public_song(song) for song in load_songs()]
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc), "songs": []}), 502
    return jsonify({"ok": True, "source": PLAYLIST_NAME, "count": len(songs), "songs": songs})


@app.get("/api/play-counts")
def api_play_counts():
    try:
        songs = [public_song(song) for song in load_songs()]
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc), "songs": [], "totalPlays": 0}), 502
    ranked = sorted(songs, key=lambda song: int(song.get("play_count", 0)), reverse=True)
    total_plays = sum(int(song.get("play_count", 0)) for song in songs)
    return jsonify(
        {
            "ok": True,
            "source": PLAYLIST_NAME,
            "totalPlays": total_plays,
            "songs": ranked,
        }
    )


@app.post("/api/play/<song_id>")
def api_play(song_id: str):
    global last_play_at
    now = time.monotonic()
    if now - last_play_at < PLAY_DEBOUNCE_SECONDS:
        return jsonify({"ok": False, "message": "Wait one beat."}), 429

    song = find_song(song_id)
    if song is None:
        return jsonify({"ok": False, "message": "That song is not approved."}), 404
    try:
        room = room_from_request()
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    ok, message = play_song(song, room)
    if ok:
        last_play_at = now
        play_count = increment_play_count(str(song["id"]))
        song["play_count"] = play_count
        return jsonify(
            {
                "ok": True,
                "message": message,
                "playCount": play_count,
                "song": public_song(song),
                "status": public_status(room),
            }
        )
    return jsonify({"ok": False, "message": message}), 502


@app.post("/api/control/<action>")
def api_control(action: str):
    try:
        room = room_from_request()
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    commands = {
        "play": ["play", "--ip", str(room["ip"])],
        "pause": ["pause", "--ip", str(room["ip"])],
        "stop": ["stop", "--ip", str(room["ip"])],
    }
    command = commands.get(action)
    if command is None:
        return jsonify({"ok": False, "message": "Unknown control."}), 404

    result = run_sonos(command)
    if result.returncode != 0:
        return jsonify({"ok": False, "message": (result.stderr or result.stdout).strip()}), 502
    return jsonify({"ok": True, "status": public_status(room)})


@app.post("/api/volume")
def api_volume():
    payload = request.get_json(silent=True) or {}
    try:
        room = room_from_request()
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    try:
        requested = int(payload.get("volume"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "Volume must be a number."}), 400

    volume = max(VOLUME_MIN, min(VOLUME_MAX, requested))
    result = run_sonos(["volume", "set", "--ip", str(room["ip"]), str(volume)])
    if result.returncode != 0:
        return jsonify({"ok": False, "message": (result.stderr or result.stdout).strip()}), 502
    return jsonify({"ok": True, "volume": volume, "status": public_status(room)})


@app.get("/health")
def health():
    rooms = load_rooms()
    default_room = load_room(DEFAULT_ROOM_ID)
    songs = load_songs()
    total_plays = sum(int(song.get("play_count", 0)) for song in songs)
    return {
        "ok": True,
        "room": default_room["name"],
        "ip": default_room["ip"],
        "songSource": PLAYLIST_NAME,
        "songCount": len(songs),
        "totalPlays": total_plays,
        "rooms": [
            {
                "id": room["id"],
                "name": room["name"],
                "ip": room["ip"],
            }
            for room in rooms
        ],
    }
