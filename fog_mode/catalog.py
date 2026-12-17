"""Searchable catalog of all Indian Railways stations (~9,000) and trains (~5,200)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"

# Modern IRCTC station codes / renames added on top of the DataMeet snapshot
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
]

_UPPER_TOKENS = {"JN", "CST", "CSMT", "LTT", "SMVT", "KSR", "MGR", "MG", "BG", "PF"}


def _clean_station_name(name: str) -> str:
    if not name.isupper():
        return name
    words = []
    for w in name.split():
        words.append(w if w in _UPPER_TOKENS else w.title())
    return " ".join(words)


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
def load_trains() -> list[dict[str, str]]:
    return json.loads((DATA_DIR / "india_trains.json").read_text(encoding="utf-8"))


def search_stations(query: str, limit: int = 12) -> list[dict[str, str]]:
    """Rank Indian Railways stations by exact code, prefix code, then name match."""
    q = query.strip().lower()
    stations = load_stations()
    if not q:
        popular = ["NDLS", "MMCT", "CSMT", "SBC", "MAS", "HWH", "CNB", "CDG", "PNBE", "ERS", "PUNE", "ADI"]
        by_code = {s["code"]: s for s in stations}
        return [by_code[c] for c in popular if c in by_code][:limit]

    exact_code: list[dict[str, str]] = []
    prefix_code: list[dict[str, str]] = []
    prefix_name: list[dict[str, str]] = []
    contains_name: list[dict[str, str]] = []

    for st in stations:
        code_l = st["code"].lower()
        name_l = st["name"].lower()
        if code_l == q:
            exact_code.append(st)
        elif code_l.startswith(q):
            prefix_code.append(st)
        elif name_l.startswith(q):
            prefix_name.append(st)
        elif q in name_l or q in f"{name_l} ({code_l})":
            contains_name.append(st)

    ranked = exact_code + prefix_code + prefix_name + contains_name
    return ranked[:limit]


def search_trains(
    query: str = "",
    origin: str = "",
    destination: str = "",
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Search all Indian Railways trains by number, name, or route endpoints."""
    q = query.strip().lower()
    orig = origin.strip().upper()
    dest = destination.strip().upper()
    trains = load_trains()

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
