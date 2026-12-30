"""Bar Fire TV Stick 4K Max ADB driver."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_AMBIENT_URL = "https://www.youtube.com/watch?v=gDGnIwi6Cfc"

ALLOWED_KEYS: dict[str, str] = {
    "home": "KEYCODE_HOME",
    "back": "KEYCODE_BACK",
    "up": "KEYCODE_DPAD_UP",
    "down": "KEYCODE_DPAD_DOWN",
    "left": "KEYCODE_DPAD_LEFT",
    "right": "KEYCODE_DPAD_RIGHT",
    "select": "KEYCODE_DPAD_CENTER",
    "play_pause": "KEYCODE_MEDIA_PLAY_PAUSE",
    "menu": "KEYCODE_MENU",
    "vol_up": "KEYCODE_VOLUME_UP",
    "vol_down": "KEYCODE_VOLUME_DOWN",
    "mute": "KEYCODE_VOLUME_MUTE",
    "wake": "KEYCODE_WAKEUP",
    "sleep": "KEYCODE_SLEEP",
}

APPS: dict[str, str] = {
    "kayo": "au.com.streamotion.ctv.kayo",
    "smarttube": "org.smarttube.stable",
}

APP_ACTIVITIES: dict[str, str] = {
    "kayo": "au.com.streamotion.ctv.kayo/com.dazn.MainActivity",
}


class FireTVDriver:
    def __init__(self, ip: str = "10.1.1.122", port: int = 5555) -> None:
        self.ip = ip
        self.port = port
        self.target = f"{ip}:{port}"
        self._lock = asyncio.Lock()

    async def _run_adb(self, *args: str, timeout: float = 6.0) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "adb",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise TimeoutError(f"ADB command timed out: {' '.join(args)}")
        return (
            proc.returncode or 0,
            out_b.decode("utf-8", errors="replace").strip(),
            err_b.decode("utf-8", errors="replace").strip(),
        )

    async def ensure_connected(self) -> bool:
        rc, out, err = await self._run_adb("connect", self.target, timeout=5.0)
        combined = f"{out} {err}".lower()
        return rc == 0 and ("connected to" in combined or "already connected" in combined)

    async def _shell(self, *cmd: str, timeout: float = 6.0) -> str:
        async with self._lock:
            rc, out, err = await self._run_adb("-s", self.target, "shell", *cmd, timeout=timeout)
            if rc != 0 and ("not found" in err.lower() or "offline" in err.lower()):
                await self.ensure_connected()
                rc, out, err = await self._run_adb("-s", self.target, "shell", *cmd, timeout=timeout)
            if rc != 0:
                raise RuntimeError(err or out or f"ADB shell failed (rc={rc})")
            return out

    async def get_status(self) -> dict[str, Any]:
        try:
            await self.ensure_connected()
            power_out = await self._shell("dumpsys power | grep -E 'mWakefulness=|Display Power:'")
            awake = "mWakefulness=Awake" in power_out or "state=ON" in power_out

            focus_out = await self._shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
            app = "Home"
            if "au.com.streamotion.ctv.kayo" in focus_out:
                app = "Kayo Sports"
            elif "org.smarttube.stable" in focus_out:
                app = "SmartTube"
            elif not awake:
                app = "Asleep"
            else:
                m = re.search(r"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/", focus_out)
                if m:
                    pkg = m.group(1)
                    app = "Home" if "tvlauncher" in pkg else pkg.split(".")[-1].title()

            return {
                "online": True,
                "awake": awake,
                "app": app,
                "ip": self.ip,
                "last_error": None,
            }
        except Exception as exc:
            logger.warning("FireTV status failed: %s", exc)
            return {
                "online": False,
                "awake": False,
                "app": "Offline",
                "ip": self.ip,
                "last_error": str(exc),
            }

    async def send_key(self, key: str) -> dict[str, Any]:
        keycode = ALLOWED_KEYS.get(key.lower())
        if not keycode:
            raise ValueError(f"Unsupported key: {key}")
        await self._shell("input", "keyevent", keycode)
        return await self.get_status()

    async def wake(self) -> dict[str, Any]:
        await self._shell("input", "keyevent", "KEYCODE_WAKEUP")
        await asyncio.sleep(0.4)
        return await self.get_status()

    async def sleep(self) -> dict[str, Any]:
        await self._shell("input", "keyevent", "KEYCODE_SLEEP")
        await asyncio.sleep(0.3)
        return await self.get_status()

    async def launch_app(self, app_key: str) -> dict[str, Any]:
        key = app_key.lower()
        pkg = APPS.get(key)
        if not pkg:
            raise ValueError(f"Unknown app: {app_key}")
        await self._shell("input", "keyevent", "KEYCODE_WAKEUP")
        await asyncio.sleep(0.3)

        already_focused = False
        if key == "kayo":
            try:
                focus_out = await self._shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
                already_focused = pkg in focus_out
            except Exception:
                already_focused = False

        activity = APP_ACTIVITIES.get(key)
        if activity:
            await self._shell("am", "start", "-n", activity)
        else:
            try:
                await self._shell("monkey", "-p", pkg, "-c", "android.intent.category.LEANBACK_LAUNCHER", "1")
            except Exception:
                await self._shell("monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1")

        if key == "kayo" and not already_focused:
            await asyncio.sleep(6.0)
            await self._shell("input", "keyevent", "KEYCODE_DPAD_CENTER")

        await asyncio.sleep(0.5)
        return await self.get_status()

    async def launch_ambient(self, url: str = DEFAULT_AMBIENT_URL) -> dict[str, Any]:
        await self._shell("input", "keyevent", "KEYCODE_WAKEUP")
        await asyncio.sleep(0.3)
        await self._shell(
            "am", "start",
            "-a", "android.intent.action.VIEW",
            "-d", url,
            APPS["smarttube"],
        )
        await asyncio.sleep(0.5)
        return await self.get_status()

    async def launch_youtube(self, url: str) -> dict[str, Any]:
        await self._shell("input", "keyevent", "KEYCODE_WAKEUP")
        await asyncio.sleep(0.3)
        await self._shell(
            "am", "start",
            "-a", "android.intent.action.VIEW",
            "-d", url,
            APPS["smarttube"],
        )
        await asyncio.sleep(0.5)
        return await self.get_status()
