"""Flask app for the SoundCloud listening player (no downloads, no ads)."""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

from core import config
from core.hls import HlsProxy
from core.recommend import Radio
from core.soundcloud import (
    PLAYLIST_KINDS,
    SoundCloudClient,
    SoundCloudError,
    normalize_url,
    shape_playlist,
    shape_track,
    shape_user,
)

app = Flask(
    __name__,
    static_folder=str(config.BUNDLE_DIR / "web" / "static"),
    template_folder=str(config.BUNDLE_DIR / "web" / "templates"),
)
app.json.ensure_ascii = False

client = SoundCloudClient()
hls = HlsProxy(client)
radio = Radio(client)

RECENT_PATH = config.DATA_DIR / "recent.json"
_recent_lock = threading.Lock()


def _err(message: str, code: int = 400):
    return jsonify({"ok": False, "error": message}), code


def _ok(**payload):
    return jsonify({"ok": True, **payload})


# --------------------------------------------------------------------- pages
@app.get("/")
def index():
    return render_template("index.html", version=__import__("core").__version__)


@app.get("/health")
def health():
    return _ok(status="up")


# ------------------------------------------------------------------- library
@app.get("/api/search")
def api_search():
    q = (request.args.get("q") or "").strip()
    kind = request.args.get("kind") or "all"
    try:
        limit = max(1, min(100, int(request.args.get("limit") or 30)))
    except ValueError:
        limit = 30
    if not q:
        return _ok(results=[], kind=kind, query=q)
    try:
        raw = client.search(q, kind, limit=limit)
    except SoundCloudError as exc:
        return _err(str(exc), 502)
    results: List[Dict[str, Any]] = []
    for item in raw:
        kind_name = item.get("kind")
        try:
            if kind_name in PLAYLIST_KINDS:
                results.append(shape_playlist(item, with_tracks=False))
            elif kind_name == "track":
                results.append(shape_track(item))
            elif kind_name == "user":
                results.append(shape_user(item))
        except Exception:
            continue
    return _ok(results=results, kind=kind, query=q)


@app.get("/api/resolve")
def api_resolve():
    url = (request.args.get("url") or "").strip()
    if not url:
        return _err("Вставьте ссылку SoundCloud")
    try:
        norm = normalize_url(url)
        entity = client.resolve(norm)
        kind = entity.get("kind")
        if kind in PLAYLIST_KINDS:
            if kind == "playlist":
                entity = client.get_playlist(norm)
            data = shape_playlist(entity)
        elif kind == "track":
            data = shape_track(entity)
        elif kind == "user":
            data = shape_user(entity)
            data["tracks"] = [shape_track(t, i + 1) for i, t in enumerate(
                client.get_user_tracks(entity, limit=300))]
        else:
            return _err(f"Неподдерживаемый объект ({kind})")
    except SoundCloudError as exc:
        msg = str(exc)
        return _err(msg, 404 if "Not found" in msg else 502)
    return _ok(item=data)


@app.get("/api/track/<int:track_id>")
def api_track(track_id: int):
    try:
        return _ok(item=shape_track(client.get_track(track_id)))
    except SoundCloudError as exc:
        return _err(str(exc), 502)


@app.get("/api/user/<int:user_id>")
def api_user(user_id: int):
    what = request.args.get("what") or "tracks"
    limit = min(int(request.args.get("limit") or 200), 500)
    try:
        user = client.get_user(user_id)
        payload = shape_user(user)
        if what == "likes":
            payload["tracks"] = [shape_track(t, i + 1) for i, t in enumerate(
                client.get_user_likes(user, limit=limit))]
        else:
            payload["tracks"] = [shape_track(t, i + 1) for i, t in enumerate(
                client.get_user_tracks(user, limit=limit))]
    except SoundCloudError as exc:
        return _err(str(exc), 502)
    return _ok(item=payload)


# -------------------------------------------------------------------- stream
@app.get("/hls/<int:track_id>.m3u8")
def hls_playlist(track_id: int):
    cfg = config.load_config()
    try:
        master = hls.stream_url(track_id, cfg.get("quality", "high"))
        body = hls.rewrite_playlist(master, base_prefix=request.host_url.rstrip("/"))
    except SoundCloudError as exc:
        return _err(str(exc), 502)
    except Exception as exc:  # network hiccup, expired URL, …
        return _err(f"Не удалось получить поток: {exc}", 502)
    return Response(body, mimetype="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-store"})


@app.get("/hls/f")
def hls_fetch():
    """Proxy one HLS resource (segment, init map or key)."""
    target = request.args.get("u") or ""
    if not target.startswith(("http://", "https://")):
        return _err("bad url", 400)
    fwd: Dict[str, str] = {}
    if request.headers.get("Range"):
        fwd["Range"] = request.headers["Range"]
    try:
        upstream = hls.fetch(target, headers=fwd, stream=True)
    except Exception as exc:
        return _err(f"upstream error: {exc}", 502)

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    headers = {"Cache-Control": "no-store"}
    for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
        value = upstream.headers.get(name)
        if value:
            headers[name] = value
    if "Content-Type" not in headers:
        headers["Content-Type"] = "application/octet-stream"
    return Response(stream_with_context(generate()),
                    status=upstream.status_code, headers=headers)


# --------------------------------------------------------------------- prefs
@app.get("/api/prefs")
def api_prefs():
    return _ok(prefs=config.load_config())


@app.post("/api/prefs")
def api_prefs_save():
    body = request.get_json(silent=True) or {}
    return _ok(prefs=config.save_config(body))


# -------------------------------------------------------------------- recent
def _load_recent() -> List[Dict[str, Any]]:
    with _recent_lock:
        try:
            data = json.loads(RECENT_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []


def _save_recent(items: List[Dict[str, Any]]) -> None:
    with _recent_lock:
        try:
            RECENT_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = RECENT_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(items[:40], ensure_ascii=False), encoding="utf-8")
            RECENT_PATH.replace(tmp)
        except OSError:
            pass


@app.get("/api/radio")
def api_radio():
    """Algorithmic continuation: tracks similar to `seed` (radio autoplay).

    ``exclude`` — ids already played in this session (comma separated).
    ``extra``   — comma separated extra seed ids, so a longer session can draw
                  from more than one similarity source.
    """
    try:
        seed_id = int(request.args.get("seed") or 0)
    except ValueError:
        return _err("bad seed")
    if not seed_id:
        return _err("no seed")

    def _ids(name: str) -> List[int]:
        raw = request.args.get(name) or ""
        out: List[int] = []
        for part in raw.split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
        return out

    exclude = _ids("exclude")
    extras = _ids("extra")
    try:
        limit = max(1, min(30, int(request.args.get("limit") or 12)))
    except ValueError:
        limit = 12

    try:
        seed = shape_track(client.get_track(seed_id))
        extra_seeds = []
        for extra_id in extras[:2]:
            try:
                extra_seeds.append(shape_track(client.get_track(extra_id)))
            except SoundCloudError:
                continue
        batch = radio.next_batch(seed, exclude, recent=_load_recent(), limit=limit,
                                 extra_seeds=extra_seeds)
    except SoundCloudError as exc:
        return _err(str(exc), 502)
    return _ok(seed=seed, tracks=batch)


@app.get("/api/recent")
def api_recent():
    return _ok(items=_load_recent())


@app.post("/api/recent")
def api_recent_add():
    body = request.get_json(silent=True) or {}
    track = body.get("track") or {}
    if not track.get("id"):
        return _err("no track")
    entry = {
        "id": track.get("id"),
        "title": track.get("title"),
        "artist": track.get("artist"),
        "duration": track.get("duration"),
        "artwork": track.get("artwork"),
        "genre": track.get("genre") or "",
        "tags": track.get("tags") or "",
        "at": time.time(),
    }
    items = [x for x in _load_recent() if x.get("id") != entry["id"]]
    items.insert(0, entry)
    _save_recent(items)
    return _ok(items=items[:40])


@app.post("/api/recent/clear")
def api_recent_clear():
    _save_recent([])
    return _ok(items=[])


@app.get("/api/system")
def api_system():
    import os
    import platform
    import sys

    prefs = config.load_config()
    return _ok(
        python=sys.version.split()[0],
        platform=platform.platform(),
        data_dir=str(config.DATA_DIR),
        version=__import__("core").__version__,
        prefs=prefs,
        pid=os.getpid(),
    )


@app.get("/api/memory")
def api_memory():
    """Current memory footprint, so 'low background usage' can be verified."""
    import os

    info: Dict[str, Any] = {}
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.windll.kernel32.GetCurrentProcess(),
            ctypes.byref(counters), counters.cb)
        info["server_mb"] = round(counters.WorkingSetSize / 1048576, 1)
    except Exception:
        info["server_mb"] = None
    info["pid"] = os.getpid()
    return _ok(**info)


@app.errorhandler(404)
def not_found(_):
    if request.path.startswith("/api/"):
        return _err("Not found", 404)
    return render_template("index.html", version=__import__("core").__version__), 404


def bootstrap() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.load_config()
