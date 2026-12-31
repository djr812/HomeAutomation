"""Yamaha MusicCast 20 (WX-021) driver — Standalone + MusicCast Link."""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional


class MC20Driver:
    def __init__(self, cfg: Dict[str, Any], yamaha_host: str = "10.1.1.142") -> None:
        self.name = str(cfg.get("name", "MC20"))
        self.host = str(cfg.get("host", "10.1.1.115"))
        self.zone = str(cfg.get("zone", "main"))
        self.max_volume = int(cfg.get("max_volume", 60))
        self.yamaha_host = str(yamaha_host)
        self._queued_volume: int | None = None
        self._state: Dict[str, Any] = {
            "name": self.name,
            "host": self.host,
            "online": False,
            "power": False,
            "volume": 0,
            "max_volume": self.max_volume,
            "mute": False,
            "input": "",
            "input_text": "",
            "wifi_strength": None,
            "linked": False,
            "link_role": "none",
            "now_playing": {},
            "updated_at": 0.0,
        }

    def _yxc_get(self, host: str, path: str, timeout: float = 4.0) -> Dict[str, Any]:
        url = f"http://{host}/YamahaExtendedControl/v1/{path.lstrip('/')}"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _yxc_post(self, host: str, path: str, payload: Dict[str, Any], timeout: float = 4.0) -> Dict[str, Any]:
        url = f"http://{host}/YamahaExtendedControl/v1/{path.lstrip('/')}"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_state(self) -> Dict[str, Any]:
        return dict(self._state)

    async def refresh(self) -> Dict[str, Any]:
        def _poll() -> Dict[str, Any]:
            st = self._yxc_get(self.host, f"{self.zone}/getStatus")
            net = self._yxc_get(self.host, "system/getNetworkStatus")
            play = self._yxc_get(self.host, "netusb/getPlayInfo")
            dist = self._yxc_get(self.host, "dist/getDistributionInfo")
            return {"st": st, "net": net, "play": play, "dist": dist}

        try:
            res = await asyncio.to_thread(_poll)
            st, net, play, dist = res["st"], res["net"], res["play"], res["dist"]
            role = dist.get("role", "none")
            self._state.update({
                "online": True,
                "power": st.get("power") == "on",
                "volume": int(st.get("volume", 0)),
                "max_volume": int(st.get("max_volume", self.max_volume)),
                "mute": bool(st.get("mute", False)),
                "input": str(st.get("input", "")),
                "input_text": str(st.get("input_text", "")),
                "wifi_strength": (net.get("wireless_lan") or {}).get("strength"),
                "linked": role == "client" or st.get("input") == "mc_link",
                "link_role": role,
                "now_playing": {
                    "input": play.get("input", ""),
                    "playback": play.get("playback", ""),
                    "artist": play.get("artist", ""),
                    "album": play.get("album", ""),
                    "track": play.get("track", ""),
                    "albumart_url": play.get("albumart_url", ""),
                },
                "updated_at": time.time(),
            })
        except Exception as exc:
            self._state["online"] = False
            self._state["error"] = str(exc)
        return self.get_state()

    async def set_power(self, on: bool) -> Dict[str, Any]:
        val = "on" if on else "standby"
        await asyncio.to_thread(self._yxc_get, self.host, f"{self.zone}/setPower?power={val}")
        if on and self._queued_volume is not None:
            q = self._queued_volume
            self._queued_volume = None
            self._state["queued_volume"] = None
            await asyncio.sleep(0.4)
            await asyncio.to_thread(self._yxc_get, self.host, f"{self.zone}/setVolume?volume={q}")
        return await self.refresh()

    async def set_volume(self, level: int) -> Dict[str, Any]:
        clamped = max(0, min(self.max_volume, int(level)))
        if not self._state.get("power"):
            self._queued_volume = clamped
            self._state["queued_volume"] = clamped
            self._state["volume"] = clamped
            return dict(self._state)
        self._queued_volume = None
        self._state["queued_volume"] = None
        await asyncio.to_thread(self._yxc_get, self.host, f"{self.zone}/setVolume?volume={clamped}")
        return await self.refresh()

    async def step_volume(self, delta: int) -> Dict[str, Any]:
        if not self._state.get("power") and self._queued_volume is not None:
            cur = self._queued_volume
        else:
            cur = int(self._state.get("volume", 0))
        return await self.set_volume(cur + int(delta))

    async def set_mute(self, muted: bool) -> Dict[str, Any]:
        val = "true" if muted else "false"
        await asyncio.to_thread(self._yxc_get, self.host, f"{self.zone}/setMute?enable={val}")
        return await self.refresh()

    async def set_input(self, inp: str) -> Dict[str, Any]:
        q = urllib.parse.quote(inp)
        await asyncio.to_thread(self._yxc_get, self.host, f"{self.zone}/setPower?power=on")
        await asyncio.to_thread(self._yxc_get, self.host, f"{self.zone}/setInput?input={q}")
        return await self.refresh()

    async def link_to_rxv6a(self, server_zone: str = "main") -> Dict[str, Any]:
        """Link MC20 as a MusicCast client of the RX-V6A."""
        group_id = "11223344556677889900AABBCCDDEEFF"

        def _do_link() -> None:
            self._yxc_get(self.host, f"{self.zone}/setPower?power=on")
            self._yxc_post(self.host, "dist/setClientInfo", {
                "group_id": group_id,
                "zone": [self.zone],
            })
            self._yxc_post(self.yamaha_host, "dist/setServerInfo", {
                "group_id": group_id,
                "zone": server_zone,
                "type": "add",
                "client_list": [self.host],
            })
            self._yxc_get(self.yamaha_host, "dist/startDistribution?num=0")

        await asyncio.to_thread(_do_link)
        return await self.refresh()

    async def unlink_from_rxv6a(self) -> Dict[str, Any]:
        """Unlink MC20 from the RX-V6A so it can run standalone."""
        def _do_unlink() -> None:
            try:
                self._yxc_post(self.yamaha_host, "dist/setServerInfo", {
                    "group_id": "",
                    "type": "remove",
                    "client_list": [self.host],
                })
                self._yxc_get(self.yamaha_host, "dist/stopDistribution")
            except Exception:
                pass
            try:
                self._yxc_post(self.host, "dist/setClientInfo", {"group_id": ""})
            except Exception:
                pass

        await asyncio.to_thread(_do_unlink)
        return await self.refresh()

    async def play_subwave(self, stream_url: str) -> Dict[str, Any]:
        """Unlink MC20, power on, switch to 'server', and push SUB/WAVE via UPnP AVTransport."""
        from async_upnp_client.aiohttp import AiohttpRequester
        from async_upnp_client.client_factory import UpnpFactory
        from drivers.yamaha import _build_subwave_didl

        try:
            await self.unlink_from_rxv6a()
        except Exception:
            pass
        await self.set_power(True)
        await self.set_input("server")

        host = getattr(self, "host", None) or getattr(self, "_host", None) or "10.1.1.115"
        desc_url = f"http://{host}:49154/MediaRenderer/desc.xml"
        requester = AiohttpRequester(timeout=10)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device(desc_url)
        avt = device.service("urn:schemas-upnp-org:service:AVTransport:1")
        didl = _build_subwave_didl(stream_url)
        await avt.async_call_action(
            "SetAVTransportURI",
            InstanceID=0,
            CurrentURI=stream_url,
            CurrentURIMetaData=didl,
        )
        await avt.async_call_action("Play", InstanceID=0, Speed="1")
        return await self.refresh() if hasattr(self, "refresh") else self.snapshot()

    async def stop_subwave(self) -> Dict[str, Any]:
        """Stop UPnP AVTransport playback on the MC20."""
        from async_upnp_client.aiohttp import AiohttpRequester
        from async_upnp_client.client_factory import UpnpFactory

        host = getattr(self, "host", None) or getattr(self, "_host", None) or "10.1.1.115"
        desc_url = f"http://{host}:49154/MediaRenderer/desc.xml"
        try:
            requester = AiohttpRequester(timeout=5)
            factory = UpnpFactory(requester)
            device = await factory.async_create_device(desc_url)
            avt = device.service("urn:schemas-upnp-org:service:AVTransport:1")
            await avt.async_call_action("Stop", InstanceID=0)
        except Exception:
            pass
        return await self.refresh() if hasattr(self, "refresh") else self.snapshot()
