"""Async Navidrome (Subsonic API) + UPnP AVTransport jukebox driver for HA."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import secrets
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape as xml_escape

from async_upnp_client.aiohttp import AiohttpRequester
from async_upnp_client.client_factory import UpnpFactory

logger = logging.getLogger("ha.drivers.navidrome")


def _build_track_didl(stream_url: str, title: str, artist: str = "", album: str = "", mime: str = "audio/flac") -> str:
    """Build DLNA DIDL-Lite metadata compatible with Yamaha RX-V6A and MusicCast 20."""
    proto = (
        f"http-get:*:{mime}:"
        "DLNA.ORG_OP=01;DLNA.ORG_CI=0;"
        "DLNA.ORG_FLAGS=01700000000000000000000000000000"
    )
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        '<item id="0" parentID="-1" restricted="1">'
        f"<dc:title>{xml_escape(title or 'Track')}</dc:title>"
        f"<upnp:artist>{xml_escape(artist or '')}</upnp:artist>"
        f"<upnp:album>{xml_escape(album or '')}</upnp:album>"
        "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"
        f'<res protocolInfo="{proto}">{xml_escape(stream_url)}</res>'
        "</item></DIDL-Lite>"
    )


class NavidromeDriver:
    """Controls Navidrome Subsonic library, server-side queue, and UPnP casting."""

    def __init__(self, config: Dict[str, Any], yamaha: Any = None, mc20: Any = None):
        self.config = config or {}
        self.base_url = str(self.config.get("url") or "http://10.1.1.173:4533").rstrip("/")
        self.username = str(self.config.get("username") or "ha")
        self.password = str(self.config.get("password") or "")
        self.yamaha = yamaha
        self.mc20 = mc20
        self.enabled = bool(self.base_url and self.username and self.password and self.password != "REPLACE_WITH_HA_PASSWORD")

        self._queue: List[Dict[str, Any]] = []
        self._orig_queue: List[Dict[str, Any]] = []
        self._shuffle: bool = False
        self._current_format: str = ""
        self._next_queued_id: Optional[str] = None
        self._index: int = -1
        self._target: str = "zone2"
        self._playback: str = "stopped"  # playing | paused | stopped
        self._started_at: float = 0.0
        self._paused_pos: float = 0.0
        self._lock = asyncio.Lock()
        self._watcher_task: Optional[asyncio.Task] = None

    def _auth_params(self) -> Dict[str, str]:
        salt = secrets.token_hex(6)
        token = hashlib.md5(f"{self.password}{salt}".encode("utf-8")).hexdigest()
        return {
            "u": self.username,
            "t": token,
            "s": salt,
            "v": "1.16.1",
            "c": "HomeAutomation",
            "f": "json",
        }

    def _build_url(self, endpoint: str, extra: Optional[Dict[str, Any]] = None) -> str:
        params = self._auth_params()
        if extra:
            for k, v in extra.items():
                if v is not None:
                    params[k] = str(v)
        return f"{self.base_url}/rest/{endpoint}?{urllib.parse.urlencode(params)}"

    def _get_json_sync(self, endpoint: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self._build_url(endpoint, extra)
        req = urllib.request.Request(url, headers={"User-Agent": "HA-Navidrome/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        sub = data.get("subsonic-response") or {}
        if sub.get("status") != "ok":
            err = (sub.get("error") or {}).get("message") or "Subsonic API error"
            raise RuntimeError(err)
        return sub

    async def _get_json(self, endpoint: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return await asyncio.to_thread(self._get_json_sync, endpoint, extra)

    def stream_url(self, song_id: str, time_offset: int = 0) -> str:
        """Return a Subsonic stream URL transcoded to MP3 for reliable Yamaha/MC20 UPnP playback."""
        if time_offset > 0:
            return self._build_url("stream.view", {"id": song_id, "format": "mp3", "maxBitRate": "320", "timeOffset": str(int(time_offset))})
        return self._build_url("stream.view", {"id": song_id, "format": "flac_rg"})

    def cover_art_bytes_sync(self, art_id: str, size: int = 400) -> bytes:
        url = self._build_url("getCoverArt.view", {"id": art_id, "size": size})
        req = urllib.request.Request(url, headers={"User-Agent": "HA-Navidrome/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.read()

    def _norm_song(self, s: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": str(s.get("id", "")),
            "title": str(s.get("title", "Unknown")),
            "artist": str(s.get("artist", "")),
            "album": str(s.get("album", "")),
            "duration": int(s.get("duration") or 0),
            "coverArt": str(s.get("coverArt") or ""),
        }

    async def search_songs(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        sub = await self._get_json("search3.view", {"query": query, "songCount": limit, "albumCount": 0, "artistCount": 0})
        songs = (sub.get("searchResult3") or {}).get("song") or []
        return [self._norm_song(s) for s in songs]

    async def get_playlists(self, query: str = "") -> List[Dict[str, Any]]:
        sub = await self._get_json("getPlaylists.view")
        pls = (sub.get("playlists") or {}).get("playlist") or []
        q = (query or "").strip().lower()
        out = []
        for p in pls:
            name = str(p.get("name", ""))
            if q and q not in name.lower():
                continue
            out.append({
                "id": str(p.get("id", "")),
                "name": name,
                "songCount": int(p.get("songCount") or 0),
                "duration": int(p.get("duration") or 0),
                "coverArt": str(p.get("coverArt") or ""),
            })
        return out

    async def get_playlist_songs(self, playlist_id: str) -> List[Dict[str, Any]]:
        sub = await self._get_json("getPlaylist.view", {"id": playlist_id})
        entries = (sub.get("playlist") or {}).get("entry") or []
        return [self._norm_song(s) for s in entries]

    async def _upnp_avtransport(self, host: str, port: int = 49154):
        desc_url = f"http://{host}:{port}/MediaRenderer/desc.xml"
        requester = AiohttpRequester(timeout=6)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device(desc_url)
        return device.service("urn:schemas-upnp-org:service:AVTransport:1")

    async def _cast_to_target(self, song: Dict[str, Any], target: str, time_offset: int = 0) -> None:
        url = self.stream_url(song["id"], time_offset=time_offset)
        if time_offset > 0:
            mime = "audio/mpeg"
            self._current_format = "mp3"
        else:
            mime = "audio/flac"
            suf = (song.get("suffix") or "flac").strip().lower()
            self._current_format = "FLAC" if suf == "flac" else suf
        meta = _build_track_didl(url, song["title"], song["artist"], song["album"], mime=mime)

        if target == "mc20" and self.mc20:
            await self.mc20.unlink_from_rxv6a()
            await self.mc20.set_power(True)
            avt = await self._upnp_avtransport(self.mc20.host, 49154)
            try:
                await avt.async_call_action("Stop", InstanceID=0)
            except Exception:
                pass
            await avt.async_call_action("SetAVTransportURI", InstanceID=0, CurrentURI=url, CurrentURIMetaData=meta)
            await avt.async_call_action("Play", InstanceID=0, Speed="1")
            return

        if not self.yamaha:
            raise RuntimeError("Yamaha driver unavailable")

        # Snapshot Main Zone if it was NOT requested, so we can restore it after UPnP Play
        main_snap = None
        if target in ("zone2", "zone2+mc20"):
            try:
                main_before = await self.yamaha._yxc_get("main/getStatus")
                main_snap = {
                    "power": (main_before or {}).get("power", "standby"),
                    "input": (main_before or {}).get("input", ""),
                }
            except Exception:
                main_snap = None

        # Power on requested RX-V6A zone(s)
        if target in ("main", "all"):
            await self.yamaha.set_power("main", True)
        if target in ("zone2", "zone2+mc20", "all"):
            await self.yamaha.set_power("zone2", True)
            await self.yamaha.set_input("zone2", "server")

        # Link or unlink MC20 as requested
        if self.mc20:
            if target == "zone2+mc20":
                await self.mc20.link_to_rxv6a("zone2")
            elif target == "all":
                await self.mc20.link_to_rxv6a("main")
            else:
                await self.mc20.unlink_from_rxv6a()

        avt = await self._upnp_avtransport(self.yamaha.host, getattr(self.yamaha, "upnp_port", 49154))
        await avt.async_call_action("SetAVTransportURI", InstanceID=0, CurrentURI=url, CurrentURIMetaData=meta)
        await avt.async_call_action("Play", InstanceID=0, Speed="1")

        # Restore Main Zone if the RX-V6A auto-switched it to 'server' during UPnP Play
        if main_snap is not None:
            await asyncio.sleep(1.0)
            try:
                prev_power = main_snap.get("power", "standby")
                prev_input = main_snap.get("input", "")
                if prev_power == "on" and prev_input and prev_input != "server":
                    await self.yamaha.set_input("main", prev_input)
                elif prev_power != "on":
                    await self.yamaha.set_power("main", False)
                await self.yamaha.set_input("zone2", "server")
            except Exception:
                pass

    async def _send_upnp_action(self, action: str, **kwargs) -> None:
        host = self.mc20.host if (self._target == "mc20" and self.mc20) else (self.yamaha.host if self.yamaha else "")
        if not host:
            return
        port = 49154 if self._target == "mc20" else getattr(self.yamaha, "upnp_port", 49154)
        avt = await self._upnp_avtransport(host, port)
        await avt.async_call_action(action, InstanceID=0, **kwargs)

    async def _queue_next_track_uri(self) -> bool:
        """Pre-load the next track via SetNextAVTransportURI for gapless transitions."""
        if self._playback != "playing" or not (0 <= self._index + 1 < len(self._queue)):
            self._next_queued_id = None
            return False
        next_song = self._queue[self._index + 1]
        next_id = next_song.get("id")
        if next_id and next_id == self._next_queued_id:
            return True
        host = self.mc20.host if (self._target == "mc20" and self.mc20) else (self.yamaha.host if self.yamaha else "")
        if not host:
            return False
        port = 49154 if self._target == "mc20" else getattr(self.yamaha, "upnp_port", 49154)
        try:
            # Build stream URL and MIME matching cast logic
            suf = (next_song.get("suffix") or "flac").strip().lower()
            url = self.stream_url(next_id)
            mime = "audio/mpeg" if suf == "mp3" else f"audio/{suf}"
            meta = _build_track_didl(url, next_song["title"], next_song["artist"], next_song["album"], mime=mime)
            avt = await self._upnp_avtransport(host, port)
            await avt.async_call_action(
                "SetNextAVTransportURI",
                InstanceID=0,
                NextURI=url,
                NextURIMetaData=meta,
            )
            self._next_queued_id = next_id
            logger.info("Pre-queued next track via SetNextAVTransportURI: %s", next_song.get("title", ""))
            return True
        except Exception as exc:
            logger.warning("SetNextAVTransportURI unsupported or failed (%s); will fall back to auto-advance", exc)
            self._next_queued_id = None
            return False

    def current_position(self) -> float:
        if self._playback == "playing" and self._started_at:
            return max(0.0, self._paused_pos + (time.time() - self._started_at))
        return max(0.0, self._paused_pos)

    def get_state(self) -> Dict[str, Any]:
        current = self._queue[self._index] if 0 <= self._index < len(self._queue) else None
        up_next = self._queue[self._index + 1 : self._index + 6] if self._index >= 0 else self._queue[:5]
        return {
            "enabled": self.enabled,
            "target": self._target,
            "playback": self._playback,
            "current": current,
            "position_sec": round(self.current_position(), 1),
            "duration_sec": int(current.get("duration") or 0) if current else 0,
            "up_next": up_next,
            "queue_length": len(self._queue),
            "index": self._index,
            "shuffle": self._shuffle,
            "format": self._current_format,
        }

    async def play_index(self, index: int, target: Optional[str] = None) -> Dict[str, Any]:
        async with self._lock:
            if target:
                self._target = target
            if not (0 <= index < len(self._queue)):
                return self.get_state()
            self._index = index
            song = self._queue[self._index]
            await self._cast_to_target(song, self._target)
            self._playback = "playing"
            self._started_at = time.time()
            self._paused_pos = 0.0
            self._ensure_watcher()
            return self.get_state()

    async def play_playlist(self, playlist_id: str, target: Optional[str] = None) -> Dict[str, Any]:
        songs = await self.get_playlist_songs(playlist_id)
        if not songs:
            raise RuntimeError("Playlist is empty")
        async with self._lock:
            self._orig_queue = list(songs)
            if self._shuffle:
                shuffled = list(songs)
                random.shuffle(shuffled)
                self._queue = shuffled
            else:
                self._queue = list(songs)
            self._index = 0
            if target:
                self._target = target
            await self._cast_to_target(self._queue[0], self._target)
            self._playback = "playing"
            self._started_at = time.time()
            self._paused_pos = 0.0
            self._ensure_watcher()
            return self.get_state()

    async def add_to_queue(self, song: Dict[str, Any], play_now: bool = False, target: Optional[str] = None) -> Dict[str, Any]:
        async with self._lock:
            norm = self._norm_song(song)
            self._orig_queue.append(norm)
            self._queue.append(norm)
            if target:
                self._target = target
            if play_now or self._index < 0:
                self._index = len(self._queue) - 1
                await self._cast_to_target(self._queue[self._index], self._target)
                self._playback = "playing"
                self._started_at = time.time()
                self._paused_pos = 0.0
            return self.get_state()

    async def set_target(self, target: str) -> Dict[str, Any]:
        async with self._lock:
            old_target = self._target
            if target == old_target:
                return self.get_state()
            self._target = target

            if self._playback == "playing" and 0 <= self._index < len(self._queue):
                yamaha_targets = {"main", "zone2", "zone2+mc20", "all"}

                # Case A: Both old and new are on RX-V6A — link/unlink/power without restarting stream!
                if old_target in yamaha_targets and target in yamaha_targets and self.yamaha:
                    if target in ("main", "all"):
                        await self.yamaha.set_power("main", True)
                    if target in ("zone2", "zone2+mc20", "all"):
                        await self.yamaha.set_power("zone2", True)
                    if self.mc20:
                        if target == "zone2+mc20":
                            await self.mc20.link_to_rxv6a("zone2")
                        elif target == "all":
                            await self.mc20.link_to_rxv6a("main")
                        else:
                            await self.mc20.unlink_from_rxv6a()
                    logger.info("Navidrome live target update (no restart): %s -> %s", old_target, target)
                    return self.get_state()

                # Case B: Switching between MC20 standalone and RX-V6A — preserve position & stop old host
                pos = max(0, int(self.current_position()))

                # Stop old renderer so we don't leave dual streams running
                try:
                    if old_target == "mc20" and self.mc20:
                        old_avt = await self._upnp_avtransport(self.mc20.host, 49154)
                        await old_avt.async_call_action("Stop", InstanceID=0)
                    elif old_target in yamaha_targets and self.yamaha:
                        old_avt = await self._upnp_avtransport(
                            self.yamaha.host, getattr(self.yamaha, "upnp_port", 49154)
                        )
                        await old_avt.async_call_action("Stop", InstanceID=0)
                except Exception as exc:
                    logger.warning("Failed to stop previous renderer (%s): %s", old_target, exc)

                await self._cast_to_target(self._queue[self._index], self._target, time_offset=pos)
                self._paused_pos = float(pos)
                self._started_at = time.time()
                self._next_queued_id = None
                logger.info("Navidrome stream handoff %s -> %s at %ds", old_target, target, pos)
            return self.get_state()

    async def pause(self) -> Dict[str, Any]:
        async with self._lock:
            if self._playback == "playing":
                self._paused_pos = self.current_position()
                self._playback = "paused"
                try:
                    await self._send_upnp_action("Pause")
                except Exception as exc:
                    logger.warning("Navidrome UPnP pause failed: %s", exc)
            return self.get_state()

    async def resume(self) -> Dict[str, Any]:
        async with self._lock:
            if self._playback == "paused" and 0 <= self._index < len(self._queue):
                pos = max(0, int(self._paused_pos))
                await self._cast_to_target(self._queue[self._index], self._target, time_offset=pos)
                self._started_at = time.time()
                self._playback = "playing"
                self._ensure_watcher()
            elif self._playback == "stopped" and 0 <= self._index < len(self._queue):
                await self._cast_to_target(self._queue[self._index], self._target)
                self._started_at = time.time()
                self._paused_pos = 0.0
                self._playback = "playing"
                self._ensure_watcher()
            return self.get_state()

    async def stop(self) -> Dict[str, Any]:
        async with self._lock:
            self._playback = "stopped"
            self._paused_pos = 0.0
            self._started_at = 0.0
            self._current_format = ""
            for host, port in (
                [(self.yamaha.host, getattr(self.yamaha, "upnp_port", 49154))] if self.yamaha else []
            ) + ([(self.mc20.host, 49154)] if self.mc20 else []):
                try:
                    avt = await self._upnp_avtransport(host, port)
                    await avt.async_call_action("Stop", InstanceID=0)
                except Exception as exc:
                    logger.warning("Navidrome UPnP stop failed on %s: %s", host, exc)
            return self.get_state()

    async def seek(self, position_sec: float) -> Dict[str, Any]:
        async with self._lock:
            pos = max(0, int(position_sec))
            h, rem = divmod(pos, 3600)
            m, s = divmod(rem, 60)
            rel_time = f"{h:02d}:{m:02d}:{s:02d}"
            try:
                await self._send_upnp_action("Seek", Unit="REL_TIME", Target=rel_time)
            except Exception as exc:
                logger.info("Navidrome UPnP Seek(%s) rejected (%s); falling back to timeOffset re-cast", rel_time, exc)
                if 0 <= self._index < len(self._queue):
                    await self._cast_to_target(self._queue[self._index], self._target, time_offset=pos)
            self._paused_pos = float(pos)
            self._started_at = time.time()
            return self.get_state()

    async def next_track(self) -> Dict[str, Any]:
        if self._index + 1 < len(self._queue):
            return await self.play_index(self._index + 1)
        return await self.stop()

    async def prev_track(self) -> Dict[str, Any]:
        if self._index > 0:
            return await self.play_index(self._index - 1)
        return await self.play_index(0)

    async def toggle_shuffle(self) -> Dict[str, Any]:
        async with self._lock:
            self._shuffle = not self._shuffle
            if not self._queue:
                return self.get_state()

            current = self._queue[self._index] if 0 <= self._index < len(self._queue) else None
            if self._shuffle:
                # Keep current track at index 0 and shuffle the remaining tracks
                rest = [s for i, s in enumerate(self._queue) if i != self._index]
                random.shuffle(rest)
                self._queue = ([current] + rest) if current is not None else rest
                self._index = 0 if current is not None else -1
            else:
                # Restore original queue order and keep current track selected
                if self._orig_queue:
                    self._queue = list(self._orig_queue)
                    if current is not None:
                        try:
                            self._index = next(i for i, s in enumerate(self._queue) if s.get("id") == current.get("id"))
                        except StopIteration:
                            self._index = 0
            return self.get_state()

    def _ensure_watcher(self) -> None:
        if self._watcher_task is None or self._watcher_task.done():
            try:
                loop = asyncio.get_running_loop()
                self._watcher_task = loop.create_task(self._auto_advance_loop())
            except RuntimeError:
                pass

    async def _auto_advance_loop(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            try:
                if self._playback != "playing" or not (0 <= self._index < len(self._queue)):
                    continue
                cur = self._queue[self._index]
                dur = int(cur.get("duration") or 0)
                pos = self.current_position()
                # Pre-queue the next track ~20s before the end so we never overwrite an unconsumed NextURI
                if dur > 0 and pos >= max(3.0, dur - 20.0) and (0 <= self._index + 1 < len(self._queue)):
                    next_song = self._queue[self._index + 1]
                    if self._next_queued_id != next_song.get("id"):
                        await self._queue_next_track_uri()
                if dur <= 0:
                    continue
                if pos >= dur:
                    next_song = self._queue[self._index + 1] if (self._index + 1 < len(self._queue)) else None
                    if next_song and self._next_queued_id == next_song.get("id"):
                        # Renderer already has NextURI buffered — just advance local state cleanly
                        self._index += 1
                        self._paused_pos = 0.0
                        self._started_at = time.time()
                        self._next_queued_id = None
                        suf = (next_song.get("suffix") or "flac").strip().lower()
                        self._current_format = "FLAC" if suf == "flac" else suf
                        logger.info("Navidrome gapless handoff -> %s", next_song.get("title", ""))
                    else:
                        logger.info("Navidrome track finished (%s), auto-advancing", cur.get("title", ""))
                        await self.next_track()
            except Exception as exc:
                logger.warning("Navidrome auto-advance check failed: %s", exc)
