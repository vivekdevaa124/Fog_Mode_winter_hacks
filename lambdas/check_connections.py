"""EventBridge-triggered Lambda that checks active trips and publishes SNS alerts."""

from __future__ import annotations

import os
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fog_mode.engine import evaluate_trip, fmt_min, parse_hhmm, record_delay_reading
from fog_mode.indian_rail import IndianRailClient
from fog_mode.notifier import AlertNotifier, LocalLogNotifier, SNSNotifier
from fog_mode.schedules import sample_fallback_board
from fog_mode.store import DynamoDBStore, LocalJsonStore, TripStore

IST = timezone(timedelta(hours=5, minutes=30))
LIVE_POLL_WINDOW_MIN = 180.0  # Only call external live API within 3h of Leg 2 departure


def _current_ist_minutes() -> float:
    now = datetime.now(IST)
    return float(now.hour * 60 + now.minute + now.second / 60.0)


def _resolve_store(store: Optional[TripStore]) -> TripStore:
    if store is not None:
        return store
    table = os.environ.get("TRIPS_TABLE_NAME")
    if table:
        return DynamoDBStore(table)
    return LocalJsonStore(os.environ.get("LOCAL_STORE_PATH", ".fog_mode_trips.json"))


def _resolve_notifier(notifier: Optional[AlertNotifier]) -> AlertNotifier:
    if notifier is not None:
        return notifier
    topic_arn = os.environ.get("ALERTS_TOPIC_ARN")
    if topic_arn:
        return SNSNotifier(topic_arn)
    return LocalLogNotifier()


def serialize_result(res: Any) -> dict[str, Any]:
    return {
        "trip_id": res.trip_id,
        "now": fmt_min(res.now_min),
        "now_min": res.now_min,
        "delay_known": res.delay_known,
        "age_min": res.age_min,
        "trend_per_min": res.trend_per_min,
        "projected_delay_min": res.projected_delay_min,
        "eta": fmt_min(res.eta_min),
        "eta_min": res.eta_min,
        "sigma_min": res.sigma_min,
        "transfer_p90_min": res.transfer_p90_min,
        "leg2_dep": fmt_min(res.leg2_dep_eff_min),
        "leg2_dep_min": res.leg2_dep_eff_min,
        "margin_min": res.margin_min,
        "p_miss": res.p_miss,
        "raw_state": res.raw_state.value,
        "escalated_by_urgency": res.escalated_by_urgency,
        "state": res.next_state.value,
        "downgrade_streak": res.downgrade_streak,
        "reason": res.reason,
        "fallbacks": [
            {
                **asdict(fb),
                "dep": fmt_min(fb.dep_min),
                "arr": fmt_min(fb.arr_min),
            }
            for fb in res.fallbacks
        ],
    }


def run_check_cycle(
    now_min: Optional[float] = None,
    trip_id: Optional[str] = None,
    feed_updates: Optional[dict[str, Optional[float]]] = None,
    store: Optional[TripStore] = None,
    notifier: Optional[AlertNotifier] = None,
    candidates: Optional[list[Any]] = None,
    rail_client: Optional[IndianRailClient] = None,
    use_live_api: bool = True,
) -> dict[str, Any]:
    """Evaluate active trips, persist DynamoDB state, and publish SNS alerts."""
    active_store = _resolve_store(store)
    active_notifier = _resolve_notifier(notifier)
    client = rail_client or IndianRailClient()
    check_now = _current_ist_minutes() if now_min is None else float(now_min)
    updates = feed_updates or {}

    if trip_id:
        single = active_store.get_trip(trip_id)
        trips = [single] if (single and single.active) else []
    else:
        trips = active_store.list_active_trips()

    results = []
    alerts_sent = []

    for trip in trips:
        live_meta = None
        mins_to_leg2 = (trip.leg2.sched_dep_min + trip.leg2.delay_min) - check_now
        within_live_window = -15.0 <= mins_to_leg2 <= LIVE_POLL_WINDOW_MIN

        if trip.trip_id in updates:
            record_delay_reading(trip, check_now, updates[trip.trip_id])
        elif use_live_api and client.configured_provider and within_live_window:
            live = client.get_live_status(trip.leg1.service_id)
            live_meta = {
                "provider": live.provider,
                "status_text": live.status_text,
                "current_station": live.current_station,
                "raw_ok": live.raw_ok,
                "error": live.error,
            }
            if live.raw_ok and live.delay_min is not None:
                record_delay_reading(trip, check_now, live.delay_min)

        board = candidates
        if board is None:
            live_board = (
                client.get_trains_between(trip.leg2.origin, trip.leg2.destination)
                if (use_live_api and client.configured_provider == "railradar" and within_live_window)
                else []
            )
            board = live_board or sample_fallback_board()

        res = evaluate_trip(trip, now_min=check_now, candidates=board, mutate_trip=True)
        active_store.save_trip(trip)

        item = serialize_result(res)
        item["live_feed"] = live_meta
        if res.alert is not None:
            sent = active_notifier.publish(res.alert)
            alerts_sent.append(sent)
            item["alert_sent"] = sent
        else:
            item["alert_sent"] = None

        results.append(item)

    return {
        "checked": len(results),
        "alerts_count": len(alerts_sent),
        "now": fmt_min(check_now),
        "results": results,
        "alerts": alerts_sent,
    }


def lambda_handler(event: Optional[dict[str, Any]], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entrypoint for EventBridge scheduled checks."""
    evt = event or {}
    now_raw = evt.get("now")
    now_min = parse_hhmm(now_raw) if isinstance(now_raw, str) else evt.get("now_min")
    return run_check_cycle(
        now_min=now_min,
        trip_id=evt.get("trip_id"),
        feed_updates=evt.get("feed_updates"),
    )
