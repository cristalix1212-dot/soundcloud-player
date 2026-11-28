"""Thin client for SoundCloud's public API (api-v2.soundcloud.com).

SoundCloud's web player authenticates every request with a rotating public
``client_id`` that lives inside the site's JavaScript bundles. We scrape it on
demand, cache it, and re-scrape automatically if the API starts returning 401.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

import requests

API = "https://api-v2.soundcloud.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# "playlist" = user-created set, "system-playlist" = Discover mixes / charts
PLAYLIST_KINDS = ("playlist", "system-playlist")


class SoundCloudError(Exception):
    """Raised for user-facing SoundCloud failures."""


_SC_HOSTS = ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com")


def looks_like_soundcloud_url(text: str) -> bool:
    t = (text or "").strip().lower()
    for scheme in ("http://", "https://"):
        if t.startswith(scheme):
            t = t[len(scheme):]
            break
    return any(t.startswith(h + "/") or t == h for h in _SC_HOSTS)


def normalize_url(text: str) -> str:
    """Turn user input (with or without scheme) into a canonical URL."""
    t = (text or "").strip()
    if not t:
        raise SoundCloudError("Empty URL")
    if not t.lower().startswith(("http://", "https://")):
        t = "https://" + t.lstrip("/")
    parsed = urlparse(t)
    host = parsed.netloc.lower()
    if host not in _SC_HOSTS:
        raise SoundCloudError("This does not look like a SoundCloud link")
    path = parsed.path.rstrip("/")
    # Drop query/fragment, but keep the private-access secret token
    secret = ""
    for part in (parsed.query or "").split("&"):
        if part.startswith("secret_token="):
            secret = "?" + part
            break
    url = f"https://{host}{path}{secret}"
    if not path:
        raise SoundCloudError("Please paste a link to a track, playlist or profile")
    return url


def expand_short_url(session: "requests.Session", url: str) -> str:
    """Follow on.soundcloud.com/<id> share links to their canonical URL.

    These return a 302 to the real track/playlist page (Discover mixes land on
    ``/discover/sets/...``). The redirect's tracking query is dropped; the
    ``urn`` form is NOT usable here because the resolve endpoint 404s on it.
    """
    parsed = urlparse(url)
    if parsed.netloc.lower() != "on.soundcloud.com":
        return url
    try:
        resp = session.get(url, allow_redirects=False, timeout=30)
    except requests.RequestException as exc:
        raise SoundCloudError(f"Could not expand the short link: {exc}") from exc
    location = resp.headers.get("Location") or ""
    if not location:
        raise SoundCloudError(
            "This short link could not be expanded — it may have expired. "
            "Open it in a browser and copy the full soundcloud.com address."
        )
    target = urlparse(location)
    return f"https://{target.netloc}{target.path.rstrip('/')}"


def artwork_url(obj: Optional[Dict[str, Any]], size: str = "t500x500") -> Optional[str]:
    """Return a higher-resolution artwork URL from a SoundCloud entity."""
    if not obj:
        return None
    art = obj.get("artwork_url") or None
    if not art:
        user = obj.get("user") or {}
        art = user.get("avatar_url") or None
    if not art:
        return None
    return re.sub(r"-(large|t\d+x\d+|crop|badge|mini|small|tiny)\.(jpg|png|webp)$", f"-{size}.jpg", art)


class SoundCloudClient:
    def __init__(self) -> None:
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": "https://soundcloud.com",
            "Referer": "https://soundcloud.com/",
        })
        self._client_id: Optional[str] = None
        self._client_id_time = 0.0
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ auth
    @property
    def client_id(self) -> str:
        with self._lock:
            if self._client_id and time.time() - self._client_id_time < 60 * 60 * 12:
                return self._client_id
            self._client_id = self._fetch_client_id()
            self._client_id_time = time.time()
            return self._client_id

    def _fetch_client_id(self) -> str:
        last_err: Optional[Exception] = None
        pages = ["https://soundcloud.com/"]
        for page in pages:
            try:
                resp = self._session.get(page, timeout=30)
                resp.raise_for_status()
            except requests.RequestException as exc:
                last_err = exc
                continue
            html = resp.text
            for cid in self._client_ids_in_text(html):
                return cid
            scripts = re.findall(r'src="(https://a-v2\.sndcdn\.com/assets/[^"]+\.js)"', html)
            for src in reversed(scripts[-12:]):
                try:
                    js = self._session.get(src, timeout=30).text
                except requests.RequestException as exc:
                    last_err = exc
                    continue
                for cid in self._client_ids_in_text(js):
                    return cid
        raise SoundCloudError(
            "Could not obtain a SoundCloud API key (client_id). "
            "Check your internet connection and try again."
            + (f" [{last_err}]" if last_err else "")
        )

    @staticmethod
    def _client_ids_in_text(text: str) -> List[str]:
        patterns = (
            r'client_id\s*[=:]\s*"([A-Za-z0-9]{24,40})"',
            r'"client_id"\s*:\s*"([A-Za-z0-9]{24,40})"',
            r'client_id=([A-Za-z0-9]{24,40})',
        )
        seen: List[str] = []
        for pat in patterns:
            for m in re.finditer(pat, text):
                cid = m.group(1)
                if cid not in seen:
                    seen.append(cid)
        return seen

    # ------------------------------------------------------------------- get
    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             _retry: bool = True, timeout: int = 30) -> Any:
        p = dict(params or {})
        p.setdefault("client_id", self.client_id)
        url = path if path.startswith("http") else f"{API}{path}"
        try:
            resp = self._session.get(url, params=p, timeout=timeout)
        except requests.RequestException as exc:
            raise SoundCloudError(f"Network error: {exc}") from exc
        if resp.status_code == 401 and _retry:
            with self._lock:
                self._client_id = None
            return self._get(path, params, _retry=False, timeout=timeout)
        if resp.status_code == 404:
            raise SoundCloudError("Not found on SoundCloud (it may be private or deleted)")
        if resp.status_code == 403:
            raise SoundCloudError("Access denied by SoundCloud (geo-blocked or private)")
        if not resp.ok:
            raise SoundCloudError(f"SoundCloud API error {resp.status_code}")
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise SoundCloudError("Invalid response from SoundCloud") from exc

    # --------------------------------------------------------------- resolve
    def resolve(self, url: str) -> Dict[str, Any]:
        """Resolve a track/playlist/system-playlist/user URL into an entity.

        Short ``on.soundcloud.com`` share links are expanded first.
        """
        url = expand_short_url(self._session, url)
        data = self._get("/resolve", {"url": url})
        if isinstance(data, dict) and data.get("kind") in PLAYLIST_KINDS:
            data = dict(data)
            data["tracks"] = self.hydrate_tracks(data.get("tracks") or [])
        if not isinstance(data, dict):
            raise SoundCloudError("Unexpected response from SoundCloud")
        return data

    def get_entity_by_id(self, kind: str, entity_id: int) -> Dict[str, Any]:
        if kind == "playlist":
            return self._get(f"/playlists/{entity_id}", {"representation": "full"})
        if kind == "track":
            return self._get(f"/tracks/{entity_id}")
        return self._get(f"/users/{entity_id}")

    # -------------------------------------------------------------- playlists
    def hydrate_tracks(self, tracks: List[Any]) -> List[Dict[str, Any]]:
        """Playlists only embed a few tracks; the rest are stubs
        ``{"id": .., "kind": "track"}``. System playlists (Discover mixes)
        return *only* stubs, and their order is random, so the requested id
        order is preserved. The batch endpoint does not preserve order."""
        out: List[Dict[str, Any]] = []
        missing: List[int] = []
        for t in tracks or []:
            if not isinstance(t, dict):
                continue
            if t.get("title") and t.get("id"):
                out.append(t)
            elif t.get("id"):
                try:
                    missing.append(int(t["id"]))
                except (TypeError, ValueError):
                    continue
        if missing:
            found = self._batch_tracks(missing)
            for tid in missing:
                if tid in found:
                    out.append(found[tid])
        return out

    def _batch_tracks(self, ids: List[int]) -> Dict[int, Dict[str, Any]]:
        result: Dict[int, Dict[str, Any]] = {}
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            data = self._get("/tracks", {"ids": ",".join(str(x) for x in chunk)})
            for t in data or []:
                if isinstance(t, dict) and t.get("id"):
                    result[int(t["id"])] = t
        return result

    def get_playlist(self, url_or_id: Any) -> Dict[str, Any]:
        if isinstance(url_or_id, int) or str(url_or_id).isdigit():
            pl = self.get_entity_by_id("playlist", int(url_or_id))
        else:
            pl = self.resolve(normalize_url(str(url_or_id)))
        if pl.get("kind") not in PLAYLIST_KINDS:
            raise SoundCloudError("This link is not a playlist")
        pl = dict(pl)
        pl["tracks"] = self.hydrate_tracks(pl.get("tracks") or [])
        return pl

    def get_track(self, url_or_id: Any) -> Dict[str, Any]:
        if isinstance(url_or_id, int) or str(url_or_id).isdigit():
            t = self.get_entity_by_id("track", int(url_or_id))
        else:
            t = self.resolve(normalize_url(str(url_or_id)))
        if t.get("kind") != "track":
            raise SoundCloudError("This link is not a track")
        return t

    # ------------------------------------------------------------------ users
    def get_user(self, url_or_id: Any) -> Dict[str, Any]:
        if isinstance(url_or_id, int) or str(url_or_id).isdigit():
            u = self.get_entity_by_id("user", int(url_or_id))
        else:
            u = self.resolve(normalize_url(str(url_or_id)))
        if u.get("kind") != "user":
            raise SoundCloudError("This link is not a profile")
        return u

    def _paged(self, path: str, params: Dict[str, Any], limit: int,
               max_items: int = 5000) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        url: Optional[str] = path
        p = dict(params)
        first = True
        while url and len(items) < min(limit, max_items):
            data = self._get(url, p if first else None)
            first = False
            if not data:
                break
            collection = data.get("collection") or []
            items.extend([x for x in collection if isinstance(x, dict)])
            nxt = data.get("next_href")
            if not nxt:
                break
            if "client_id=" not in nxt:
                sep = "&" if "?" in nxt else "?"
                nxt = f"{nxt}{sep}client_id={quote(self.client_id)}"
            url, p = nxt, {}
        return items[:limit]

    def get_user_tracks(self, user: Dict[str, Any] | str, limit: int = 500) -> List[Dict[str, Any]]:
        u = self.get_user(user) if not isinstance(user, dict) else user
        return self._paged(f"/users/{u['id']}/tracks", {"limit": 200}, limit)

    def get_user_likes(self, user: Dict[str, Any] | str, limit: int = 500) -> List[Dict[str, Any]]:
        u = self.get_user(user) if not isinstance(user, dict) else user
        raw = self._paged(f"/users/{u['id']}/likes", {"limit": 200}, limit)
        return [x.get("track") for x in raw if isinstance(x.get("track"), dict)]

    def get_user_playlists(self, user: Dict[str, Any] | str, limit: int = 300) -> List[Dict[str, Any]]:
        u = self.get_user(user) if not isinstance(user, dict) else user
        return self._paged(f"/users/{u['id']}/playlists", {"limit": 200}, limit)

    # ----------------------------------------------------------------- search
    def search(self, query: str, kind: str = "all", limit: int = 30,
               offset: int = 0) -> List[Dict[str, Any]]:
        """kind: all | tracks | playlists | users"""
        q = (query or "").strip()
        if not q:
            raise SoundCloudError("Empty search query")
        if looks_like_soundcloud_url(q):
            entity = self.resolve(normalize_url(q))
            return [entity]
        endpoint = {"tracks": "/search/tracks", "playlists": "/search/playlists",
                    "users": "/search/users"}.get(kind, "/search")
        data = self._get(endpoint, {"q": q, "limit": min(limit, 200), "offset": offset})
        return [x for x in (data or {}).get("collection", []) if isinstance(x, dict)]

    # ---------------------------------------------------------------- stream
    def get_stream_url(self, track: Dict[str, Any], preset: str = "aac_160k") -> str:
        """Resolve the HLS URL for a track's transcoding preset."""
        transcodings = ((track.get("media") or {}).get("transcodings")) or []
        if not transcodings:
            tid = track.get("id")
            if tid:
                full = self.get_track(int(tid))
                transcodings = ((full.get("media") or {}).get("transcodings")) or []
        if not transcodings:
            raise SoundCloudError(
                "This track has no downloadable stream "
                "(it may be private, geo-blocked, or a blocked Go+ track)"
            )
        order = [preset, "aac_160k", "aac_96k", "mp3_1_0"]
        chosen = None
        for want in order:
            for tr in transcodings:
                if tr.get("preset") == want:
                    chosen = tr
                    break
            if chosen:
                break
        if chosen is None:
            chosen = transcodings[0]
        data = self._get(chosen["url"])
        url = (data or {}).get("url")
        if not url:
            raise SoundCloudError("SoundCloud did not return a stream URL")
        return url


# ------------------------------------------------------------------ shaping
def _fmt_duration(ms: Optional[int]) -> int:
    try:
        return int(round((ms or 0) / 1000))
    except (TypeError, ValueError):
        return 0


def shape_track(t: Dict[str, Any], position: Optional[int] = None) -> Dict[str, Any]:
    user = t.get("user") or {}
    out: Dict[str, Any] = {
        "kind": "track",
        "id": t.get("id"),
        "title": t.get("title") or "Untitled",
        "artist": user.get("username") or t.get("publisher_metadata", {}).get("artist") or "Unknown",
        "artist_id": user.get("id"),
        "artist_permalink": user.get("permalink_url"),
        "duration": _fmt_duration(t.get("full_duration") or t.get("duration")),
        "duration_ms": t.get("full_duration") or t.get("duration") or 0,
        "artwork": artwork_url(t),
        "permalink_url": t.get("permalink_url"),
        "genre": t.get("genre") or "",
        "playback_count": t.get("playback_count"),
        "likes_count": t.get("likes_count"),
        "created_at": t.get("created_at") or t.get("display_date"),
        "streamable": t.get("streamable", True),
        "policy": t.get("policy") or "",
        "monetization_model": t.get("monetization_model") or "",
        "label_name": t.get("label_name") or "",
        "tags": t.get("tag_list") or "",
        "isrc": (t.get("publisher_metadata") or {}).get("isrc") or t.get("isrc") or "",
    }
    pm = t.get("publisher_metadata") or {}
    out["album"] = pm.get("album_title") or ""
    out["publisher_artist"] = pm.get("artist") or ""
    if position is not None:
        out["position"] = position
    return out


def shape_playlist(p: Dict[str, Any], with_tracks: bool = True) -> Dict[str, Any]:
    user = p.get("user") or {}
    tracks = p.get("tracks") or []
    is_system = p.get("kind") == "system-playlist"
    if is_system:
        # Discover mixes have no user; the URL resolves via its urn
        permalink = p.get("permalink_url") or "https://soundcloud.com/discover/sets/" + str(p.get("permalink") or "")
        artist = p.get("short_title") or "SoundCloud"
        artist_permalink = None
    else:
        permalink = p.get("permalink_url")
        artist = user.get("username") or "Unknown"
        artist_permalink = user.get("permalink_url")
    title = p.get("title") or "Untitled playlist"
    if is_system and "mix" in title.lower() and not p.get("short_title"):
        title = f"{title} — SoundCloud"
    out: Dict[str, Any] = {
        "kind": "playlist",
        "system": is_system,
        "id": p.get("id"),
        "urn": p.get("urn") or "",
        "title": title,
        "artist": artist,
        "artist_permalink": artist_permalink,
        "track_count": p.get("track_count") or len(tracks),
        "duration": _fmt_duration(p.get("duration")),
        "artwork": artwork_url(p) or (artwork_url(tracks[0]) if tracks else None),
        "permalink_url": permalink,
        "description": p.get("description") or p.get("short_description") or "",
        "created_at": p.get("created_at") or p.get("display_date") or p.get("last_updated"),
        "genre": p.get("genre") or "",
        "likes_count": p.get("likes_count"),
    }
    if with_tracks:
        out["tracks"] = [
            shape_track(t, i + 1) for i, t in enumerate(tracks)
            if isinstance(t, dict) and t.get("title")
        ]
    return out


def shape_user(u: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "kind": "user",
        "id": u.get("id"),
        "username": u.get("username") or "Unknown",
        "full_name": u.get("full_name") or "",
        "permalink_url": u.get("permalink_url"),
        "avatar": artwork_url({"user": u}),
        "followers_count": u.get("followers_count"),
        "track_count": u.get("track_count"),
        "playlist_count": u.get("playlist_count"),
        "description": (u.get("description") or "")[:500],
        "city": u.get("city") or "",
        "country_code": u.get("country_code") or "",
    }


def shape_any(entity: Dict[str, Any]) -> Dict[str, Any]:
    kind = entity.get("kind")
    if kind == "track":
        return shape_track(entity)
    if kind in PLAYLIST_KINDS:
        return shape_playlist(entity)
    if kind == "user":
        return shape_user(entity)
    raise SoundCloudError("Unsupported SoundCloud object")
