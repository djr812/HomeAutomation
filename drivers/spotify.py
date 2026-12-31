"""Spotify Web API driver for Casa Rogers HA (OAuth2 + Playback + Queue)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import aiohttp

logger = logging.getLogger("ha.spotify")

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

SPOTIFY_SCOPES = " ".join([
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "user-library-read",
    "playlist-read-private",
    "playlist-read-collaborative",
])


class SpotifyDriver:
    """Async Spotify Web API client with persistent OAuth2 refresh tokens."""

    def __init__(
        self,
        token_path: str | Path = "spotify_tokens.json",
        preferred_device_name: str = "Media Room",
    ) -> None:
        self.client_id = (os.getenv("SPOTIFY_CLIENT_ID") or "").strip()
        self.client_secret = (os.getenv("SPOTIFY_CLIENT_SECRET") or "").strip()
        self.redirect_uri = (os.getenv("SPOTIFY_REDIRECT_URI") or "").strip()
        self.token_path = Path(token_path)
        self.preferred_device_name = preferred_device_name
        self._lock = asyncio.Lock()
        self._tokens: dict[str, Any] = self._load_tokens()
        # Local circuit breaker & zero-cost health telemetry
        self._call_timestamps: list[float] = []
        self._cache_hits: int = 0
        self._polling_paused: bool = False
        self._paused_reason: str | None = None
        self._paused_at: float | None = None
        self._storm_trips: int = 0
        self._rate_limit_until: float = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    @property
    def linked(self) -> bool:
        return bool(self._tokens.get("refresh_token"))

    @property
    def polling_paused(self) -> bool:
        return self._polling_paused

    def _prune_calls(self, now: float) -> None:
        cutoff = now - 900.0
        self._call_timestamps = [t for t in self._call_timestamps if t >= cutoff]

    def pause_polling(self, reason: str = "Manual stop", *, is_trip: bool = False) -> dict[str, Any]:
        self._polling_paused = True
        self._paused_reason = reason
        self._paused_at = time.time()
        if is_trip:
            self._storm_trips += 1
        return self.get_health()

    def resume_polling(self) -> dict[str, Any]:
        self._polling_paused = False
        self._paused_reason = None
        self._paused_at = None
        return self.get_health()

    def get_health(self) -> dict[str, Any]:
        """Zero-outbound-cost local health metrics for the dashboard."""
        now = time.monotonic()
        self._prune_calls(now)
        calls_1m = sum(1 for t in self._call_timestamps if (now - t) <= 60.0)
        calls_15m = len(self._call_timestamps)
        rl_rem = max(0, int(self._rate_limit_until - now))
        return {
            "configured": self.configured,
            "linked": self.linked,
            "polling_paused": self._polling_paused,
            "paused_reason": self._paused_reason,
            "paused_at": self._paused_at,
            "calls_1m": calls_1m,
            "calls_15m": calls_15m,
            "avg_per_min_15m": round(calls_15m / 15.0, 2),
            "cache_hits": self._cache_hits,
            "rate_limit_remaining_s": rl_rem,
            "storm_trips": self._storm_trips,
        }

    def status_summary(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "linked": self.linked,
            "user_id": self._tokens.get("user_id"),
            "display_name": self._tokens.get("display_name"),
            "preferred_device": self.preferred_device_name,
            "polling_paused": self._polling_paused,
            "paused_reason": self._paused_reason,
        }

    # --- Token Storage ---

    def _load_tokens(self) -> dict[str, Any]:
        if not self.token_path.exists():
            return {}
        try:
            return json.loads(self.token_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to load %s: %s", self.token_path, exc)
            return {}

    def _save_tokens(self, data: dict[str, Any]) -> None:
        self._tokens = data
        self.token_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(self.token_path, 0o600)
        except OSError:
            pass

    def _basic_auth_header(self) -> str:
        raw = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")

    # --- OAuth2 Flow ---

    def get_authorize_url(self, state: str = "casa-rogers-ha") -> str:
        if not self.configured:
            raise RuntimeError("Spotify credentials missing in .env")
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "scope": SPOTIFY_SCOPES,
            "state": state,
            "show_dialog": "false",
        }
        return f"{SPOTIFY_AUTH_URL}?{urlencode(params)}"

    async def exchange_code(self, code: str) -> dict[str, Any]:
        """Exchange OAuth2 authorization code for access + refresh tokens."""
        async with self._lock:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    SPOTIFY_TOKEN_URL,
                    headers={"Authorization": self._basic_auth_header()},
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": self.redirect_uri,
                    },
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    body = await resp.json()
                    if resp.status != 200:
                        raise RuntimeError(f"Spotify token exchange failed: {body}")

            now = int(time.time())
            tokens = {
                "access_token": body["access_token"],
                "refresh_token": body.get("refresh_token") or self._tokens.get("refresh_token"),
                "expires_at": now + int(body.get("expires_in", 3600)),
                "scope": body.get("scope", ""),
            }
            self._save_tokens(tokens)

        # Fetch user profile so we have user_id for Liked Songs context URI
        try:
            me = await self._api_request("GET", "/me")
            if isinstance(me, dict):
                tokens["user_id"] = me.get("id")
                tokens["display_name"] = me.get("display_name") or me.get("id")
                self._save_tokens(tokens)
        except Exception as exc:
            logger.warning("Could not fetch Spotify /me profile: %s", exc)

        return self.status_summary()

    async def _get_access_token(self) -> str:
        async with self._lock:
            if not self._tokens.get("refresh_token"):
                raise RuntimeError("Spotify is not linked yet. Authorize via /api/spotify/login.")

            now = int(time.time())
            if self._tokens.get("access_token") and now < int(self._tokens.get("expires_at", 0)) - 60:
                return str(self._tokens["access_token"])

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    SPOTIFY_TOKEN_URL,
                    headers={"Authorization": self._basic_auth_header()},
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": self._tokens["refresh_token"],
                    },
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    body = await resp.json()
                    if resp.status != 200:
                        raise RuntimeError(f"Spotify token refresh failed: {body}")

            updated = dict(self._tokens)
            updated["access_token"] = body["access_token"]
            if body.get("refresh_token"):
                updated["refresh_token"] = body["refresh_token"]
            updated["expires_at"] = now + int(body.get("expires_in", 3600))
            self._save_tokens(updated)
            return str(updated["access_token"])

    async def _api_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        now = time.monotonic()
        if self._polling_paused:
            raise RuntimeError(f"Spotify polling paused ({self._paused_reason or 'manual stop'})")
        if method == "GET" and now < getattr(self, "_rate_limit_until", 0.0):
            wait_s = int(getattr(self, "_rate_limit_until", 0.0) - now) + 1
            raise RuntimeError(f"Spotify API 429 cooldown ({wait_s}s remaining)")

        self._prune_calls(now)
        calls_1m = sum(1 for t in self._call_timestamps if (now - t) <= 60.0)
        if calls_1m >= 20:
            self.pause_polling("Auto-tripped: >20 outbound calls in 60s", is_trip=True)
            raise RuntimeError("Spotify circuit breaker tripped (>20 outbound calls in 60s). Resume manually.")
        self._call_timestamps.append(now)

        token = await self._get_access_token()
        url = f"{SPOTIFY_API_BASE}{path}"
        headers = {"Authorization": f"Bearer {token}"}
        async with aiohttp.ClientSession() as session:
            async with session.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 429:
                    try:
                        retry_after = int(resp.headers.get("Retry-After") or 10)
                    except ValueError:
                        retry_after = 10
                    self._rate_limit_until = time.monotonic() + retry_after
                    self.pause_polling(f"Auto-tripped: HTTP 429 (retry after {retry_after}s)", is_trip=True)
                    raise RuntimeError(f"Spotify API 429 on {method} {path}: Too Many Requests (retry after {retry_after}s)")
                if resp.status == 204:
                    if method != "GET":
                        self._playback_cache_ts = 0.0
                    return None
                text = await resp.text()
                data = None
                if text.strip():
                    try:
                        data = json.loads(text)
                    except json.JSONDecodeError:
                        data = None
                if resp.status >= 400:
                    msg = data.get("error", {}).get("message") if isinstance(data, dict) else text
                    raise RuntimeError(f"Spotify API {resp.status} on {method} {path}: {msg}")
                if method != "GET":
                    self._playback_cache_ts = 0.0
                return data

    # --- Devices & Playback ---

    async def get_devices(self) -> list[dict[str, Any]]:
        data = await self._api_request("GET", "/me/player/devices")
        return list((data or {}).get("devices") or [])

    async def find_yamaha_device(
        self,
        preferred_name: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any] | None:
        target = (preferred_name or self.preferred_device_name or "Media Room").lower()
        if not force_refresh:
            cached_dev = getattr(self, "_cached_yamaha_device", None)
            cached_ts = getattr(self, "_cached_yamaha_ts", 0.0)
            if cached_dev and (time.monotonic() - cached_ts) < 300.0:
                return cached_dev
        devices = await self.get_devices()
        for dev in devices:
            name = str(dev.get("name") or "").lower()
            if target in name or "rx-v6a" in name or "yamaha" in name or "bar +" in name or "bar+1" in name:
                self._cached_yamaha_device = dev
                self._cached_yamaha_ts = time.monotonic()
                return dev
        return None

    async def get_playback_state(self) -> dict[str, Any]:
        if not self.linked:
            return {"linked": False, "is_playing": False}
        now = time.monotonic()
        cached = getattr(self, "_playback_cache", None)
        cache_ts = getattr(self, "_playback_cache_ts", 0.0)
        if cached is not None:
            ttl = 30.0
            if cached.get("is_playing") and cached.get("duration_ms"):
                rem_s = max(0.0, (float(cached["duration_ms"]) - float(cached.get("progress_ms") or 0)) / 1000.0)
                ttl = min(30.0, max(2.0, rem_s + 1.5))
            if self._polling_paused or (now - cache_ts) < ttl or now < getattr(self, "_rate_limit_until", 0.0):
                self._cache_hits += 1
                return cached
        if self._polling_paused:
            return {"linked": True, "is_playing": False, "paused": True}
        data = await self._api_request("GET", "/me/player")
        if not data:
            result: dict[str, Any] = {"linked": True, "is_playing": False, "device": None, "track": None}
        else:
            item = data.get("item") or {}
            artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
            images = (item.get("album") or {}).get("images") or []
            result = {
                "linked": True,
                "is_playing": bool(data.get("is_playing")),
                "shuffle_state": bool(data.get("shuffle_state")),
                "repeat_state": data.get("repeat_state"),
                "progress_ms": data.get("progress_ms", 0),
                "duration_ms": item.get("duration_ms", 0),
                "device": data.get("device"),
                "track": {
                    "uri": item.get("uri"),
                    "name": item.get("name"),
                    "artist": artists,
                    "album": (item.get("album") or {}).get("name"),
                    "art_url": images[0].get("url") if images else None,
                } if item else None,
            }
        self._playback_cache = result
        self._playback_cache_ts = time.monotonic()
        return result

    async def transfer_playback(self, device_id: str, *, play: bool = True) -> None:
        await self._api_request(
            "PUT",
            "/me/player",
            json_body={"device_ids": [device_id], "play": play},
        )

    async def play_liked_songs(self, device_id: str | None = None, *, shuffle: bool = True) -> dict[str, Any]:
        """Start playing the user's Liked Songs on the target device."""
        if not device_id:
            dev = await self.find_yamaha_device()
            if not dev:
                raise RuntimeError("Yamaha RX-V6A not visible in Spotify Connect devices yet.")
            device_id = dev["id"]

        params = {"device_id": device_id}
        try:
            await self._api_request("PUT", "/me/player/shuffle", params={"state": str(shuffle).lower(), "device_id": device_id})
        except Exception:
            pass

        user_id = self._tokens.get("user_id")
        if user_id:
            try:
                await self._api_request(
                    "PUT",
                    "/me/player/play",
                    params=params,
                    json_body={"context_uri": f"spotify:user:{user_id}:collection"},
                )
                return {"ok": True, "mode": "collection", "device_id": device_id}
            except Exception as exc:
                logger.info("Collection context_uri fallback (%s); loading /me/tracks", exc)

        # Fallback: fetch 50 saved tracks and pass URIs directly
        saved = await self._api_request("GET", "/me/tracks", params={"limit": 50})
        uris = [item["track"]["uri"] for item in (saved or {}).get("items", []) if item.get("track", {}).get("uri")]
        if not uris:
            raise RuntimeError("No Liked Songs found in Spotify library.")
        if shuffle:
            random.shuffle(uris)
        await self._api_request("PUT", "/me/player/play", params=params, json_body={"uris": uris})
        return {"ok": True, "mode": "uris_fallback", "count": len(uris), "device_id": device_id}

    async def play_uri(self, uri: str, device_id: str | None = None, *, shuffle: bool | None = None) -> dict[str, Any]:
        """Play a playlist/album context_uri or a single track URI."""
        if not device_id:
            dev = await self.find_yamaha_device()
            if not dev:
                raise RuntimeError("Yamaha RX-V6A not visible in Spotify Connect devices yet.")
            device_id = dev["id"]

        if shuffle is not None:
            try:
                await self._api_request("PUT", "/me/player/shuffle", params={"state": str(shuffle).lower(), "device_id": device_id})
            except Exception:
                pass

        body = {"uris": [uri]} if ":track:" in uri else {"context_uri": uri}
        await self._api_request("PUT", "/me/player/play", params={"device_id": device_id}, json_body=body)
        return {"ok": True, "uri": uri, "device_id": device_id}

    async def playback_control(self, action: str, device_id: str | None = None) -> None:
        params = {"device_id": device_id} if device_id else None
        if action == "play":
            try:
                await self._api_request("PUT", "/me/player/play", params=params)
            except RuntimeError as exc:
                err_low = str(exc).lower()
                if "404" in err_low or "no active device" in err_low:
                    logger.info("Spotify play hit no active device; attempting RX-V6A recovery")
                    dev = await self.find_yamaha_device(force_refresh=True)
                    if dev and dev.get("id"):
                        await self.transfer_playback(dev["id"], play=True)
                        return
                    raise RuntimeError(
                        "Yamaha RX-V6A is not visible to Spotify yet — select it once in the Spotify phone app to wake Spotify Connect."
                    ) from exc
                raise
        elif action == "pause":
            await self._api_request("PUT", "/me/player/pause", params=params)
        elif action == "next":
            await self._api_request("POST", "/me/player/next", params=params)
        elif action == "previous":
            await self._api_request("POST", "/me/player/previous", params=params)
        else:
            raise ValueError(f"Unsupported Spotify playback action: {action}")

    async def set_shuffle(self, state: bool, device_id: str | None = None) -> None:
        if not device_id:
            cached = getattr(self, "_playback_cache", None) or {}
            device_id = (cached.get("device") or {}).get("id") or cached.get("device_id")
        params: dict[str, Any] = {"state": str(bool(state)).lower()}
        if device_id:
            params["device_id"] = device_id
        await self._api_request("PUT", "/me/player/shuffle", params=params)
        cached = getattr(self, "_playback_cache", None)
        if isinstance(cached, dict):
            cached["shuffle_state"] = bool(state)

    async def get_playlists(self, limit: int = 20) -> list[dict[str, Any]]:
        data = await self._api_request("GET", "/me/playlists", params={"limit": min(limit, 50)})
        out = []
        for pl in (data or {}).get("items") or []:
            out.append({
                "id": pl.get("id"),
                "name": pl.get("name"),
                "uri": pl.get("uri"),
                "tracks": (pl.get("tracks") or {}).get("total", 0),
            })
        return out

    async def search_tracks(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        data = await self._api_request(
            "GET",
            "/search",
            params={"q": query, "type": "track", "limit": min(limit, 10)},
        )
        out = []
        for item in ((data or {}).get("tracks") or {}).get("items") or []:
            artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
            images = (item.get("album") or {}).get("images") or []
            out.append({
                "uri": item.get("uri"),
                "name": item.get("name"),
                "artist": artists,
                "album": (item.get("album") or {}).get("name"),
                "art_url": images[-1].get("url") if images else None,
            })
        return out

    async def search_playlists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        data = await self._api_request(
            "GET",
            "/search",
            params={"q": query, "type": "playlist", "limit": min(limit, 10)},
        )
        out = []
        for item in ((data or {}).get("playlists") or {}).get("items") or []:
            if not isinstance(item, dict) or not item.get("uri"):
                continue
            images = item.get("images") or []
            owner = (item.get("owner") or {}).get("display_name") or ""
            tracks_total = (item.get("tracks") or {}).get("total", 0)
            out.append({
                "uri": item.get("uri"),
                "name": item.get("name") or "Untitled Playlist",
                "owner": owner,
                "tracks": tracks_total,
                "art_url": images[-1].get("url") if images else None,
            })
        return out

    async def add_to_queue(self, uri: str, device_id: str | None = None) -> None:
        params: dict[str, Any] = {"uri": uri}
        if device_id:
            params["device_id"] = device_id
        await self._api_request("POST", "/me/player/queue", params=params)

    async def get_queue(self, limit: int = 5) -> list[dict[str, Any]]:
        data = await self._api_request("GET", "/me/player/queue")
        out = []
        for item in ((data or {}).get("queue") or [])[:limit]:
            artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
            images = (item.get("album") or {}).get("images") or []
            out.append({
                "uri": item.get("uri"),
                "name": item.get("name"),
                "artist": artists,
                "album": (item.get("album") or {}).get("name"),
                "art_url": images[-1].get("url") if images else None,
            })
        return out
