"""LAN-only DartCounter live node receiver and parser (Score Training, X01, Statistics)."""

import logging
import time
from typing import Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

logger = logging.getLogger("ha.darts")


class RawNodesPayload(BaseModel):
    nodes: list[str]


def _after(nodes: list[str], label: str, default: str | None = None, start: int = 0) -> str | None:
    try:
        idx = nodes.index(label, start)
        return nodes[idx + 1] if idx + 1 < len(nodes) else default
    except ValueError:
        return default


def _before(nodes: list[str], label: str, offset: int = 1, default: str | None = None) -> str | None:
    try:
        idx = nodes.index(label)
        return nodes[idx - offset] if idx - offset >= 0 else default
    except ValueError:
        return default


def _parse_x01(nodes: list[str], state: dict) -> dict | None:
    if "First 9 avg." not in nodes or "3-dart avg." not in nodes:
        return None

    avg_indices = [i for i, v in enumerate(nodes) if v == "3-dart avg."]
    if not avg_indices:
        return None

    match_format = nodes[0] if nodes else "X01"
    has_sets = "SET" in match_format.upper()

    players = []
    block_start = 1  # Skip match format header at index 0
    for idx in avg_indices:
        header = nodes[block_start:idx]

        # First purely numeric node in the player's header is always their remaining score
        score_pos = next((i for i, v in enumerate(header) if v.isdigit()), None)
        if score_pos is not None and score_pos >= 1 and score_pos + 1 < len(header):
            name = header[score_pos - 1]
            remaining = int(header[score_pos])

            if has_sets and score_pos + 2 < len(header) and header[score_pos + 1].isdigit() and header[score_pos + 2].isdigit():
                sets = int(header[score_pos + 1])
                legs = int(header[score_pos + 2])
                checkout = header[score_pos + 3:]
            elif header[score_pos + 1].isdigit():
                sets = None
                legs = int(header[score_pos + 1])
                checkout = header[score_pos + 2:]
            else:
                sets = None
                legs = 0
                checkout = header[score_pos + 1:]

            avg_3 = _after(nodes, "3-dart avg.", "0.00", idx) or "0.00"
            raw_last = _after(nodes, "Last score", "0", idx) or "0"
            raw_thrown = _after(nodes, "Darts thrown", "0", idx) or "0"

            players.append({
                "name": name,
                "remaining": remaining,
                "legs": legs,
                "sets": sets,
                "checkout": checkout,
                "avg_3dart": avg_3,
                "last_visit": int(raw_last) if raw_last.isdigit() else 0,
                "darts_thrown": int(raw_thrown) if raw_thrown.isdigit() else 0,
            })

        # Advance block_start past this player's "Best leg" value
        try:
            best_leg_idx = nodes.index("Best leg", idx)
            block_start = best_leg_idx + 2
        except ValueError:
            block_start = idx + 1

    if not players:
        return None

    # Active turn indicator (e.g., "DAVID'S TURN TO THROW!")
    active_player = players[0]["name"].upper()
    for n in nodes:
        upper = n.upper()
        if "TURN TO THROW" in upper:
            active_player = upper.replace("'S TURN TO THROW!", "").replace("TURN TO THROW!", "").strip()
            break

    # Compute per-dart delta for whichever player's remaining score just dropped
    prev_map = {p["name"]: p["remaining"] for p in state.get("players", [])} if state.get("mode") == "x01" else {}
    last_dart = state.get("last_dart")
    last_scorer = state.get("last_scorer")

    for p in players:
        prev_rem = prev_map.get(p["name"])
        if prev_rem is not None and p["remaining"] < prev_rem:
            last_dart = prev_rem - p["remaining"]
            last_scorer = p["name"].upper()
            break
        elif prev_rem is not None and p["remaining"] > prev_rem:
            # New leg started
            last_dart = None
            last_scorer = None

    # Build concise banner for logs & LED sign
    if len(players) >= 2:
        p1, p2 = players[0], players[1]
        score_str = f"{p1['name'].upper()} {p1['remaining']} vs {p2['name'].upper()} {p2['remaining']} ({p1['legs']}-{p2['legs']})"
    else:
        p1 = players[0]
        score_str = f"{p1['name'].upper()} {p1['remaining']} (LEGS {p1['legs']})"

    dart_tag = f" • {last_scorer} -{last_dart}" if (last_dart and last_scorer) else ""
    banner = f"{score_str}{dart_tag} • {active_player}'S TURN"

    active_obj = next((p for p in players if p["name"].upper() == active_player), players[0])

    return {
        "mode": "x01",
        "match_format": match_format,
        "player": active_obj["name"],
        "total": active_obj["remaining"],
        "last_dart": last_dart,
        "last_scorer": last_scorer,
        "last_visit": active_obj["last_visit"],
        "avg_3dart": active_obj["avg_3dart"],
        "darts_thrown": active_obj["darts_thrown"],
        "turns_left": None,
        "players": players,
        "banner": banner,
    }



def _parse_x01_statistics(nodes: list[str]) -> dict | None:
    if "STATISTICS" not in nodes or "3-dart average" not in nodes or "First 9 avg." not in nodes:
        return None

    s_nodes = nodes[nodes.index("STATISTICS"):]
    try:
        avg_idx = s_nodes.index("3-dart average")
    except ValueError:
        return None

    if avg_idx < 5 or avg_idx + 1 >= len(s_nodes):
        return None

    p1_avg = s_nodes[avg_idx - 1]
    p2_avg = s_nodes[avg_idx + 1]

    # Locate the two consecutive final leg/set numbers before 3-dart average
    score_idx = None
    for i in range(2, avg_idx - 2):
        if s_nodes[i].isdigit() and s_nodes[i + 1].isdigit():
            score_idx = i
            break

    if score_idx is None:
        return None

    p1_name = s_nodes[score_idx - 1]
    p1_legs = int(s_nodes[score_idx])
    p2_legs = int(s_nodes[score_idx + 1])
    p2_name = s_nodes[avg_idx - 2]

    if p1_legs > p2_legs:
        winner = p1_name
        banner = f"{p1_name.upper()} WINS {p1_legs}-{p2_legs} vs {p2_name.upper()} • AVG {p1_avg}"
    elif p2_legs > p1_legs:
        winner = p2_name
        banner = f"{p2_name.upper()} WINS {p2_legs}-{p1_legs} vs {p1_name.upper()} • AVG {p2_avg}"
    else:
        winner = None
        banner = f"DRAW {p1_legs}-{p2_legs} • {p1_name.upper()} ({p1_avg}) vs {p2_name.upper()} ({p2_avg})"

    return {
        "mode": "x01_finished",
        "match_format": s_nodes[1] if len(s_nodes) > 1 else "X01",
        "player": winner or p1_name,
        "winner": winner,
        "avg_3dart": p1_avg if winner == p1_name else p2_avg,
        "players": [
            {"name": p1_name, "legs": p1_legs, "avg_3dart": p1_avg},
            {"name": p2_name, "legs": p2_legs, "avg_3dart": p2_avg},
        ],
        "banner": banner,
    }


def parse_dartcounter(nodes: list[str], state: dict) -> dict | None:
    # 1a. End-of-match X01 Statistics screen
    x01_stats = _parse_x01_statistics(nodes)
    if x01_stats:
        return x01_stats

    # 1b. End-of-session Score Training Statistics screen
    if "STATISTICS" in nodes and "Total score" in nodes:
        player = _before(nodes, "Total score", 1, "Player") or "Player"
        total = _after(nodes, "Total score", "0") or "0"
        highest = _after(nodes, "Highest score", "0") or "0"
        avg_3 = _after(nodes, "3-dart average", "0.00") or "0.00"
        count_180 = _after(nodes, "Amount of 180s", "0") or "0"

        banner = f"{player.upper()} FINISHED • TOTAL {total} • AVG {avg_3} • BEST {highest}"
        return {
            "mode": "statistics",
            "player": player,
            "total": int(total) if total.isdigit() else 0,
            "highest_score": int(highest) if highest.isdigit() else 0,
            "count_180s": int(count_180) if count_180.isdigit() else 0,
            "avg_3dart": avg_3,
            "banner": banner,
        }

    # 2. Live Score Training screen
    if "SCORE TRAINING" in nodes and "3-dart avg." in nodes:
        raw_total = _before(nodes, "3-dart avg.", 1, "0") or "0"
        player = _before(nodes, "3-dart avg.", 2, "Player") or "Player"
        total = int(raw_total) if raw_total.isdigit() else 0

        avg_3 = _after(nodes, "3-dart avg.", "0.00") or "0.00"
        raw_thrown = _after(nodes, "Darts thrown", "0") or "0"
        raw_last = _after(nodes, "Last score", "0") or "0"
        raw_turns = _before(nodes, "TURNS LEFT", 1, "0") or "0"

        darts_thrown = int(raw_thrown) if raw_thrown.isdigit() else 0
        last_visit = int(raw_last) if raw_last.isdigit() else 0
        turns_left = int(raw_turns) if raw_turns.isdigit() else 0

        prev_total = state["total"] if state.get("mode") == "score_training" else 0
        if total < prev_total:
            last_dart = total
        elif total > prev_total:
            last_dart = total - prev_total
        else:
            last_dart = state.get("last_dart")

        dart_tag = f" (+{last_dart})" if last_dart else ""
        banner = f"{player.upper()}: {total}{dart_tag} • AVG {avg_3} • {turns_left} LEFT"

        return {
            "mode": "score_training",
            "player": player,
            "total": total,
            "last_dart": last_dart,
            "last_scorer": player.upper(),
            "last_visit": last_visit,
            "avg_3dart": avg_3,
            "darts_thrown": darts_thrown,
            "turns_left": turns_left,
            "players": [],
            "banner": banner,
        }

    # 3. Live X01 Match screen (301 / 501 / 701, human or DartBot)
    return _parse_x01(nodes, state)


def build_darts_router(
    *,
    scope: str,
    lan_cidr: str,
    peer_ip: Callable[[Request], str],
    is_ip_in_lan: Callable[[str, str], bool],
) -> APIRouter:
    router = APIRouter(prefix="/api/darts", tags=["darts"])

    state: dict = {
        "mode": None,
        "match_format": None,
        "player": None,
        "total": 0,
        "last_dart": None,
        "last_scorer": None,
        "last_visit": 0,
        "avg_3dart": "0.00",
        "darts_thrown": 0,
        "turns_left": None,
        "highest_score": None,
        "count_180s": 0,
        "players": [],
        "banner": "",
        "updated_at": 0.0,
    }

    @router.post("/raw")
    async def receive_raw_nodes(payload: RawNodesPayload, request: Request):
        if scope != "lan" or not is_ip_in_lan(peer_ip(request), lan_cidr):
            raise HTTPException(status_code=403, detail="LAN only")

        parsed = parse_dartcounter(payload.nodes, state)
        if not parsed:
            logger.debug("Ignored non-game screen (%d nodes): %s", len(payload.nodes), payload.nodes[:5])
            return {"status": "ignored"}

        state.update(parsed)
        state["updated_at"] = time.time()
        logger.info("DARTS [%s] %s", state["mode"], state["banner"])

        return {"status": "ok", "banner": state["banner"]}

    @router.get("/state")
    async def get_darts_state(request: Request):
        if scope != "lan" or not is_ip_in_lan(peer_ip(request), lan_cidr):
            raise HTTPException(status_code=403, detail="LAN only")
        return state

    return router
