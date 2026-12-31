"""Async Yamaha RX-V6A (YXC + UPnP AVTransport) driver for HA."""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import aiohttp
from async_upnp_client.aiohttp import AiohttpRequester
from async_upnp_client.client_factory import UpnpFactory

from drivers.base import StateHub, clamp_int, utc_now_iso

logger = logging.getLogger("ha.drivers.yamaha")

VALID_ZONES = ("main", "zone2")


def _build_subwave_didl(stream_url: str, title: str = "The Furry Groove (SUB/WAVE)") -> str:
    """Build DLNA DIDL-Lite metadata compatible with Yamaha RX-V6A AAC ADTS playback."""
    safe_url = xml_escape(stream_url)
    safe_title = xml_escape(title)
    protocol_info = (
        "http-get:*:audio/vnd.dlna.adts:"
        "DLNA.ORG_PN=AAC_ADTS;DLNA.ORG_OP=00;DLNA.ORG_CI=0;"
        "DLNA.ORG_FLAGS=01700000000000000000000000000000"
    )
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        '<item id="0" parentID="-1" restricted="1">'
        f"<dc:title>{safe_title}</dc:title>"
        "<upnp:class>object.item.audioItem.audioBroadcast</upnp:class>"
        f'<res protocolInfo="{protocol_info}">{safe_url}</res>'
        "</item>"
        "</DIDL-Lite>"
    )


def _default_zone_state(zone: str) -> dict[str, Any]:
    return {
        "zone": zone,
        "power": "standby",
        "on": False,
        "volume": 0,
        "volume_display": 0.0,
        "max_volume": 161,
        "mute": False,
        "input": "",
        "input_text": "",
    }


class YamahaDriver:
    """Controls Yamaha RX-V6A via YXC HTTP API and UPnP AVTransport."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        hub: StateHub | None = None,
    ) -> None:
        self.config = copy.deepcopy(config or {})
        self.hub = hub
        self.mock = bool(self.config.get("mock", False))
        self._queued_volume: dict[str, float | None] = {"main": None, "zone2": None}

        self.host = str(self.config.get("host") or "10.1.1.142").strip()
        self.upnp_port = int(self.config.get("upnp_port") or 49154)
        self.upnp_desc_url = str(
            self.config.get("upnp_desc_url")
            or f"http://{self.host}:{self.upnp_port}/MediaRenderer/desc.xml"
        ).strip()
        self.subwave_stream_url = str(
            self.config.get("subwave_stream_url") or "http://10.1.1.126:3005/stream.aac"
        ).strip()
        self.subwave_now_playing_url = str(
            self.config.get("subwave_now_playing_url")
            or "http://10.1.1.126:3005/api/now-playing"
        ).strip()
        self.poll_interval_s = float(self.config.get("poll_interval_s") or 15.0)
        self.timeout_s = float(self.config.get("timeout_s") or 5.0)

        self._session: aiohttp.ClientSession | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._cmd_lock = asyncio.Lock()
        self._started = False

        self._state: dict[str, Any] = {
            "online": False,
            "mock": self.mock,
            "host": self.host,
            "zones": {
                "main": _default_zone_state("main"),
                "zone2": _default_zone_state("zone2"),
            },
            "subwave_playing": False,
            "now_playing": None,
            "last_updated_utc": None,
            "last_error": None,
        }

    @property
    def _yxc_base(self) -> str:
        return f"http://{self.host}/YamahaExtendedControl/v1"

    def snapshot(self) -> dict[str, Any]:
        snap = copy.deepcopy(self._state)
        zones_dict = snap.get("zones") or {}
        for z in ("main", "zone2"):
            if z in zones_dict:
                if zones_dict[z].get("on"):
                    self._queued_volume[z] = None
                zones_dict[z]["queued_volume"] = self._queued_volume.get(z)
        return snap

    def get_state(self) -> dict[str, Any]:
        return self.snapshot()

    def _publish(self) -> None:
        snap = self.snapshot()
        if self.hub is not None:
            self.hub.publish("yamaha", snap)
        cb = getattr(self, "on_state_change", None)
        if callable(cb):
            try:
                cb(snap)
            except Exception as exc:
                logger.warning("Yamaha on_state_change callback error: %s", exc)

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.timeout_s)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def start(self, poll_now: bool = True) -> None:
        if self._started:
            return
        self._started = True
        if self.mock:
            self._state["online"] = True
            self._state["zones"]["main"].update(
                {"power": "on", "on": True, "volume": 80, "volume_display": 40.0, "input": "server", "input_text": "SERVER"}
            )
            self._state["zones"]["zone2"].update(
                {"power": "standby", "on": False, "volume": 70, "volume_display": 35.0, "input": "server", "input_text": "SERVER"}
            )
            self._state["last_updated_utc"] = utc_now_iso()
            self._publish()
            return

        await self._ensure_session()
        if poll_now:
            await self.refresh()
        self._poll_task = asyncio.create_task(self._poll_loop(), name="yamaha-poll")

    async def stop(self) -> None:
        self._started = False
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _poll_loop(self) -> None:
        while self._started:
            try:
                await asyncio.sleep(self.poll_interval_s)
                await self.refresh()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Yamaha poll error: %s", exc)

    async def _yxc_get(self, path: str) -> dict[str, Any]:
        session = await self._ensure_session()
        url = f"{self._yxc_base}/{path.lstrip('/')}"
        async with session.get(url) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise ValueError(f"Unexpected YXC payload from {path}")
            return data

    def _parse_zone_status(self, zone: str, raw: dict[str, Any]) -> dict[str, Any]:
        max_vol = int(raw.get("max_volume") or 161)
        vol = clamp_int(raw.get("volume", 0), 0, max_vol)
        power = str(raw.get("power") or "standby").lower()
        return {
            "zone": zone,
            "power": power,
            "on": power == "on",
            "volume": vol,
            "volume_display": round(vol / 2.0, 1),
            "max_volume": max_vol,
            "mute": bool(raw.get("mute", False)),
            "input": str(raw.get("input") or ""),
            "input_text": str(raw.get("input_text") or "").strip(),
            "dialogue_level": clamp_int(raw.get("dialogue_level", 0), 0, 3),
            "sound_program": str(raw.get("sound_program") or "").strip().lower(),
            "direct": bool(raw.get("direct", False)),
            "enhancer": bool(raw.get("enhancer", False)),
            "extra_bass": bool(raw.get("extra_bass", False)),
            "adaptive_drc": bool(raw.get("adaptive_drc", False)),
        }

    async def _fetch_now_playing(self) -> dict[str, Any] | None:
        if self.mock or not self.subwave_now_playing_url:
            return None
        try:
            session = await self._ensure_session()
            async with session.get(self.subwave_now_playing_url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    return None
                np = data.get("nowPlaying") or {}
                dj = data.get("dj") or {}
                show = data.get("activeShow") or {}
                listeners = data.get("listeners") or {}
                stream = data.get("stream") or {}
                ctx = data.get("context") or {}
                return {
                    "title": np.get("title") or "",
                    "artist": np.get("artist") or "",
                    "album": np.get("album") or "",
                    "subsonic_id": np.get("subsonic_id") or "",
                    "year": np.get("year"),
                    "genre": np.get("genre") or "",
                    "bpm": np.get("bpm"),
                    "musical_key": np.get("musicalKey") or "",
                    "moods": np.get("moods") if isinstance(np.get("moods"), list) else [],
                    "energy": np.get("energy") or "",
                    "show": show.get("name") or "",
                    "dj": dj.get("name") or "",
                    "dj_tagline": dj.get("tagline") or "",
                    "dj_avatar_id": (str(dj.get("avatar") or "").rstrip("/").split("/")[-1]),
                    "station": dj.get("station") or "The Furry Groove",
                    "listeners": listeners.get("current"),
                    "bitrate": data.get("streamBitrate") or stream.get("bitrate"),
                    "dominant_mood": ctx.get("dominantMood") or "",
                    "stream_online": bool(data.get("streamOnline", True)),
                }
        except Exception:
            return None

    async def refresh(self) -> dict[str, Any]:
        if self.mock:
            self._state["last_updated_utc"] = utc_now_iso()
            self._publish()
            return self.snapshot()

        try:
            main_raw, z2_raw, func_raw = await asyncio.gather(
                self._yxc_get("main/getStatus"),
                self._yxc_get("zone2/getStatus"),
                self._yxc_get("system/getFuncStatus"),
            )
            self._state["zones"]["main"] = self._parse_zone_status("main", main_raw)
            self._state["zones"]["zone2"] = self._parse_zone_status("zone2", z2_raw)
            self._state["party_mode"] = bool(func_raw.get("party_mode", False))
            self._state["online"] = True
            self._state["last_error"] = None

            any_server_on = any(
                z["on"] and z["input"] == "server"
                for z in self._state["zones"].values()
            )
            if not any_server_on:
                self._state["subwave_playing"] = False

            self._state["now_playing"] = await self._fetch_now_playing()

            self._state["last_updated_utc"] = utc_now_iso()
        except Exception as exc:
            self._state["online"] = False
            self._state["last_error"] = f"{type(exc).__name__}: {exc}"
            self._state["last_updated_utc"] = utc_now_iso()
            logger.warning("Yamaha refresh failed: %s", exc)

        self._publish()
        return self.snapshot()

    def _resolve_zones(self, zone: str) -> list[str]:
        z = str(zone or "main").strip().lower()
        if z == "both":
            return ["main", "zone2"]
        if z in VALID_ZONES:
            return [z]
        raise ValueError(f"Invalid zone '{zone}'. Expected 'main', 'zone2', or 'both'.")

    async def get_netusb_play_info(self) -> dict[str, Any]:
        """Query local Yamaha YXC netusb/getPlayInfo (zero external API calls)."""
        raw = await self._yxc_get("netusb/getPlayInfo")
        art_path = str(raw.get("albumart_url") or "").strip()
        return {
            "ok": True,
            "input": str(raw.get("input") or "").lower(),
            "playback": str(raw.get("playback") or "stop").lower(),
            "artist": str(raw.get("artist") or ""),
            "album": str(raw.get("album") or ""),
            "track": str(raw.get("track") or ""),
            "shuffle": str(raw.get("shuffle") or "off").lower() == "on",
            "repeat": str(raw.get("repeat") or "off").lower(),
            "albumart_path": art_path,
            "albumart_id": raw.get("albumart_id"),
        }

    async def fetch_subwave_avatar(self, persona_id: str) -> tuple[bytes, str] | None:
        """Fetch a SUB/WAVE DJ persona avatar over the LAN."""
        pid = (persona_id or "").strip()
        if not pid or not self.subwave_now_playing_url:
            return None
        base = self.subwave_now_playing_url.split("/api/")[0].rstrip("/")
        url = f"{base}/api/persona-avatar/{pid}"
        try:
            session = await self._ensure_session()
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                ctype = resp.headers.get("Content-Type") or "image/webp"
                data = await resp.read()
                return (data, ctype) if data else None
        except Exception:
            return None

    async def get_signal_info(self) -> dict[str, Any]:
        """Query local Yamaha YXC main/getSignalInfo (zero external API calls)."""
        if self.mock:
            return {"ok": True, "format": "FLAC", "fs": "44.1 kHz", "bit": "16-bit", "is_lossless": True}
        raw = await self._yxc_get("main/getSignalInfo")
        audio = raw.get("audio") or {}
        fmt = str(audio.get("format") or "").strip()
        fs = str(audio.get("fs") or "").strip()
        bit = str(audio.get("bit") or "").strip()
        is_lossless = fmt.upper() in ("FLAC", "ALAC", "WAV", "AIFF", "DSD")
        return {
            "ok": True,
            "format": fmt,
            "fs": fs,
            "bit": bit,
            "is_lossless": is_lossless,
        }

    async def set_power(self, zone: str, on: bool) -> dict[str, Any]:
        zones = self._resolve_zones(zone)
        mode = "on" if on else "standby"
        async with self._cmd_lock:
            if self.mock:
                for z in zones:
                    self._state["zones"][z]["power"] = mode
                    self._state["zones"][z]["on"] = on
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            await asyncio.gather(
                *(self._yxc_get(f"{z}/setPower?power={mode}") for z in zones)
            )
            if on:
                queued_tasks = []
                for z in zones:
                    q_disp = self._queued_volume.get(z)
                    if q_disp is not None:
                        max_v = int(self._state["zones"][z].get("max_volume") or 161)
                        raw = clamp_int(q_disp * 2.0, 0, max_v)
                        queued_tasks.append((z, raw))
                if queued_tasks:
                    await asyncio.sleep(0.4)
                    await asyncio.gather(
                        *(self._yxc_get(f"{z}/setVolume?volume={raw}") for z, raw in queued_tasks)
                    )
                    for z, _ in queued_tasks:
                        self._queued_volume[z] = None
            return await self.refresh()

    async def set_mute(self, zone: str, muted: bool) -> dict[str, Any]:
        zones = self._resolve_zones(zone)
        val = "true" if muted else "false"
        async with self._cmd_lock:
            if self.mock:
                for z in zones:
                    self._state["zones"][z]["mute"] = bool(muted)
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            await asyncio.gather(
                *(self._yxc_get(f"{z}/setMute?enable={val}") for z in zones)
            )
            return await self.refresh()

    async def set_volume(self, zone: str, display_level: float) -> dict[str, Any]:
        """Set volume using display units (0.0–80.5; 0.5 dB steps = 2x raw)."""
        zones = self._resolve_zones(zone)
        async with self._cmd_lock:
            if self.mock:
                for z in zones:
                    max_v = int(self._state["zones"][z].get("max_volume") or 161)
                    raw = clamp_int(display_level * 2.0, 0, max_v)
                    self._state["zones"][z]["volume"] = raw
                    self._state["zones"][z]["volume_display"] = round(raw / 2.0, 1)
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            tasks = []
            for z in zones:
                max_v = int(self._state["zones"][z].get("max_volume") or 161)
                raw = clamp_int(display_level * 2.0, 0, max_v)
                disp = round(raw / 2.0, 1)
                if not self._state["zones"][z].get("on"):
                    self._queued_volume[z] = disp
                    self._state["zones"][z]["volume"] = raw
                    self._state["zones"][z]["volume_display"] = disp
                    self._state["zones"][z]["queued_volume"] = disp
                else:
                    self._queued_volume[z] = None
                    self._state["zones"][z]["queued_volume"] = None
                    tasks.append(self._yxc_get(f"{z}/setVolume?volume={raw}"))
            if not tasks:
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()
            await asyncio.gather(*tasks)
            return await self.refresh()

    async def step_volume(self, zone: str, delta_display: float) -> dict[str, Any]:
        """Adjust volume relatively in display units (e.g. +2.5 or -2.5)."""
        zones = self._resolve_zones(zone)
        async with self._cmd_lock:
            if self.mock:
                for z in zones:
                    cur = float(self._state["zones"][z].get("volume_display") or 0.0)
                    max_v = int(self._state["zones"][z].get("max_volume") or 161)
                    raw = clamp_int((cur + delta_display) * 2.0, 0, max_v)
                    self._state["zones"][z]["volume"] = raw
                    self._state["zones"][z]["volume_display"] = round(raw / 2.0, 1)
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            tasks = []
            for z in zones:
                is_on = bool(self._state["zones"][z].get("on"))
                if not is_on and self._queued_volume.get(z) is not None:
                    cur = float(self._queued_volume[z])
                else:
                    cur = float(self._state["zones"][z].get("volume_display") or 0.0)
                max_v = int(self._state["zones"][z].get("max_volume") or 161)
                raw = clamp_int((cur + delta_display) * 2.0, 0, max_v)
                disp = round(raw / 2.0, 1)
                if not is_on:
                    self._queued_volume[z] = disp
                    self._state["zones"][z]["volume"] = raw
                    self._state["zones"][z]["volume_display"] = disp
                    self._state["zones"][z]["queued_volume"] = disp
                else:
                    self._queued_volume[z] = None
                    self._state["zones"][z]["queued_volume"] = None
                    tasks.append(self._yxc_get(f"{z}/setVolume?volume={raw}"))
            if not tasks:
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()
            await asyncio.gather(*tasks)
            return await self.refresh()

    async def set_input(self, zone: str, input_name: str) -> dict[str, Any]:
        zones = self._resolve_zones(zone)
        clean = str(input_name).strip()
        async with self._cmd_lock:
            if self.mock:
                for z in zones:
                    self._state["zones"][z]["input"] = clean
                    self._state["zones"][z]["input_text"] = clean.upper()
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            await asyncio.gather(
                *(self._yxc_get(f"{z}/setInput?input={clean}") for z in zones)
            )
            return await self.refresh()

    async def set_party_mode(self, enable: bool) -> dict[str, Any]:
        flag = "true" if enable else "false"
        if self.mock:
            self._state["party_mode"] = bool(enable)
            self._state["last_updated_utc"] = utc_now_iso()
            self._publish()
            return self.snapshot()
        await self._yxc_get(f"system/setPartyMode?enable={flag}")
        await asyncio.sleep(0.25)
        return await self.refresh()

    async def set_sound_mode(self, mode: str) -> dict[str, Any]:
        clean = str(mode or "").strip().lower()
        allowed = {"straight", "all_ch_stereo", "surr_decoder", "pure_direct"}
        if clean not in allowed:
            raise ValueError(f"Unsupported sound mode: {mode}")
        if self.mock:
            main = self._state["zones"]["main"]
            if clean == "pure_direct":
                main["direct"] = True
            else:
                main["direct"] = False
                main["sound_program"] = clean
            self._state["last_updated_utc"] = utc_now_iso()
            self._publish()
            return self.snapshot()
        if clean == "pure_direct":
            await self._yxc_get("main/setDirect?enable=true")
        else:
            if self._state.get("zones", {}).get("main", {}).get("direct"):
                await self._yxc_get("main/setDirect?enable=false")
            await self._yxc_get(f"main/setSoundProgram?program={clean}")
        await asyncio.sleep(0.2)
        return await self.refresh()

    async def set_audio_toggle(self, feature: str, enable: bool) -> dict[str, Any]:
        clean = str(feature or "").strip().lower()
        endpoints = {
            "enhancer": "main/setEnhancer",
            "extra_bass": "main/setExtraBass",
            "adaptive_drc": "main/setAdaptiveDrc",
        }
        if clean not in endpoints:
            raise ValueError(f"Unsupported audio toggle: {feature}")
        flag = "true" if enable else "false"
        if self.mock:
            self._state["zones"]["main"][clean] = bool(enable)
            self._state["last_updated_utc"] = utc_now_iso()
            self._publish()
            return self.snapshot()
        await self._yxc_get(f"{endpoints[clean]}?enable={flag}")
        await asyncio.sleep(0.2)
        return await self.refresh()

    async def set_dialogue_level(self, level: int) -> dict[str, Any]:
        lvl = int(level)
        if lvl < 0 or lvl > 3:
            raise ValueError("dialogue_level must be between 0 and 3.")
        if self.mock:
            self._state["zones"]["main"]["dialogue_level"] = lvl
            self._state["last_updated_utc"] = utc_now_iso()
            self._publish()
            return self.snapshot()
        await self._yxc_get(f"main/setDialogueLevel?value={lvl}")
        await asyncio.sleep(0.2)
        return await self.refresh()

    async def _get_av_transport(self):
        requester = AiohttpRequester(timeout=self.timeout_s)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device(self.upnp_desc_url)
        service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
        if service is None:
            raise RuntimeError("AVTransport:1 service not found on Yamaha RX-V6A")
        return service

    async def play_subwave(self, zone: str = "both") -> dict[str, Any]:
        """Power on target zone(s), switch to 'server', and start SUB/WAVE via UPnP."""
        zones = self._resolve_zones(zone)
        zone2_only = zones == ["zone2"]
        async with self._cmd_lock:
            if self.mock:
                for z in zones:
                    self._state["zones"][z].update(
                        {"power": "on", "on": True, "input": "server", "input_text": "SERVER"}
                    )
                self._state["subwave_playing"] = True
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            # Disable Party Mode and snapshot Main Zone on Zone 2-only play
            prev_main_power = None
            prev_main_input = None
            if zone2_only:
                try:
                    await self._yxc_get("system/setPartyMode?enable=false")
                except Exception as exc:
                    logger.warning("Could not disable Party Mode: %s", exc)
                main_before = await self._yxc_get("main/getStatus")
                prev_main_power = str(main_before.get("power") or "standby").lower()
                prev_main_input = str(main_before.get("input") or "")

            await asyncio.gather(
                *(self._yxc_get(f"{z}/setPower?power=on") for z in zones)
            )
            await asyncio.gather(
                *(self._yxc_get(f"{z}/setInput?input=server") for z in zones)
            )

            avt = await self._get_av_transport()
            didl = _build_subwave_didl(self.subwave_stream_url)
            await avt.async_call_action(
                "SetAVTransportURI",
                InstanceID=0,
                CurrentURI=self.subwave_stream_url,
                CurrentURIMetaData=didl,
            )
            await avt.async_call_action("Play", InstanceID=0, Speed="1")

            if zone2_only:
                await asyncio.sleep(0.5)
                if prev_main_power == "on" and prev_main_input and prev_main_input != "server":
                    await self._yxc_get(f"main/setInput?input={prev_main_input}")
                elif prev_main_power != "on":
                    await self._yxc_get("main/setPower?power=standby")
                await self._yxc_get("zone2/setInput?input=server")

            self._state["subwave_playing"] = True
            return await self.refresh()

    async def stop_subwave(self) -> dict[str, Any]:
        """Stop UPnP AVTransport playback on the RX-V6A."""
        async with self._cmd_lock:
            if self.mock:
                self._state["subwave_playing"] = False
                self._state["last_updated_utc"] = utc_now_iso()
                self._publish()
                return self.snapshot()

            avt = await self._get_av_transport()
            await avt.async_call_action("Stop", InstanceID=0)
            self._state["subwave_playing"] = False
            return await self.refresh()
