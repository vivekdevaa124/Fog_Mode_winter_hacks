"""Local development server for Fog Mode (serves UI + Lambda-compatible API)."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_from_directory

from fog_mode.catalog import load_stations, load_trains
from fog_mode.engine import evaluate_trip, fmt_min, parse_hhmm
from fog_mode.indian_rail import IndianRailClient
from fog_mode.notifier import LocalLogNotifier
from fog_mode.schedules import DEMO_SCRIPT_STEPS, build_demo_trip, sample_fallback_board
from fog_mode.store import LocalJsonStore, trip_to_item
from lambdas.api_handler import handle_api_request
from lambdas.check_connections import run_check_cycle, serialize_result

STATIC_DIR = Path(__file__).resolve().parent / "static"
IST = timezone(timedelta(hours=5, minutes=30))


def create_app() -> Flask:
    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
    store = LocalJsonStore()
    notifier = LocalLogNotifier()
    rail_client = IndianRailClient()
    state: dict[str, Any] = {
        "now_min": parse_hhmm("13:35"),
        "history": [],
        "last_live_feed": None,
    }

    def _append_history(note: str, cycle: dict[str, Any]) -> None:
        for res in cycle.get("results", []):
            state["history"].insert(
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
        state["history"] = state["history"][:30]

    def reset_demo() -> dict[str, Any]:
        store.clear()
        notifier.clear()
        state["history"].clear()
        state["last_live_feed"] = None
        demo_trip = build_demo_trip()
        store.save_trip(demo_trip)
        state["now_min"] = parse_hhmm("13:35")
        cycle = run_check_cycle(
            now_min=state["now_min"],
            trip_id=demo_trip.trip_id,
            feed_updates={demo_trip.trip_id: 20.0},
            store=store,
            notifier=notifier,
            use_live_api=False,
        )
        _append_history("Walkthrough started (13:35, +20m delay)", cycle)
        return cycle

    reset_demo()

    @app.get("/")
    def index() -> Any:
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/api/state")
    def get_state() -> Any:
        now_min = state["now_min"]
        board = sample_fallback_board()
        trips_out = []
        for trip in store.list_all_trips():
            item = trip_to_item(trip)
            preview = evaluate_trip(trip, now_min=now_min, candidates=board, mutate_trip=False)
            item["evaluation"] = serialize_result(preview)
            trips_out.append(item)

        return jsonify(
            {
                "mode": "local",
                "region": "India (IRCTC / NTES)",
                "catalog_stats": {
                    "stations": len(load_stations()),
                    "trains": len(load_trains()),
                },
                "live_provider": rail_client.configured_provider,
                "last_live_feed": state["last_live_feed"],
                "now": fmt_min(now_min),
                "now_min": now_min,
                "trips": trips_out,
                "alerts": list(reversed(notifier.sent)),
                "history": state["history"],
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
        )

    @app.post("/api/demo/reset")
    def demo_reset() -> Any:
        reset_demo()
        return get_state()

    @app.post("/api/demo/step/<int:step_index>")
    def demo_step(step_index: int) -> Any:
        if step_index < 0 or step_index >= len(DEMO_SCRIPT_STEPS):
            return jsonify({"error": "Invalid demo step index"}), 400

        store.clear()
        notifier.clear()
        state["history"].clear()
        state["last_live_feed"] = None
        demo_trip = build_demo_trip()
        store.save_trip(demo_trip)

        for idx in range(step_index + 1):
            step = DEMO_SCRIPT_STEPS[idx]
            step_now = parse_hhmm(step["now"])
            state["now_min"] = step_now
            updates = (
                {demo_trip.trip_id: step["new_delay"]}
                if step.get("new_delay") is not None
                else None
            )
            cycle = run_check_cycle(
                now_min=step_now,
                trip_id=demo_trip.trip_id,
                feed_updates=updates,
                store=store,
                notifier=notifier,
                use_live_api=False,
            )
            _append_history(step["title"], cycle)

        return get_state()

    @app.post("/api/clock/advance")
    def advance_clock() -> Any:
        body = request.get_json(silent=True) or {}
        delta = float(body.get("minutes", 5))
        state["now_min"] += delta
        cycle = run_check_cycle(
            now_min=state["now_min"],
            store=store,
            notifier=notifier,
            use_live_api=False,
        )
        _append_history(f"EventBridge poll (+{delta:.0f}m, no new ping)", cycle)
        return get_state()

    @app.post("/api/trips/<trip_id>/feed")
    def push_feed(trip_id: str) -> Any:
        body = request.get_json(silent=True) or {}
        if "now" in body and body["now"]:
            state["now_min"] = parse_hhmm(body["now"])
        trip = store.get_trip(trip_id)
        if not trip:
            return jsonify({"error": "Trip not found"}), 404

        if "leg2_delay_min" in body and body["leg2_delay_min"] is not None:
            trip.leg2.delay_min = float(body["leg2_delay_min"])
            store.save_trip(trip)

        updates = None
        note = "EventBridge poll (no new feed reading)"
        if body.get("clear_feed"):
            trip.last_delay = None
            trip.last_update_min = None
            trip.prev_delay = None
            trip.prev_update_min = None
            trip.readings.clear()
            store.save_trip(trip)
            note = "Cleared live data (delay unknown)"
        elif body.get("delay_min") is not None:
            delay_val = float(body["delay_min"])
            updates = {trip_id: delay_val}
            note = f"Train update: +{delay_val:.0f}m delay"

        cycle = run_check_cycle(
            now_min=state["now_min"],
            trip_id=trip_id,
            feed_updates=updates,
            store=store,
            notifier=notifier,
            use_live_api=False,
        )
        _append_history(note, cycle)
        return get_state()

    @app.post("/api/rail/config")
    def configure_rail_key() -> Any:
        body = request.get_json(silent=True) or {}
        if "railradar_key" in body:
            rail_client.railradar_key = str(body["railradar_key"] or "").strip()
        if "rapidapi_key" in body:
            rail_client.rapidapi_key = str(body["rapidapi_key"] or "").strip()
        return get_state()

    @app.post("/api/rail/live")
    def fetch_live_indian_rail() -> Any:
        """Fetch live Indian Railways status for a trip using RailRadar or RapidAPI."""
        body = request.get_json(silent=True) or {}
        if body.get("railradar_key"):
            rail_client.railradar_key = str(body["railradar_key"]).strip()
        if body.get("rapidapi_key"):
            rail_client.rapidapi_key = str(body["rapidapi_key"]).strip()

        trip_id = body.get("trip_id")
        trip = store.get_trip(trip_id) if trip_id else None
        if not trip:
            all_trips = store.list_all_trips()
            trip = all_trips[0] if all_trips else None
        if not trip:
            return jsonify({"error": "No trip found to check"}), 404

        if not rail_client.configured_provider:
            return jsonify(
                {
                    "error": (
                        "Add a free RailRadar API key (api.railradar.in) or RapidAPI IRCTC key "
                        "to pull live Indian Railways status."
                    )
                }
            ), 400

        if body.get("use_ist_now", True):
            ist_now = datetime.now(IST)
            state["now_min"] = float(ist_now.hour * 60 + ist_now.minute)

        live = rail_client.get_live_status(trip.leg1.service_id)
        state["last_live_feed"] = {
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
            now_min=state["now_min"],
            trip_id=trip.trip_id,
            feed_updates=updates,
            store=store,
            notifier=notifier,
            rail_client=rail_client,
            use_live_api=updates is None,
        )
        note = (
            f"Live {live.provider}: {live.train_number} +{live.delay_min:.0f}m"
            if (live.raw_ok and live.delay_min is not None)
            else f"Live {live.provider} returned no delay ({live.error or 'stale'})"
        )
        _append_history(note, cycle)
        return get_state()

    @app.route("/api/<path:subpath>", methods=["GET", "POST", "DELETE", "OPTIONS"])
    def proxy_lambda_api(subpath: str) -> Any:
        body = request.get_json(silent=True) or {}
        query = dict(request.args)
        if "now" in body and body["now"] and subpath == "trips":
            state["now_min"] = parse_hhmm(body["now"])
        status, payload = handle_api_request(
            method=request.method,
            path="/" + subpath,
            body=body,
            query=query,
            store=store,
            notifier=notifier,
            rail_client=rail_client,
        )
        if request.method == "POST" and subpath == "trips" and status == 201:
            created = payload["trip"]
            run_check_cycle(
                now_min=state["now_min"],
                trip_id=created["trip_id"],
                store=store,
                notifier=notifier,
                use_live_api=False,
            )
        return jsonify(payload), status

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Fog Mode local dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5050)
    args = parser.parse_args()

    flask_app = create_app()
    print(f"Fog Mode (India) running at http://{args.host}:{args.port}")
    flask_app.run(host=args.host, port=args.port, debug=False)
