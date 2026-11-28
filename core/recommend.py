"""Recommendation engine ("radio").

SoundCloud's public ``/stations/...`` radio endpoints were removed, and that is
how open-source SoundCloud clients produce endless playback today: they take
``/tracks/{id}/related`` (SoundCloud's own similarity graph) and rank the
results themselves.

This module does the same, plus a small taste model learned from the local
listening history, so "next" continues with something similar to what the user
actually listens to instead of just the next row of a list.
"""
from __future__ import annotations

import math
import random
import re
import threading
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from .soundcloud import SoundCloudClient, SoundCloudError, shape_track

_genre_norm = re.compile(r"[^a-zа-я0-9]+", re.IGNORECASE)


def _norm_genre(value: Optional[str]) -> str:
    """Lower-case the leading genre word: 'Electronic: Electronica' -> 'electronic'."""
    if not value:
        return ""
    head = str(value).split(":")[0].split("/")[0]
    return _genre_norm.sub(" ", head.lower()).strip()


def _tags(track: Dict[str, Any]) -> Set[str]:
    raw = track.get("tag_list") or ""
    out = set()
    for part in str(raw).split():
        part = part.strip().lower()
        if len(part) > 2:
            out.add(part)
    return out


class TasteProfile:
    """What the user seems to like, learned from local history."""

    def __init__(self, recent: Sequence[Dict[str, Any]] = ()) -> None:
        self.genres: Counter = Counter()
        self.artists: Counter = Counter()
        self.tags: Counter = Counter()
        for item in recent:
            g = _norm_genre(item.get("genre"))
            if g:
                self.genres[g] += 1
            a = (item.get("artist") or "").strip().lower()
            if a:
                self.artists[a] += 1
            for t in _tags(item):
                self.tags[t] += 1

    def boost(self, genre: str, artist: str, tags: Set[str]) -> float:
        score = 0.0
        if genre and self.genres:
            score += 1.6 * (self.genres[genre] / max(self.genres.values(), default=1))
        if artist and self.artists:
            score += 1.2 * (self.artists[artist] / max(self.artists.values(), default=1))
        if tags and self.tags:
            overlap = sum(self.tags[t] for t in tags)
            score += 0.5 * min(1.0, overlap / max(sum(self.tags.values()), 1) * 3)
        return score


def _popularity(track: Dict[str, Any]) -> float:
    plays = track.get("playback_count") or 0
    likes = track.get("likes_count") or 0
    score = 0.0
    if plays:
        score += min(1.2, math.log10(1 + plays) / 6.0)
    if likes:
        score += min(0.6, math.log10(1 + likes) / 5.0)
    return score


def _score(track: Dict[str, Any], seed: Dict[str, Any], profile: TasteProfile,
           recent_artists: Sequence[str]) -> float:
    genre = _norm_genre(track.get("genre"))
    seed_genre = _norm_genre(seed.get("genre"))
    tags = _tags(track)
    seed_tags = _tags(seed)

    score = 0.0
    if genre and genre == seed_genre:
        score += 3.0
    score += 0.7 * len(tags & seed_tags)
    if seed_genre and genre and genre != seed_genre:
        score -= 0.8          # a different genre is allowed, just not preferred

    artist = ((track.get("user") or {}).get("username") or "").strip().lower()
    score += profile.boost(genre, artist, tags)
    score += _popularity(track)

    # variety: do not stack the same artist back to back
    for depth, played in enumerate(recent_artists[:3]):
        if artist and artist == played:
            score -= 2.6 - depth * 0.5
    return score


def _weighted_pick(scored: List[tuple[float, Dict[str, Any]]], limit: int) -> List[Dict[str, Any]]:
    """Pick `limit` tracks, weighted by score so the order varies a little."""
    picked: List[Dict[str, Any]] = []
    pool = list(scored)
    while pool and len(picked) < limit:
        weights = [max(0.05, s) for s, _ in pool]
        total = sum(weights)
        r = random.uniform(0, total)
        acc = 0.0
        chosen = len(pool) - 1
        for i, w in enumerate(weights):
            acc += w
            if acc >= r:
                chosen = i
                break
        picked.append(pool.pop(chosen)[1])
    return picked


class Radio:
    """Builds the next batch of tracks similar to what is playing."""

    def __init__(self, client: SoundCloudClient) -> None:
        self.client = client
        self._lock = threading.Lock()
        self._related_cache: Dict[int, List[Dict[str, Any]]] = {}

    # ------------------------------------------------------------ fetching
    def _related(self, track_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            hit = self._related_cache.get(track_id)
        if hit is not None:
            return hit
        try:
            data = self.client._get(f"/tracks/{track_id}/related", {"limit": limit})  # noqa: SLF001
            items = [x for x in (data or {}).get("collection", []) if isinstance(x, dict)]
        except SoundCloudError:
            items = []
        with self._lock:
            if len(self._related_cache) > 200:
                self._related_cache.clear()
            self._related_cache[track_id] = items
        return items

    def _search_fallback(self, seed: Dict[str, Any], limit: int = 20) -> List[Dict[str, Any]]:
        """If a track has few relatives, look up its genre/tags instead."""
        query = _norm_genre(seed.get("genre")) or " ".join(list(_tags(seed))[:2])
        if not query:
            return []
        try:
            return [x for x in self.client.search(query, "tracks", limit=limit)
                    if isinstance(x, dict)]
        except SoundCloudError:
            return []

    # -------------------------------------------------------------- public
    def next_batch(self, seed: Dict[str, Any], exclude: Iterable[int],
                   recent: Sequence[Dict[str, Any]] = (), limit: int = 12,
                   extra_seeds: Sequence[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
        """Return up to `limit` playable tracks similar to `seed`.

        ``exclude`` holds ids already played in this session, ``recent`` is the
        local history used as a taste profile, ``extra_seeds`` lets a longer
        session contribute more than one similarity source.
        """
        excluded = {int(x) for x in exclude if x}
        excluded.add(int(seed.get("id") or 0))
        profile = TasteProfile(recent)

        candidates: Dict[int, Dict[str, Any]] = {}
        sources = [seed, *extra_seeds[:2]]
        for source in sources:
            if not source or not source.get("id"):
                continue
            for track in self._related(int(source["id"])):
                tid = track.get("id")
                if not tid or tid in excluded or tid in candidates:
                    continue
                if track.get("streamable") is False or track.get("policy") == "BLOCK":
                    continue
                candidates[tid] = track

        if len(candidates) < limit:
            for track in self._search_fallback(seed):
                tid = track.get("id")
                if tid and tid not in excluded and tid not in candidates:
                    candidates[tid] = track

        if not candidates:
            return []

        recent_artists = [((t.get("artist") or "") or "").strip().lower()
                          for t in recent[:6]]
        scored = [(_score(t, seed, profile, recent_artists), t) for t in candidates.values()]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        chosen = _weighted_pick(scored[: max(limit * 3, 24)], limit)

        shaped: List[Dict[str, Any]] = []
        for track in chosen:
            try:
                shaped.append(shape_track(track))
            except Exception:
                continue
        return shaped
