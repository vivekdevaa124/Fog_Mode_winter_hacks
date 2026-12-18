"""AWS Lambda Function URL handler (serves web UI + JSON API with zero API Gateway)."""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fog_mode.catalog import get_train_stops, load_stations, load_trains, search_stations, search_trains
from fog_mode.fog_logic import (
    current_epoch_minutes,
    evaluate_trip,
    fmt_min,
    parse_hhmm,
    record_delay_reading,
)
from fog_mode.indian_rail import IndianRailClient
from fog_mode.models import LegInfo, TripRecord
from fog_mode.notifier import AlertNotifier, LocalLogNotifier, SNSNotifier
from fog_mode.schedules import DEMO_SCRIPT_STEPS, TRANSFER_PRESETS, build_demo_trip, sample_fallback_board
from fog_mode.store import DynamoDBStore, LocalJsonStore, TripStore, trip_to_item
from lambdas.check_connections import run_check_cycle, serialize_result

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
IST = timezone(timedelta(hours=5, minutes=30))

_STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _response(
    status: int,
    body: Any,
    content_type: str = "application/json; charset=utf-8",
) -> dict[str, Any]:
    raw_body = body if isinstance(body, str) else json.dumps(body)
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": content_type,
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET,POST,DELETE,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        },
        "body": raw_body,
    }


def create_trip_from_payload(payload: dict[str, Any]) -> TripRecord:
    """Validate and construct a TripRecord from an API JSON body."""
    trip_id = payload.get("trip_id") or f"trip-{uuid.uuid4().hex[:8]}"
    l1 = payload["leg1"]
    l2 = payload["leg2"]

    l1_dep = parse_hhmm(l1["sched_dep"]) if "sched_dep" in l1 else float(l1["sched_dep_min"])
    l1_arr = (
        parse_hhmm(l1["sched_arr"], after_epoch_min=l1_dep)
        if "sched_arr" in l1
        else float(l1["sched_arr_min"])
    )
    leg1 = LegInfo(
        service_id=str(l1["service_id"]).strip(),
        origin=str(l1["origin"]).strip().upper(),
        destination=str(l1["destination"]).strip().upper(),
        sched_dep_min=l1_dep,
        sched_arr_min=l1_arr,
        platform=str(l1.get("platform", "")),
        delay_min=float(l1.get("delay_min", 0.0)),
    )

    l2_dep = (
        parse_hhmm(l2["sched_dep"], after_epoch_min=l1_arr)
        if "sched_dep" in l2
        else float(l2["sched_dep_min"])
    )
    l2_arr = (
        parse_hhmm(l2["sched_arr"], after_epoch_min=l2_dep)
        if "sched_arr" in l2
        else float(l2["sched_arr_min"])
    )
    leg2 = LegInfo(
        service_id=str(l2["service_id"]).strip(),
        origin=str(l2["origin"]).strip().upper(),
        destination=str(l2["destination"]).strip().upper(),
        sched_dep_min=l2_dep,
        sched_arr_min=l2_arr,
        platform=str(l2.get("platform", "")),
        delay_min=float(l2.get("delay_min", 0.0)),
        cancelled=bool(l2.get("cancelled", False)),
    )

    label = payload.get("label") or f"{leg1.origin} -> {leg1.destination} -> {leg2.destination}"
    trip = TripRecord(
        trip_id=trip_id,
        label=label,
        leg1=leg1,
        leg2=leg2,
        transfer_p90_min=float(payload.get("transfer_p90_min", 12.0)),
        subscriber_label=str(payload.get("subscriber_label", "commuter@sns")),
        active=True,
    )

    if payload.get("initial_delay") is not None and payload.get("now"):
        now_ep = parse_hhmm(payload["now"], after_epoch_min=l1_arr - 240.0)
        record_delay_reading(trip, now_ep, float(payload["initial_delay"]))

    return trip


class FogModeRouter:
    """Shared request router for AWS Lambda Function URL and local HTTP server."""

    def __init__(
        self,
        store: Optional[TripStore] = None,
        notifier: Optional[AlertNotifier] = None,
        rail_client: Optional[IndianRailClient] = None,
        seed_demo: bool = False,
    ) -> None:
        self.store = store or (
            DynamoDBStore(os.environ["TRIPS_TABLE_NAME"])
            if os.environ.get("TRIPS_TABLE_NAME")
            else LocalJsonStore(os.environ.get("LOCAL_STORE_PATH", ".fog_mode_trips.json"))
        )
        self.notifier = notifier or (
            SNSNotifier(os.environ["ALERTS_TOPIC_ARN"])
            if os.environ.get("ALERTS_TOPIC_ARN")
            else LocalLogNotifier()
        )
        self.rail_client = rail_client or IndianRailClient()
        self.now_min: float = parse_hhmm("13:25")
        self.history: list[dict[str, Any]] = []
        self.alert_log: list[dict[str, Any]] = []
        self.last_live_feed: Optional[dict[str, Any]] = None

        if seed_demo or not self.store.list_all_trips():
            self.reset_demo()

    def _append_history(self, note: str, cycle: dict[str, Any]) -> None:
        for res in cycle.get("results", []):
            if res.get("alert_sent"):
                self.alert_log.append(res["alert_sent"])
            self.history.insert(
                0,
                {
                    "now": res["now"],
                    "trip_id": res["trip_id"],
                    "state": res["state"],
                    "p_miss": res["p_miss"],
                    "eta": res["eta"],
                    "sigma_min": res["sigma_min"],
                    "margin_min": res["margin_min"],
                    "alert_kind": (
                        res["alert_sent"]["Attributes"]["kind"] if res.get("alert_sent") else None
                    ),
                    "note": note,
                },
            )
        self.history = self.history[:30]

    def reset_demo(self) -> dict[str, Any]:
        for t in self.store.list_all_trips():
            self.store.delete_trip(t.trip_id)
        if hasattr(self.notifier, "clear"):
            self.notifier.clear()
        self.alert_log.clear()
        self.history.clear()
        self.last_live_feed = None

        demo_trip = build_demo_trip()
        self.store.save_trip(demo_trip)
        self.now_min = parse_hhmm("13:25")
        cycle = run_check_cycle(
            now_min=self.now_min,
            trip_id=demo_trip.trip_id,
            feed_updates={demo_trip.trip_id: 20.0},
            store=self.store,
            notifier=self.notifier,
            use_live_api=False,
        )
        self._append_history("Walkthrough started (13:25, +20m delay)", cycle)
        return cycle

    def get_state_payload(self) -> dict[str, Any]:
        board = sample_fallback_board()
        trips_out = []
        for trip in self.store.list_all_trips():
            item = trip_to_item(trip)
            preview = evaluate_trip(trip, now_min=self.now_min, candidates=board, mutate_trip=False)
            item["evaluation"] = serialize_result(preview)
            trips_out.append(item)

        alerts_source = self.notifier.sent if hasattr(self.notifier, "sent") else self.alert_log
        return {
            "mode": "aws-lambda" if os.environ.get("TRIPS_TABLE_NAME") else "local",
            "architecture": ["EventBridge", "Lambda", "DynamoDB", "SNS"],
            "region": "India (IRCTC / NTES)",
            "catalog_stats": {
                "stations": len(load_stations()),
                "trains": len(load_trains()),
            },
            "live_provider": self.rail_client.configured_provider,
            "last_live_feed": self.last_live_feed,
            "now": fmt_min(self.now_min),
            "now_min": self.now_min,
            "trips": trips_out,
            "alerts": list(reversed(alerts_source)),
            "history": self.history,
            "demo_steps": DEMO_SCRIPT_STEPS,
            "board": [
                {
                    "service_id": s.service_id,
                    "dep": fmt_min(s.sched_dep_min),
                    "arr": fmt_min(s.sched_arr_min),
                    "platform": s.platform,
                    "cancelled": s.cancelled,
                }
                for s in board
            ],
        }

    def dispatch(
        self,
        method: str,
        raw_path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, str]] = None,
    ) -> tuple[int, Any, str]:
        """Handle both static UI files and JSON endpoints; returns (status, body, content_type)."""
        clean_raw = raw_path.rstrip("/") or "/"
        if method == "GET" and clean_raw in _STATIC_FILES:
            filename, ctype = _STATIC_FILES[clean_raw]
            file_path = STATIC_DIR / filename
            if file_path.exists():
                return 200, file_path.read_text(encoding="utf-8"), ctype
            return 404, {"error": f"Static asset {filename} not found"}, "application/json; charset=utf-8"

        # Strip optional /api prefix so Lambda Function URL and local server share identical routes
        api_path = clean_raw[4:] if clean_raw.startswith("/api/") else ("/" if clean_raw == "/api" else clean_raw)
        status, payload = self._route_api(method, api_path, body or {}, query or {})
        return status, payload, "application/json; charset=utf-8"

    def _route_api(
        self,
        method: str,
        clean_path: str,
        data: dict[str, Any],
        q: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if method == "OPTIONS":
            return 200, {"ok": True}

        if method == "GET" and clean_path == "/health":
            return 200, {"status": "ok", "service": "fog-mode"}

        if method == "GET" and clean_path == "/state":
            return 200, self.get_state_payload()

        if method == "POST" and clean_path == "/demo/reset":
            self.reset_demo()
            return 200, self.get_state_payload()

        parts = [p for p in clean_path.split("/") if p]

        if method == "POST" and len(parts) == 3 and parts[0] == "demo" and parts[1] == "step":
            try:
                step_index = int(parts[2])
            except ValueError:
                return 400, {"error": "Invalid step index"}
            if step_index < 0 or step_index >= len(DEMO_SCRIPT_STEPS):
                return 400, {"error": "Invalid demo step index"}

            for t in self.store.list_all_trips():
                self.store.delete_trip(t.trip_id)
            if hasattr(self.notifier, "clear"):
                self.notifier.clear()
            self.alert_log.clear()
            self.history.clear()
            self.last_live_feed = None

            demo_trip = build_demo_trip()
            self.store.save_trip(demo_trip)
            for idx in range(step_index + 1):
                step = DEMO_SCRIPT_STEPS[idx]
                step_now = parse_hhmm(step["now"])
                self.now_min = step_now
                updates = (
                    {demo_trip.trip_id: step["new_delay"]}
                    if step.get("new_delay") is not None
                    else None
                )
                cycle = run_check_cycle(
                    now_min=step_now,
                    trip_id=demo_trip.trip_id,
                    feed_updates=updates,
                    store=self.store,
                    notifier=self.notifier,
                    use_live_api=False,
                )
                self._append_history(step["title"], cycle)

                if step.get("confirm_now"):
                    confirm_now = parse_hhmm(step["confirm_now"])
                    self.now_min = confirm_now
                    c_updates = (
                        {demo_trip.trip_id: step["confirm_delay"]}
                        if step.get("confirm_delay") is not None
                        else None
                    )
                    cycle2 = run_check_cycle(
                        now_min=confirm_now,
                        trip_id=demo_trip.trip_id,
                        feed_updates=c_updates,
                        store=self.store,
                        notifier=self.notifier,
                        use_live_api=False,
                    )
                    self._append_history(f"{step['title']} (2nd check)", cycle2)
            return 200, self.get_state_payload()

        if method == "POST" and clean_path == "/clock/advance":
            delta = float(data.get("minutes", 5))
            self.now_min += delta
            cycle = run_check_cycle(
                now_min=self.now_min,
                store=self.store,
                notifier=self.notifier,
                use_live_api=False,
            )
            self._append_history(f"EventBridge poll (+{delta:.0f}m, no new ping)", cycle)
            return 200, self.get_state_payload()

        if method == "POST" and clean_path == "/rail/config":
            if "railradar_key" in data:
                self.rail_client.railradar_key = str(data["railradar_key"] or "").strip()
            if "rapidapi_key" in data:
                self.rail_client.rapidapi_key = str(data["rapidapi_key"] or "").strip()
            return 200, self.get_state_payload()

        if method == "POST" and clean_path == "/rail/live":
            if data.get("railradar_key"):
                self.rail_client.railradar_key = str(data["railradar_key"]).strip()
            if data.get("rapidapi_key"):
                self.rail_client.rapidapi_key = str(data["rapidapi_key"]).strip()

            trip_id = data.get("trip_id")
            trip = self.store.get_trip(trip_id) if trip_id else None
            if not trip:
                all_trips = self.store.list_all_trips()
                trip = all_trips[0] if all_trips else None
            if not trip:
                return 404, {"error": "No trip found to check"}

            if not self.rail_client.configured_provider:
                return 400, {
                    "error": (
                        "Add a free RailRadar API key (api.railradar.in) or RapidAPI IRCTC key "
                        "to pull live Indian Railways status."
                    )
                }

            if data.get("use_ist_now", True):
                self.now_min = current_epoch_minutes()

            live = self.rail_client.get_live_status(trip.leg1.service_id)
            self.last_live_feed = {
                "train_number": live.train_number,
                "provider": live.provider,
                "delay_min": live.delay_min,
                "cancelled": live.cancelled,
                "status_text": live.status_text,
                "current_station": live.current_station,
                "raw_ok": live.raw_ok,
                "error": live.error,
            }
            updates = (
                {trip.trip_id: live.delay_min}
                if (live.raw_ok and live.delay_min is not None)
                else None
            )
            cycle = run_check_cycle(
                now_min=self.now_min,
                trip_id=trip.trip_id,
                feed_updates=updates,
                store=self.store,
                notifier=self.notifier,
                rail_client=self.rail_client,
                use_live_api=updates is None,
            )
            note = (
                f"Live {live.provider}: {live.train_number} +{live.delay_min:.0f}m"
                if (live.raw_ok and live.delay_min is not None)
                else f"Live {live.provider} returned no delay ({live.error or 'stale'})"
            )
            self._append_history(note, cycle)
            return 200, self.get_state_payload()

        if method == "GET" and clean_path == "/india/stations":
            query_text = q.get("q", "")
            limit = min(30, max(1, int(q.get("limit", "12"))))
            local_hits = search_stations(query_text, limit=limit)
            live_hits = self.rail_client.search_stations_live(query_text)
            seen = {s["code"] for s in live_hits}
            merged = live_hits + [s for s in local_hits if s["code"] not in seen]
            return 200, {"stations": merged[:limit]}

        if method == "GET" and clean_path == "/india/trains":
            query_text = q.get("q", "")
            limit = min(30, max(1, int(q.get("limit", "12"))))
            local_hits = search_trains(
                query=query_text,
                origin=q.get("from", ""),
                destination=q.get("to", ""),
                limit=limit,
            )
            live_hits = self.rail_client.search_trains_live(query_text)
            seen = {t["number"] for t in live_hits}
            merged = live_hits + [t for t in local_hits if t["number"] not in seen]
            return 200, {"trains": merged[:limit]}

        if method == "GET" and len(parts) == 4 and parts[0] == "india" and parts[1] == "train" and parts[3] == "stops":
            train_num = parts[2]
            live_stops = self.rail_client.get_train_stops_live(train_num)
            stops = live_stops or get_train_stops(train_num)
            return 200, {"train_number": train_num, "stops": stops, "source": "live" if live_stops else "catalog"}

        if method == "GET" and clean_path == "/schedules":
            board = [
                {
                    "service_id": s.service_id,
                    "origin": s.origin,
                    "destination": s.destination,
                    "sched_dep_min": s.sched_dep_min,
                    "sched_arr_min": s.sched_arr_min,
                    "platform": s.platform,
                    "delay_min": s.delay_min,
                    "cancelled": s.cancelled,
                }
                for s in sample_fallback_board()
            ]
            return 200, {"transfer_presets": TRANSFER_PRESETS, "services": board}

        if method == "GET" and clean_path == "/trips":
            now_raw = q.get("now")
            now_min = parse_hhmm(now_raw) if now_raw else None
            board = sample_fallback_board()
            items = []
            for trip in self.store.list_all_trips():
                entry = trip_to_item(trip)
                if now_min is not None:
                    preview = evaluate_trip(trip, now_min=now_min, candidates=board, mutate_trip=False)
                    entry["evaluation"] = serialize_result(preview)
                items.append(entry)
            return 200, {"trips": items}

        if method == "POST" and clean_path == "/trips":
            try:
                trip = create_trip_from_payload(data)
            except (KeyError, ValueError, TypeError) as exc:
                return 400, {"error": f"Invalid trip payload: {exc}"}
            if "now" in data and data["now"]:
                self.now_min = parse_hhmm(data["now"], after_epoch_min=trip.leg1.sched_arr_min - 240.0)
            self.store.save_trip(trip)
            cycle = run_check_cycle(
                now_min=self.now_min,
                trip_id=trip.trip_id,
                store=self.store,
                notifier=self.notifier,
                use_live_api=False,
            )
            self._append_history(f"Tracking {trip.label}", cycle)
            updated = self.store.get_trip(trip.trip_id) or trip
            return 201, {"trip": trip_to_item(updated)}

        if len(parts) >= 2 and parts[0] == "trips":
            trip_id = parts[1]
            if method == "DELETE" and len(parts) == 2:
                self.store.delete_trip(trip_id)
                return 200, {"deleted": trip_id}

            if method == "POST" and len(parts) == 3 and parts[2] == "feed":
                trip = self.store.get_trip(trip_id)
                if not trip:
                    return 404, {"error": f"Trip {trip_id!r} not found"}
                if "now" in data and data["now"]:
                    self.now_min = parse_hhmm(data["now"], after_epoch_min=trip.leg1.sched_arr_min - 240.0)

                dirty = False
                if "leg2_delay_min" in data and data["leg2_delay_min"] is not None:
                    trip.leg2.delay_min = float(data["leg2_delay_min"])
                    dirty = True
                if "leg2_cancelled" in data and data["leg2_cancelled"] is not None:
                    trip.leg2.cancelled = bool(data["leg2_cancelled"])
                    dirty = True
                if dirty:
                    self.store.save_trip(trip)

                updates = None
                note = "EventBridge poll (no new feed reading)"
                if data.get("clear_feed"):
                    trip.last_delay = None
                    trip.last_update_min = None
                    trip.prev_delay = None
                    trip.prev_update_min = None
                    trip.readings.clear()
                    self.store.save_trip(trip)
                    note = "Cleared live data (delay unknown)"
                elif data.get("delay_min") is not None:
                    delay_val = float(data["delay_min"])
                    updates = {trip_id: delay_val}
                    note = f"Train update: +{delay_val:.0f}m delay"

                cycle = run_check_cycle(
                    now_min=self.now_min,
                    trip_id=trip_id,
                    feed_updates=updates,
                    store=self.store,
                    notifier=self.notifier,
                    use_live_api=False,
                )
                self._append_history(note, cycle)
                return 200, self.get_state_payload()

            if method == "POST" and len(parts) == 3 and parts[2] in ("check", "update"):
                trip = self.store.get_trip(trip_id)
                if not trip:
                    return 404, {"error": f"Trip {trip_id!r} not found"}

                now_raw = data.get("now")
                now_min = parse_hhmm(now_raw) if isinstance(now_raw, str) else data.get("now_min")
                updates = None
                if parts[2] == "update" and "delay_min" in data:
                    delay_val = None if data["delay_min"] is None else float(data["delay_min"])
                    updates = {trip_id: delay_val}

                if "leg2_delay_min" in data and data["leg2_delay_min"] is not None:
                    trip.leg2.delay_min = float(data["leg2_delay_min"])
                    self.store.save_trip(trip)

                cycle = run_check_cycle(
                    now_min=now_min,
                    trip_id=trip_id,
                    feed_updates=updates,
                    store=self.store,
                    notifier=self.notifier,
                    use_live_api=False,
                )
                updated_trip = self.store.get_trip(trip_id)
                return 200, {
                    "trip": trip_to_item(updated_trip) if updated_trip else None,
                    "check": cycle,
                }

        return 404, {"error": f"No route for {method} {clean_path}"}


_LAMBDA_ROUTER: Optional[FogModeRouter] = None


def _get_lambda_router() -> FogModeRouter:
    global _LAMBDA_ROUTER
    if _LAMBDA_ROUTER is None:
        _LAMBDA_ROUTER = FogModeRouter()
    return _LAMBDA_ROUTER


def handle_api_request(
    method: str,
    path: str,
    body: Optional[dict[str, Any]] = None,
    query: Optional[dict[str, str]] = None,
    store: Optional[TripStore] = None,
    notifier: Optional[AlertNotifier] = None,
    rail_client: Optional[IndianRailClient] = None,
) -> tuple[int, dict[str, Any]]:
    """Stateless helper used by tests and CLI scripts."""
    router = FogModeRouter(store=store, notifier=notifier, rail_client=rail_client, seed_demo=False)
    status, payload, _ = router.dispatch(method, path, body=body, query=query)
    return status, payload


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda Function URL entrypoint."""
    req_ctx = event.get("requestContext", {})
    http_info = req_ctx.get("http", {})
    method = http_info.get("method") or event.get("httpMethod", "GET")
    path = event.get("rawPath") or event.get("path", "/")
    query = event.get("queryStringParameters") or {}

    raw_body = event.get("body")
    parsed_body: dict[str, Any] = {}
    if raw_body:
        if event.get("isBase64Encoded"):
            raw_body = base64.b64decode(raw_body).decode("utf-8")
        try:
            parsed_body = json.loads(raw_body)
        except json.JSONDecodeError:
            return _response(400, {"error": "Body must be valid JSON"})

    status, payload, ctype = _get_lambda_router().dispatch(
        method, path, body=parsed_body, query=query
    )
    return _response(status, payload, content_type=ctype)
