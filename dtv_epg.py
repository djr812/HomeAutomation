"""Brisbane Free-to-Air XMLTV EPG fetcher with on-demand in-memory caching."""

from __future__ import annotations

import gzip
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

EPG_URL = "https://i.mjh.nz/au/Brisbane/epg.xml.gz"
TZ = ZoneInfo("Australia/Brisbane")
CACHE_TTL_S = 7200  # 2 hours

# (tune_lcn, epg_lcn, display_name)
BRISBANE_CHANNELS: list[tuple[str, str, str]] = [
    ("20", "21", "ABC HD"),
    ("24", "24", "ABC NEWS"),
    ("30", "30", "SBS HD"),
    ("31", "31", "SBS VICELAND"),
    ("32", "32", "SBS World Movies"),
    ("33", "33", "SBS Food"),
    ("34", "34", "NITV"),
    ("70", "71", "7HD"),
    ("72", "72", "7two"),
    ("74", "74", "7mate HD"),
    ("75", "75", "7Bravo"),
    ("76", "76", "7flix"),
    ("90", "91", "9HD"),
    ("92", "92", "9Gem HD"),
    ("93", "93", "9Go! HD"),
    ("94", "94", "9Life"),
    ("96", "96", "9Rush"),
    ("10", "10", "10 HD"),
    ("11", "11", "10 Comedy"),
    ("12", "12", "10 Drama"),
    ("13", "13", "Nickelodeon"),
]

_cache_ts: float = 0.0
_cache_programmes: dict[str, list[tuple[datetime, datetime, str]]] = {}


def _parse_dt(raw: str) -> datetime:
    return datetime.strptime(raw[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _refresh_cache() -> None:
    global _cache_ts, _cache_programmes
    req = urllib.request.Request(EPG_URL, headers={"User-Agent": "HomeAutomation/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        root = ET.fromstring(gzip.decompress(resp.read()))

    id_to_lcn: dict[str, str] = {}
    for ch in root.findall("channel"):
        cid = ch.attrib.get("id", "")
        lcn = (ch.findtext("lcn") or "").strip()
        if cid and lcn:
            id_to_lcn[cid] = lcn

    wanted_lcns = {epg_lcn for _, epg_lcn, _ in BRISBANE_CHANNELS}
    progs: dict[str, list[tuple[datetime, datetime, str]]] = {lcn: [] for lcn in wanted_lcns}

    for prog in root.findall("programme"):
        lcn = id_to_lcn.get(prog.attrib.get("channel", ""))
        if lcn not in wanted_lcns:
            continue
        start = _parse_dt(prog.attrib["start"])
        stop = _parse_dt(prog.attrib["stop"])
        title = (prog.findtext("title") or "TBA").strip()
        progs[lcn].append((start, stop, title))

    _cache_programmes = progs
    _cache_ts = time.time()


def get_brisbane_now_playing(force_refresh: bool = False) -> dict[str, Any]:
    now_ts = time.time()
    if force_refresh or not _cache_programmes or (now_ts - _cache_ts) > CACHE_TTL_S:
        _refresh_cache()

    now_utc = datetime.now(timezone.utc)
    items: list[dict[str, Any]] = []
    for tune_lcn, epg_lcn, name in BRISBANE_CHANNELS:
        now_title = "No guide data"
        time_str = ""
        for start, stop, title in _cache_programmes.get(epg_lcn, ()):
            if start <= now_utc < stop:
                now_title = title
                s_loc = start.astimezone(TZ).strftime("%H:%M")
                e_loc = stop.astimezone(TZ).strftime("%H:%M")
                time_str = f"{s_loc}–{e_loc}"
                break
        items.append({
            "channel": tune_lcn,
            "name": name,
            "now": now_title,
            "time": time_str,
        })

    return {
        "ok": True,
        "updated_at": datetime.fromtimestamp(_cache_ts, TZ).strftime("%H:%M"),
        "channels": items,
    }
