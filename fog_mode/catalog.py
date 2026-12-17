"""Searchable catalog of all Indian Railways stations (10,700+) and trains (5,370+)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

DATA_DIR = Path(__file__).resolve().parent / "data"

# Ensure latest IRCTC station renames/codes are always present cleanly
MODERN_STATION_ADDITIONS = [
    {"code": "MMCT", "name": "Mumbai Central", "state": "Maharashtra"},
    {"code": "CSMT", "name": "Chhatrapati Shivaji Maharaj Terminus", "state": "Maharashtra"},
    {"code": "PRYJ", "name": "Prayagraj Jn", "state": "Uttar Pradesh"},
    {"code": "DDU", "name": "Pt. Deen Dayal Upadhyaya Jn", "state": "Uttar Pradesh"},
    {"code": "VGLJ", "name": "Virangana Lakshmibai Jhansi", "state": "Uttar Pradesh"},
    {"code": "RKMP", "name": "Rani Kamalapati", "state": "Madhya Pradesh"},
    {"code": "SMVB", "name": "SMVT Bengaluru", "state": "Karnataka"},
    {"code": "AYC", "name": "Ayodhya Cantt", "state": "Uttar Pradesh"},
    {"code": "AY", "name": "Ayodhya Dham Jn", "state": "Uttar Pradesh"},
    {"code": "SBC", "name": "KSR Bengaluru City Jn", "state": "Karnataka"},
    {"code": "MAS", "name": "Puratchi Thalaivar Dr. MGR Chennai Central", "state": "Tamil Nadu"},
    {"code": "TVC", "name": "Thiruvananthapuram Central", "state": "Kerala"},
    {"code": "ERS", "name": "Ernakulam Jn", "state": "Kochi, Kerala"},
    {"code": "ERN", "name": "Ernakulam Town", "state": "Kochi, Kerala"},
]

_UPPER_TOKENS = {"JN", "CST", "CSMT", "LTT", "SMVT", "KSR", "MGR", "MG", "BG", "PF"}


def _clean_station_name(name: str) -> str:
    if not name.isupper():
        return name
    return " ".join(w if w in _UPPER_TOKENS else w.title() for w in name.split())


@lru_cache(maxsize=1)
def load_stations() -> list[dict[str, str]]:
    raw = json.loads((DATA_DIR / "india_stations.json").read_text(encoding="utf-8"))
    by_code: dict[str, dict[str, str]] = {}
    for row in raw:
        code = str(row["code"]).strip().upper()
        name = _clean_station_name(str(row["name"]).strip())
        by_code[code] = {
            "code": code,
            "name": name,
            "state": str(row.get("state") or "").strip(),
        }
    for row in MODERN_STATION_ADDITIONS:
        by_code[row["code"]] = dict(row)
    return sorted(by_code.values(), key=lambda s: s["code"])


@lru_cache(maxsize=1)
def _station_map() -> dict[str, dict[str, str]]:
    return {s["code"]: s for s in load_stations()}


def get_station(code: str) -> Optional[dict[str, str]]:
    return _station_map().get(code.strip().upper())


@lru_cache(maxsize=1)
def load_trains() -> list[dict[str, str]]:
    return json.loads((DATA_DIR / "india_trains.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _train_map() -> dict[str, dict[str, str]]:
    return {t["number"]: t for t in load_trains()}


def get_train(train_number: str) -> Optional[dict[str, str]]:
    return _train_map().get(train_number.strip().split()[0])


@lru_cache(maxsize=1)
def load_vb_stops() -> dict[str, list[dict[str, str]]]:
    path = DATA_DIR / "india_vb_stops.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def get_train_stops(train_number: str) -> list[dict[str, str]]:
    """Return known stop-by-stop timings for a train (offline VB stops or origin/dest)."""
    num = train_number.strip().split()[0]
    vb = load_vb_stops().get(num)
    smap = _station_map()
    if vb:
        return [
            {
                "code": stop["code"],
                "name": smap.get(stop["code"], {}).get("name", stop["code"]),
                "arr": stop.get("arr", ""),
                "dep": stop.get("dep", ""),
            }
            for stop in vb
        ]

    tr = get_train(num)
    if not tr:
        return []
    stops = []
    if tr.get("from"):
        stops.append(
            {
                "code": tr["from"],
                "name": smap.get(tr["from"], {}).get("name", tr["from"]),
                "arr": "",
                "dep": tr.get("dep", ""),
            }
        )
    if tr.get("to"):
        stops.append(
            {
                "code": tr["to"],
                "name": smap.get(tr["to"], {}).get("name", tr["to"]),
                "arr": tr.get("arr", ""),
                "dep": "",
            }
        )
    return stops


def search_stations(query: str, limit: int = 12) -> list[dict[str, str]]:
    """Rank Indian Railways stations by exact code, prefix code, then name match."""
    q = query.strip().lower()
    stations = load_stations()
    if not q:
        popular = ["NDLS", "MMCT", "CSMT", "SBC", "MAS", "HWH", "CNB", "CDG", "PNBE", "ERS", "PUNE", "ADI"]
        by_code = _station_map()
        return [by_code[c] for c in popular if c in by_code][:limit]

    exact_code: list[dict[str, str]] = []
    prefix_code: list[dict[str, str]] = []
    prefix_name: list[dict[str, str]] = []
    contains_name: list[dict[str, str]] = []

    for st in stations:
        code_l = st["code"].lower()
        name_l = st["name"].lower()
        state_l = st["state"].lower()
        if code_l == q:
            exact_code.append(st)
        elif code_l.startswith(q):
            prefix_code.append(st)
        elif name_l.startswith(q):
            prefix_name.append(st)
        elif q in name_l or q in state_l or q in f"{name_l} ({code_l})":
            contains_name.append(st)

    key_fn = lambda s: (len(s["code"]), s["code"])
    return (
        sorted(exact_code, key=key_fn)
        + sorted(prefix_code, key=key_fn)
        + sorted(prefix_name, key=key_fn)
        + sorted(contains_name, key=key_fn)
    )[:limit]


def search_trains(
    query: str = "",
    origin: str = "",
    destination: str = "",
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Search Indian Railways trains by number, name, or route endpoints."""
    q = query.strip().lower()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    trains = load_trains()

    if not q and not orig and not dest:
        featured = ["12003", "12045", "12951", "22436", "22439", "12301", "12007", "20901", "12627", "12259"]
        tmap = _train_map()
        return [tmap[n] for n in featured if n in tmap][:limit]

    exact_num: list[dict[str, str]] = []
    prefix_num: list[dict[str, str]] = []
    name_hits: list[dict[str, str]] = []

    for tr in trains:
        if orig and tr["from"] != orig:
            continue
        if dest and tr["to"] != dest:
            continue
        if not q:
            exact_num.append(tr)
            continue

        num_l = tr["number"].lower()
        name_l = tr["name"].lower()
        if num_l == q:
            exact_num.append(tr)
        elif num_l.startswith(q):
            prefix_num.append(tr)
        elif q in name_l:
            name_hits.append(tr)

    return (exact_num + prefix_num + name_hits)[:limit]
