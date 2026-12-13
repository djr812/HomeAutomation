"""WeeWX service forwarding live WH57 lightning strikes to Home Automation.

Tracked source copy: /home/dave/ha/scripts/weewx_ha_lightning.py
Installed runtime path: /etc/weewx/bin/user/ha_lightning.py
Environment file (default): /etc/weewx/ha_lightning.env (root:weewx, mode 0640)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import math
import queue
import threading
import time
from typing import Any
import urllib.error
from urllib.parse import urlsplit
import urllib.request

try:
    import weewx
    from weewx.engine import StdService
except ImportError:  # Allows standalone tests outside the WeeWX runtime
    weewx = None  # type: ignore[assignment]
    StdService = object  # type: ignore[misc, assignment]

logger = logging.getLogger("user.ha_lightning")

DEFAULT_ENV_FILE = "/etc/weewx/ha_lightning.env"
DEFAULT_URL = "http://127.0.0.1:8020/api/hooks/lightning"
DEFAULT_SOURCE = "weewx_wh57"
DEFAULT_TIMEOUT_S = 3.0
DEFAULT_MAX_AGE_S = 120.0
MAX_QUEUE_SIZE = 4
MAX_FUTURE_SKEW_S = 300.0
MILES_TO_KM = 1.609344

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class LightningBridgeConfig:
    enabled: bool
    url: str
    token: str = field(repr=False)
    source: str = DEFAULT_SOURCE
    timeout_seconds: float = DEFAULT_TIMEOUT_S
    max_age_seconds: float = DEFAULT_MAX_AGE_S


def _to_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def parse_env_file(path: str) -> dict[str, str]:
    """Read simple KEY=VALUE lines from an env file without external dependencies."""
    values: dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, sep, val = line.partition("=")
            if not sep:
                continue
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            values[key] = val
    return values


def load_config(env_path: str = DEFAULT_ENV_FILE) -> LightningBridgeConfig:
    """Load and validate webhook bridge settings from env_path."""
    raw = parse_env_file(env_path)
    raw_enabled = raw.get("HA_LIGHTNING_ENABLED", "1").strip().lower()
    if raw_enabled in _FALSY:
        return LightningBridgeConfig(enabled=False, url="", token="")
    if raw_enabled not in _TRUTHY:
        raise ValueError(f"Invalid HA_LIGHTNING_ENABLED value: {raw_enabled!r}")

    url = raw.get("HA_LIGHTNING_URL", DEFAULT_URL).strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("HA_LIGHTNING_URL must be a valid http(s) URL.")

    token = raw.get("HA_LIGHTNING_WEBHOOK_TOKEN", "").strip()
    if not token:
        raise ValueError("HA_LIGHTNING_WEBHOOK_TOKEN is missing or empty.")
    if any(ch in token for ch in ("\r", "\n")):
        raise ValueError("HA_LIGHTNING_WEBHOOK_TOKEN contains an invalid newline.")

    source = (raw.get("HA_LIGHTNING_SOURCE") or DEFAULT_SOURCE).strip()[:32] or DEFAULT_SOURCE

    timeout_val = _to_finite_float(raw.get("HA_LIGHTNING_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_S))
    if timeout_val is None:
        raise ValueError("HA_LIGHTNING_TIMEOUT_SECONDS must be a finite number.")
    timeout_s = max(0.5, min(15.0, timeout_val))

    max_age_val = _to_finite_float(raw.get("HA_LIGHTNING_MAX_AGE_SECONDS", DEFAULT_MAX_AGE_S))
    if max_age_val is None:
        raise ValueError("HA_LIGHTNING_MAX_AGE_SECONDS must be a finite number.")
    max_age_s = max(10.0, min(3600.0, max_age_val))

    return LightningBridgeConfig(
        enabled=True,
        url=url,
        token=token,
        source=source,
        timeout_seconds=timeout_s,
        max_age_seconds=max_age_s,
    )


def convert_distance_km(raw_distance: Any, us_units: Any) -> float | None:
    """Convert WeeWX lightning_distance into rounded kilometres based on usUnits."""
    dist = _to_finite_float(raw_distance)
    if dist is None or dist <= 0 or isinstance(us_units, bool):
        return None
    try:
        unit_code = int(us_units)
    except (TypeError, ValueError):
        return None
    if unit_code == 1:  # weewx.US (miles)
        km = dist * MILES_TO_KM
    elif unit_code in (16, 17):  # weewx.METRIC / weewx.METRICWX (km)
        km = dist
    else:
        return None
    return round(km, 1)


class StrikeTracker:
    """Filter WeeWX loop packets down to fresh, deduplicated strike events."""

    def __init__(self, max_age_seconds: float = DEFAULT_MAX_AGE_S) -> None:
        self.max_age_seconds = max(10.0, float(max_age_seconds))
        self.last_det_time: float | None = None
        self.last_fallback_ts: float | None = None
        self._lock = threading.Lock()

    def process(self, packet: dict[str, Any], *, now_epoch: float | None = None) -> dict[str, Any] | None:
        if not isinstance(packet, dict):
            return None
        now = time.time() if now_epoch is None else float(now_epoch)
        det_time = _to_finite_float(packet.get("lightning_last_det_time"))
        if det_time is not None and det_time <= 0:
            det_time = None
        count = _to_finite_float(packet.get("lightning_strike_count"))

        with self._lock:
            if count is None or count <= 0:
                if (
                    det_time is not None
                    and det_time <= now + MAX_FUTURE_SKEW_S
                    and (self.last_det_time is None or det_time > self.last_det_time)
                ):
                    self.last_det_time = det_time
                return None

            if det_time is not None:
                if self.last_det_time is not None and det_time <= self.last_det_time:
                    return None
                strike_ts = det_time
                has_det_time = True
            else:
                pkt_ts = _to_finite_float(packet.get("dateTime"))
                strike_ts = pkt_ts if (pkt_ts is not None and pkt_ts > 0) else now
                if self.last_fallback_ts is not None and strike_ts <= self.last_fallback_ts:
                    return None
                has_det_time = False

            age_s = now - strike_ts
            if age_s < -MAX_FUTURE_SKEW_S:
                return None
            if age_s > self.max_age_seconds:
                if has_det_time:
                    self.last_det_time = det_time
                else:
                    self.last_fallback_ts = strike_ts
                return None

            dist_km = convert_distance_km(packet.get("lightning_distance"), packet.get("usUnits"))
            if dist_km is None:
                return None

            if has_det_time:
                self.last_det_time = det_time
            else:
                self.last_fallback_ts = strike_ts

        strike_iso = datetime.fromtimestamp(strike_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "distance_km": dist_km,
            "strike_time": strike_iso,
            "count": max(1, int(round(count))),
            "age_s": round(max(0.0, age_s), 1),
        }


def post_strike(
    config: LightningBridgeConfig,
    strike: dict[str, Any],
) -> tuple[int | None, dict[str, Any] | None, str | None]:
    """Send one strike JSON payload (never including 'force') to the HA webhook."""
    body = json.dumps(
        {
            "distance_km": strike["distance_km"],
            "source": config.source,
            "strike_time": strike["strike_time"],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    req = urllib.request.Request(
        config.url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {config.token}",
            "User-Agent": "weewx-ha-lightning/1.0",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=config.timeout_seconds) as resp:
            status = int(resp.status)
            raw = resp.read(2048).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    parsed = {"raw": raw[:200]}
            except ValueError:
                parsed = {"raw": raw[:200]}
            return status, parsed, None
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(256).decode("utf-8", errors="replace").replace("\n", " ").strip()
        except OSError:
            detail = ""
        finally:
            try:
                exc.close()
            except OSError:
                pass
        return int(exc.code), None, detail or str(exc.reason)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, None, str(getattr(exc, "reason", exc))


class LightningDispatcher:
    """Background daemon thread dispatching queued strikes without blocking WeeWX."""

    def __init__(self, config: LightningBridgeConfig, *, max_queue: int = MAX_QUEUE_SIZE) -> None:
        self._config = config
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=max(1, int(max_queue)))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._worker_loop,
            name="ha-lightning-webhook",
            daemon=True,
        )
        self._thread.start()

    def enqueue(self, strike: dict[str, Any]) -> bool:
        if self._stop_event.is_set():
            return False
        for _ in range(2):
            try:
                self._queue.put_nowait(strike)
                return True
            except queue.Full:
                if self._stop_event.is_set():
                    return False
                try:
                    dropped = self._queue.get_nowait()
                    if dropped is None:
                        self._put_sentinel()
                        return False
                except queue.Empty:
                    pass
        return False

    def _put_sentinel(self) -> None:
        try:
            self._queue.put_nowait(None)
            return
        except queue.Full:
            pass
        try:
            self._queue.get_nowait()
        except queue.Empty:
            pass
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

    def stop(self, timeout: float = 1.5) -> None:
        self._stop_event.set()
        self._put_sentinel()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=max(0.1, float(timeout)))

    def _deliver(self, strike: dict[str, Any]) -> None:
        status, data, error = post_strike(self._config, strike)
        if error is None and data is not None:
            logger.info(
                "webhook HTTP %s: dist=%.1fkm count=%d age=%.1fs strike_time=%s accepted=%s profile=%s reason=%s",
                status,
                strike["distance_km"],
                strike["count"],
                strike["age_s"],
                strike["strike_time"],
                data.get("accepted"),
                data.get("profile"),
                data.get("reason"),
            )
        elif status is not None:
            logger.warning(
                "webhook rejected HTTP %s: dist=%.1fkm strike_time=%s detail=%s",
                status,
                strike["distance_km"],
                strike["strike_time"],
                error,
            )
        else:
            logger.warning(
                "webhook unreachable: dist=%.1fkm strike_time=%s error=%s",
                strike["distance_km"],
                strike["strike_time"],
                error,
            )

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            item = self._queue.get()
            if item is None or self._stop_event.is_set():
                break
            try:
                self._deliver(item)
            except Exception as exc:
                logger.warning("unexpected webhook worker error: %s", exc)


class HALightningService(StdService):
    """WeeWX StdService listening to live NEW_LOOP_PACKET lightning events."""

    def __init__(self, engine: Any, config_dict: dict[str, Any]) -> None:
        if weewx is None:
            raise RuntimeError("HALightningService requires the WeeWX runtime.")
        super().__init__(engine, config_dict)
        svc_cfg = config_dict.get("HALightning", {}) if isinstance(config_dict, dict) else {}
        env_file = str(svc_cfg.get("env_file", DEFAULT_ENV_FILE)).strip() or DEFAULT_ENV_FILE
        self._tracker: StrikeTracker | None = None
        self._dispatcher: LightningDispatcher | None = None

        try:
            cfg = load_config(env_file)
        except (OSError, ValueError) as exc:
            logger.warning("disabled (config error reading %s): %s", env_file, exc)
            return

        if not cfg.enabled:
            logger.info("disabled via HA_LIGHTNING_ENABLED in %s", env_file)
            return

        self._tracker = StrikeTracker(max_age_seconds=cfg.max_age_seconds)
        self._dispatcher = LightningDispatcher(cfg)
        self._dispatcher.start()
        self.bind(weewx.NEW_LOOP_PACKET, self.new_loop_packet)
        logger.info(
            "enabled: url=%s source=%s timeout=%.1fs max_age=%.0fs",
            cfg.url,
            cfg.source,
            cfg.timeout_seconds,
            cfg.max_age_seconds,
        )

    def new_loop_packet(self, event: Any) -> None:
        if self._tracker is None or self._dispatcher is None:
            return
        try:
            strike = self._tracker.process(event.packet)
            if strike is not None:
                self._dispatcher.enqueue(strike)
        except Exception as exc:
            logger.warning("loop packet handling error: %s", exc)

    def shutDown(self) -> None:
        if self._dispatcher is not None:
            self._dispatcher.stop(timeout=1.5)
