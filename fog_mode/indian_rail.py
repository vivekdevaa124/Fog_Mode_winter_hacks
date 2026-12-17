"""Live Indian Railways status client (RailRadar primary, RapidAPI IRCTC1 optional)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

from .engine import parse_hhmm
from .models import CandidateService


@dataclass
class LiveTrainStatus:
    train_number: str
    provider: str
    delay_min: Optional[float]
    cancelled: bool = False
    status_text: str = ""
    current_station: str = ""
    raw_ok: bool = True
    error: Optional[str] = None


def _http_get_json(url: str, headers: dict[str, str], timeout: float = 6.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_railradar_live(train_number: str, payload: dict[str, Any]) -> LiveTrainStatus:
    """Parse GET https://api.railradar.in/v1/trains/{number}/live JSON."""
    if not payload.get("success", True):
        return LiveTrainStatus(
            train_number=train_number,
            provider="railradar",
            delay_min=None,
            status_text=str(payload.get("message") or "Feed unavailable"),
            raw_ok=False,
            error=str(payload.get("message") or "Unsuccessful API response"),
        )

    data = payload.get("data") or payload
    status_val = str(data.get("status", "")).upper()
    cancelled = status_val == "CANCELLED"
    raw_delay = data.get("delay_minutes")
    if raw_delay is None:
        raw_delay = data.get("delayMinutes")

    delay_min: Optional[float] = None
    if raw_delay is not None:
        try:
            delay_min = max(0.0, float(raw_delay))
        except (TypeError, ValueError):
            delay_min = None

    station_code = data.get("current_station_code") or data.get("currentStationCode") or ""
    station_name = data.get("current_station_name") or data.get("currentStationName") or ""
    station_label = f"{station_name} ({station_code})".strip() if station_code else station_name

    return LiveTrainStatus(
        train_number=train_number,
        provider="railradar",
        delay_min=delay_min,
        cancelled=cancelled,
        status_text=str(data.get("status_text") or data.get("statusText") or ""),
        current_station=station_label,
        raw_ok=True,
    )


def parse_rapidapi_irctc(train_number: str, payload: dict[str, Any]) -> LiveTrainStatus:
    """Parse GET https://irctc1.p.rapidapi.com/api/v1/liveTrainStatus JSON."""
    data = payload.get("data") or {}
    if not payload.get("status", True) or not data:
        return LiveTrainStatus(
            train_number=train_number,
            provider="rapidapi-irctc1",
            delay_min=None,
            status_text=str(payload.get("message") or "No live data"),
            raw_ok=False,
            error=str(payload.get("message") or "Empty response"),
        )

    raw_delay = data.get("delay")
    if raw_delay is None:
        raw_delay = data.get("late_mins")

    delay_min: Optional[float] = None
    if raw_delay is not None:
        try:
            delay_min = max(0.0, float(raw_delay))
        except (TypeError, ValueError):
            delay_min = None

    cancelled = bool(data.get("is_cancelled") or str(data.get("train_status", "")).upper() == "CANCELLED")
    station = str(data.get("current_station_name") or data.get("current_station") or "")
    msg = str(data.get("status_as_of") or data.get("title") or "")

    return LiveTrainStatus(
        train_number=train_number,
        provider="rapidapi-irctc1",
        delay_min=delay_min,
        cancelled=cancelled,
        status_text=msg,
        current_station=station,
        raw_ok=True,
    )


def parse_railradar_between(
    origin: str,
    destination: str,
    payload: dict[str, Any],
) -> list[CandidateService]:
    """Convert /v1/trains/between/{from}/{to} items into CandidateService objects."""
    rows = payload.get("data") or payload.get("trains") or []
    if not isinstance(rows, list):
        return []
    services: list[CandidateService] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = str(row.get("train_number") or row.get("trainNumber") or row.get("number") or "").strip()
        dep_raw = row.get("departure_time") or row.get("departureTime") or row.get("dep")
        arr_raw = row.get("arrival_time") or row.get("arrivalTime") or row.get("arr")
        if not number or not dep_raw or not arr_raw:
            continue
        try:
            dep_min = parse_hhmm(str(dep_raw)[:5])
            arr_min = parse_hhmm(str(arr_raw)[:5])
        except ValueError:
            continue
        if arr_min < dep_min:
            arr_min += 24 * 60

        services.append(
            CandidateService(
                service_id=number,
                origin=origin.upper(),
                destination=destination.upper(),
                sched_dep_min=dep_min,
                sched_arr_min=arr_min,
                platform=str(row.get("platform") or ""),
                delay_min=float(row.get("delay_minutes") or 0.0),
                cancelled=str(row.get("status", "")).upper() == "CANCELLED",
            )
        )
    return services


class IndianRailClient:
    """Fetches live Indian Railways status via RailRadar or RapidAPI IRCTC1."""

    def __init__(
        self,
        railradar_key: Optional[str] = None,
        rapidapi_key: Optional[str] = None,
        fetcher: Any = None,
    ) -> None:
        self.railradar_key = (railradar_key if railradar_key is not None else os.environ.get("RAILRADAR_API_KEY", "")).strip()
        self.rapidapi_key = (rapidapi_key if rapidapi_key is not None else os.environ.get("RAPIDAPI_KEY", "")).strip()
        self._fetcher = fetcher or _http_get_json

    @property
    def configured_provider(self) -> Optional[str]:
        if self.railradar_key:
            return "railradar"
        if self.rapidapi_key:
            return "rapidapi-irctc1"
        return None

    def get_live_status(self, train_number: str, start_day: int = 0) -> LiveTrainStatus:
        """Fetch live delay for a train number. Network/API failures return delay_min=None."""
        clean_no = train_number.strip().split()[0]

        if self.railradar_key:
            url = f"https://api.railradar.in/v1/trains/{urllib.parse.quote(clean_no)}/live"
            try:
                data = self._fetcher(
                    url,
                    {
                        "Authorization": f"Bearer {self.railradar_key}",
                        "Accept": "application/json",
                    },
                )
                return parse_railradar_live(clean_no, data)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                return LiveTrainStatus(
                    train_number=clean_no,
                    provider="railradar",
                    delay_min=None,
                    raw_ok=False,
                    error=str(exc),
                )

        if self.rapidapi_key:
            qs = urllib.parse.urlencode({"trainNo": clean_no, "startDay": str(start_day)})
            url = f"https://irctc1.p.rapidapi.com/api/v1/liveTrainStatus?{qs}"
            try:
                data = self._fetcher(
                    url,
                    {
                        "X-RapidAPI-Key": self.rapidapi_key,
                        "X-RapidAPI-Host": "irctc1.p.rapidapi.com",
                        "Accept": "application/json",
                    },
                )
                return parse_rapidapi_irctc(clean_no, data)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                return LiveTrainStatus(
                    train_number=clean_no,
                    provider="rapidapi-irctc1",
                    delay_min=None,
                    raw_ok=False,
                    error=str(exc),
                )

        return LiveTrainStatus(
            train_number=clean_no,
            provider="none",
            delay_min=None,
            raw_ok=False,
            error="No RAILRADAR_API_KEY or RAPIDAPI_KEY configured",
        )

    def get_trains_between(self, origin: str, destination: str) -> list[CandidateService]:
        """Fetch candidate trains between two station codes via RailRadar when configured."""
        if not self.railradar_key:
            return []
        url = (
            f"https://api.railradar.in/v1/trains/between/"
            f"{urllib.parse.quote(origin.upper())}/{urllib.parse.quote(destination.upper())}"
        )
        try:
            data = self._fetcher(
                url,
                {
                    "Authorization": f"Bearer {self.railradar_key}",
                    "Accept": "application/json",
                },
            )
            return parse_railradar_between(origin, destination, data)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
            return []

    def search_stations_live(self, query: str) -> list[dict[str, str]]:
        """Lookup stations via RailRadar /v1/lookup/search/stations when key is set."""
        if not self.railradar_key or not query.strip():
            return []
        qs = urllib.parse.urlencode({"q": query.strip()})
        url = f"https://api.railradar.in/v1/lookup/search/stations?{qs}"
        try:
            data = self._fetcher(
                url,
                {
                    "Authorization": f"Bearer {self.railradar_key}",
                    "Accept": "application/json",
                },
            )
            rows = data.get("data") or data.get("stations") or []
            out = []
            for row in rows:
                code = str(row.get("code") or row.get("station_code") or "").strip().upper()
                name = str(row.get("name") or row.get("station_name") or "").strip()
                if code and name:
                    out.append({"code": code, "name": name, "state": str(row.get("state") or "")})
            return out
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
            return []

    def search_trains_live(self, query: str) -> list[dict[str, str]]:
        """Lookup trains via RailRadar /v1/lookup/search/trains when key is set."""
        if not self.railradar_key or not query.strip():
            return []
        qs = urllib.parse.urlencode({"q": query.strip()})
        url = f"https://api.railradar.in/v1/lookup/search/trains?{qs}"
        try:
            data = self._fetcher(
                url,
                {
                    "Authorization": f"Bearer {self.railradar_key}",
                    "Accept": "application/json",
                },
            )
            rows = data.get("data") or data.get("trains") or []
            out = []
            for row in rows:
                num = str(row.get("number") or row.get("train_number") or "").strip()
                name = str(row.get("name") or row.get("train_name") or "").strip()
                if num and name:
                    out.append(
                        {
                            "number": num,
                            "name": name,
                            "from": str(row.get("from_station_code") or row.get("from") or "").upper(),
                            "to": str(row.get("to_station_code") or row.get("to") or "").upper(),
                            "dep": str(row.get("departure") or "")[:5],
                            "arr": str(row.get("arrival") or "")[:5],
                        }
                    )
            return out
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
            return []

    def get_train_stops_live(self, train_number: str) -> list[dict[str, str]]:
        """Fetch full stop-by-stop schedule via RailRadar GET /v1/trains/{number}."""
        if not self.railradar_key or not train_number.strip():
            return []
        clean_no = train_number.strip().split()[0]
        url = f"https://api.railradar.in/v1/trains/{urllib.parse.quote(clean_no)}"
        try:
            payload = self._fetcher(
                url,
                {
                    "Authorization": f"Bearer {self.railradar_key}",
                    "Accept": "application/json",
                },
            )
            data = payload.get("data") or payload
            rows = data.get("route") or data.get("stops") or data.get("stations") or []
            out = []
            for row in rows:
                code = str(row.get("station_code") or row.get("code") or "").strip().upper()
                name = str(row.get("station_name") or row.get("name") or code).strip()
                arr = str(row.get("arrival_time") or row.get("arrival") or row.get("arr") or "")[:5]
                dep = str(row.get("departure_time") or row.get("departure") or row.get("dep") or "")[:5]
                if code:
                    out.append({"code": code, "name": name, "arr": arr, "dep": dep})
            return out
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
            return []
