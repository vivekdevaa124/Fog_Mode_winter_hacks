"""API Gateway / Lambda Function URL handler for managing Fog Mode trips."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any, Optional

from fog_mode.catalog import get_train_stops, search_stations, search_trains
from fog_mode.engine import evaluate_trip, parse_hhmm, record_delay_reading
from fog_mode.indian_rail import IndianRailClient
from fog_mode.models import LegInfo, TripRecord
from fog_mode.notifier import AlertNotifier, LocalLogNotifier, SNSNotifier
from fog_mode.schedules import TRANSFER_PRESETS, sample_fallback_board
from fog_mode.store import DynamoDBStore, LocalJsonStore, TripStore, trip_to_item
from lambdas.check_connections import run_check_cycle, serialize_result


def _response(status: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET,POST,DELETE,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        },
        "body": json.dumps(body),
    }


def create_trip_from_payload(payload: dict[str, Any]) -> TripRecord:
    """Validate and construct a TripRecord from an API JSON body."""
    trip_id = payload.get("trip_id") or f"trip-{uuid.uuid4().hex[:8]}"
    l1 = payload["leg1"]
    l2 = payload["leg2"]

    leg1 = LegInfo(
        service_id=str(l1["service_id"]).strip(),
        origin=str(l1["origin"]).strip().upper(),
        destination=str(l1["destination"]).strip().upper(),
        sched_dep_min=parse_hhmm(l1["sched_dep"]) if "sched_dep" in l1 else float(l1["sched_dep_min"]),
        sched_arr_min=parse_hhmm(l1["sched_arr"]) if "sched_arr" in l1 else float(l1["sched_arr_min"]),
        platform=str(l1.get("platform", "")),
        delay_min=float(l1.get("delay_min", 0.0)),
    )
    leg2 = LegInfo(
        service_id=str(l2["service_id"]).strip(),
        origin=str(l2["origin"]).strip().upper(),
        destination=str(l2["destination"]).strip().upper(),
        sched_dep_min=parse_hhmm(l2["sched_dep"]) if "sched_dep" in l2 else float(l2["sched_dep_min"]),
        sched_arr_min=parse_hhmm(l2["sched_arr"]) if "sched_arr" in l2 else float(l2["sched_arr_min"]),
        platform=str(l2.get("platform", "")),
        delay_min=float(l2.get("delay_min", 0.0)),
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
        record_delay_reading(trip, parse_hhmm(payload["now"]), float(payload["initial_delay"]))

    return trip


def handle_api_request(
    method: str,
    path: str,
    body: Optional[dict[str, Any]] = None,
    query: Optional[dict[str, str]] = None,
    store: Optional[TripStore] = None,
    notifier: Optional[AlertNotifier] = None,
    rail_client: Optional[IndianRailClient] = None,
) -> tuple[int, dict[str, Any]]:
    """Framework-agnostic router shared by Lambda API handler and local Flask app."""
    active_store = store or (
        DynamoDBStore(os.environ["TRIPS_TABLE_NAME"])
        if os.environ.get("TRIPS_TABLE_NAME")
        else LocalJsonStore(os.environ.get("LOCAL_STORE_PATH", ".fog_mode_trips.json"))
    )
    active_notifier = notifier or (
        SNSNotifier(os.environ["ALERTS_TOPIC_ARN"])
        if os.environ.get("ALERTS_TOPIC_ARN")
        else LocalLogNotifier()
    )
    active_client = rail_client or IndianRailClient()
    q = query or {}
    data = body or {}
    clean_path = path.rstrip("/") or "/"

    if method == "OPTIONS":
        return 200, {"ok": True}

    if method == "GET" and clean_path == "/health":
        return 200, {"status": "ok", "service": "fog-mode"}

    if method == "GET" and clean_path == "/india/stations":
        query_text = q.get("q", "")
        limit = min(30, max(1, int(q.get("limit", "12"))))
        local_hits = search_stations(query_text, limit=limit)
        live_hits = active_client.search_stations_live(query_text)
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
        live_hits = active_client.search_trains_live(query_text)
        seen = {t["number"] for t in live_hits}
        merged = live_hits + [t for t in local_hits if t["number"] not in seen]
        return 200, {"trains": merged[:limit]}

    parts = [p for p in clean_path.split("/") if p]
    if method == "GET" and len(parts) == 4 and parts[0] == "india" and parts[1] == "train" and parts[3] == "stops":
        train_num = parts[2]
        live_stops = active_client.get_train_stops_live(train_num)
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
        for trip in active_store.list_all_trips():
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
        active_store.save_trip(trip)
        return 201, {"trip": trip_to_item(trip)}

    if len(parts) >= 2 and parts[0] == "trips":
        trip_id = parts[1]
        if method == "DELETE" and len(parts) == 2:
            active_store.delete_trip(trip_id)
            return 200, {"deleted": trip_id}

        if method == "POST" and len(parts) == 3 and parts[2] in ("check", "update"):
            trip = active_store.get_trip(trip_id)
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
                active_store.save_trip(trip)

            cycle = run_check_cycle(
                now_min=now_min,
                trip_id=trip_id,
                feed_updates=updates,
                store=active_store,
                notifier=active_notifier,
            )
            updated_trip = active_store.get_trip(trip_id)
            return 200, {
                "trip": trip_to_item(updated_trip) if updated_trip else None,
                "check": cycle,
            }

    return 404, {"error": f"No route for {method} {clean_path}"}


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entrypoint for HTTP API v2 / API Gateway."""
    req_ctx = event.get("requestContext", {})
    http_info = req_ctx.get("http", {})
    method = http_info.get("method") or event.get("httpMethod", "GET")
    path = event.get("rawPath") or event.get("path", "/")
    query = event.get("queryStringParameters") or {}

    raw_body = event.get("body")
    parsed_body: dict[str, Any] = {}
    if raw_body:
        try:
            parsed_body = json.loads(raw_body)
        except json.JSONDecodeError:
            return _response(400, {"error": "Body must be valid JSON"})

    status, payload = handle_api_request(method, path, body=parsed_body, query=query)
    return _response(status, payload)
