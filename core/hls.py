"""HLS proxy: turn SoundCloud's m3u8 streams into something a browser can play.

SoundCloud serves audio as HLS only, which Chromium cannot play natively, and
playlists on the CDN require the API ``client_id``. The browser therefore asks
us for ``/hls/<track>.m3u8``; we fetch the real playlist, rewrite every URI
(segments, init maps, encryption keys) to point back at us, and stream the
bytes through. Audio is never re-encoded and never buffered in memory, which
keeps both CPU and RAM low.
"""
from __future__ import annotations

import re
import threading
from typing import Dict, Optional, Tuple
from urllib.parse import quote, urljoin

import requests

from .soundcloud import SoundCloudClient, SoundCloudError

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Small cache of resolved stream URLs; they expire, so entries are short-lived.
_TTL = 300.0
_cache: Dict[Tuple[int, str], Tuple[str, float, float]] = {}
_lock = threading.Lock()

_URI_ATTR = re.compile(r'URI="([^"]+)"')


class HlsProxy:
    def __init__(self, client: SoundCloudClient) -> None:
        self.client = client
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Referer": "https://soundcloud.com/"})

    # ------------------------------------------------------------- resolve
    def stream_url(self, track_id: int, quality: str = "high") -> str:
        """Resolve (and briefly cache) the master m3u8 URL for a track."""
        import time

        preset = "aac_96k" if quality == "low" else "aac_160k"
        key = (int(track_id), preset)
        now = time.time()
        with _lock:
            hit = _cache.get(key)
            if hit and now < hit[1]:
                return hit[0]
        track = self.client.get_track(int(track_id))
        transcodings = (track.get("media") or {}).get("transcodings") or []
        if not transcodings:
            raise SoundCloudError(
                "Этот трек нельзя воспроизвести (нет потока: приватный, "
                "заблокирован или доступен только по подписке Go+)")
        # prefer unencrypted HLS; encrypted ones need a key we cannot always read
        plain = [t for t in transcodings if (t.get("format") or {}).get("protocol") == "hls"]
        pool = plain or transcodings
        chosen = None
        for want in (preset, "aac_160k", "aac_96k"):
            for t in pool:
                if t.get("preset") == want:
                    chosen = t
                    break
            if chosen:
                break
        chosen = chosen or pool[0]
        data = self.client._get(chosen["url"])  # noqa: SLF001 - same package
        url = (data or {}).get("url")
        if not url:
            raise SoundCloudError("SoundCloud не отдал ссылку на поток")
        with _lock:
            _cache[key] = (url, now + _TTL, now)
        return url

    # -------------------------------------------------------------- fetch
    def fetch(self, url: str, headers: Optional[dict] = None, stream: bool = False):
        hdrs = {"User-Agent": UA, "Referer": "https://soundcloud.com/"}
        if headers:
            hdrs.update(headers)
        return self.session.get(url, headers=hdrs, timeout=30, stream=stream)

    # ------------------------------------------------------------ rewrite
    def rewrite_playlist(self, playlist_url: str, base_prefix: str) -> str:
        """Return the m3u8 with every URI routed through our proxy."""
        resp = self.fetch(playlist_url)
        if resp.status_code == 404:
            raise SoundCloudError("Поток устарел, попробуйте ещё раз")
        resp.raise_for_status()
        text = resp.text
        base = playlist_url

        def proxy(target: str) -> str:
            absolute = urljoin(base, target.strip())
            return f"{base_prefix}/hls/f?u={quote(absolute, safe='')}"

        out = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.startswith("#"):
                out.append(_URI_ATTR.sub(lambda m: f'URI="{proxy(m.group(1))}"', line))
            else:
                out.append(proxy(line))
        return "\n".join(out) + "\n"
