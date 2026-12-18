"""Trip state persistence for DynamoDB and local JSON storage."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Protocol

from .fog_logic import fmt_min
from .models import DelayReading, LegInfo, RiskState, TripRecord


class TripStore(Protocol):
    def list_active_trips(self) -> list[TripRecord]: ...
    def list_all_trips(self) -> list[TripRecord]: ...
    def get_trip(self, trip_id: str) -> Optional[TripRecord]: ...
    def save_trip(self, trip: TripRecord) -> None: ...
    def delete_trip(self, trip_id: str) -> None: ...


def trip_to_item(trip: TripRecord) -> dict[str, Any]:
    """Serialize a TripRecord into a DynamoDB/JSON-friendly dict."""
    return {
        "trip_id": trip.trip_id,
        "label": trip.label,
        "active": trip.active,
        "transfer_p90_min": trip.transfer_p90_min,
        "subscriber_label": trip.subscriber_label,
        "leg1": {
            "service_id": trip.leg1.service_id,
            "origin": trip.leg1.origin,
            "destination": trip.leg1.destination,
            "sched_dep_min": trip.leg1.sched_dep_min,
            "sched_arr_min": trip.leg1.sched_arr_min,
            "platform": trip.leg1.platform,
            "delay_min": trip.leg1.delay_min,
            "cancelled": trip.leg1.cancelled,
        },
        "leg2": {
            "service_id": trip.leg2.service_id,
            "origin": trip.leg2.origin,
            "destination": trip.leg2.destination,
            "sched_dep_min": trip.leg2.sched_dep_min,
            "sched_arr_min": trip.leg2.sched_arr_min,
            "platform": trip.leg2.platform,
            "delay_min": trip.leg2.delay_min,
            "cancelled": trip.leg2.cancelled,
        },
        # Core DynamoDB state attributes specified in the design
        "last_alerted_state": trip.last_alerted_state.value if trip.last_alerted_state else None,
        "last_alerted_eta": (
            fmt_min(trip.last_alerted_eta_min) if trip.last_alerted_eta_min is not None else None
        ),
        "last_alerted_eta_min": trip.last_alerted_eta_min,
        "last_delay": trip.last_delay,
        "last_update": fmt_min(trip.last_update_min) if trip.last_update_min is not None else None,
        "last_update_min": trip.last_update_min,
        "prev_delay": trip.prev_delay,
        "prev_update_min": trip.prev_update_min,
        "readings": [
            {"timestamp_min": r.timestamp_min, "delay_min": r.delay_min} for r in trip.readings
        ],
        "current_state": trip.current_state.value,
        "below_count": trip.below_count,
        "downgrade_streak": trip.below_count,
        "last_p_miss": trip.last_p_miss,
        "last_checked_min": trip.last_checked_min,
    }


def item_to_trip(item: dict[str, Any]) -> TripRecord:
    """Deserialize a DynamoDB/JSON dict into a TripRecord."""
    item = _undecimal(item)
    l1 = item["leg1"]
    l2 = item["leg2"]
    last_alerted_raw = item.get("last_alerted_state")

    return TripRecord(
        trip_id=item["trip_id"],
        label=item["label"],
        active=bool(item.get("active", True)),
        transfer_p90_min=float(item.get("transfer_p90_min", 12.0)),
        subscriber_label=item.get("subscriber_label", "commuter@example.com"),
        leg1=LegInfo(
            service_id=l1["service_id"],
            origin=l1["origin"],
            destination=l1["destination"],
            sched_dep_min=float(l1["sched_dep_min"]),
            sched_arr_min=float(l1["sched_arr_min"]),
            platform=l1.get("platform", ""),
            delay_min=float(l1.get("delay_min", 0.0)),
            cancelled=bool(l1.get("cancelled", False)),
        ),
        leg2=LegInfo(
            service_id=l2["service_id"],
            origin=l2["origin"],
            destination=l2["destination"],
            sched_dep_min=float(l2["sched_dep_min"]),
            sched_arr_min=float(l2["sched_arr_min"]),
            platform=l2.get("platform", ""),
            delay_min=float(l2.get("delay_min", 0.0)),
            cancelled=bool(l2.get("cancelled", False)),
        ),
        last_delay=_opt_float(item.get("last_delay")),
        last_update_min=_opt_float(item.get("last_update_min")),
        prev_delay=_opt_float(item.get("prev_delay")),
        prev_update_min=_opt_float(item.get("prev_update_min")),
        readings=[
            DelayReading(float(r["timestamp_min"]), float(r["delay_min"]))
            for r in item.get("readings", [])
        ],
        last_alerted_state=RiskState(last_alerted_raw) if last_alerted_raw else None,
        last_alerted_eta_min=_opt_float(item.get("last_alerted_eta_min")),
        current_state=RiskState(item.get("current_state", "SAFE")),
        below_count=int(item.get("below_count", item.get("downgrade_streak", 0))),
        last_p_miss=_opt_float(item.get("last_p_miss")),
        last_checked_min=_opt_float(item.get("last_checked_min")),
    )


def _opt_float(val: Any) -> Optional[float]:
    return None if val is None else float(val)


def _to_decimal(obj: Any) -> Any:
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: _to_decimal(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_to_decimal(v) for v in obj]
    return obj


def _undecimal(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, dict):
        return {k: _undecimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_undecimal(v) for v in obj]
    return obj


class DynamoDBStore:
    """AWS DynamoDB-backed store for trip state and trend history."""

    def __init__(self, table_name: str, boto_table: Any = None) -> None:
        if boto_table is not None:
            self._table = boto_table
        else:
            import boto3  # available in AWS Lambda runtime

            self._table = boto3.resource("dynamodb").Table(table_name)

    def list_active_trips(self) -> list[TripRecord]:
        return [t for t in self.list_all_trips() if t.active]

    def list_all_trips(self) -> list[TripRecord]:
        items: list[dict[str, Any]] = []
        resp = self._table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = self._table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [item_to_trip(item) for item in items]

    def get_trip(self, trip_id: str) -> Optional[TripRecord]:
        resp = self._table.get_item(Key={"trip_id": trip_id})
        item = resp.get("Item")
        return item_to_trip(item) if item else None

    def save_trip(self, trip: TripRecord) -> None:
        self._table.put_item(Item=_to_decimal(trip_to_item(trip)))

    def delete_trip(self, trip_id: str) -> None:
        self._table.delete_item(Key={"trip_id": trip_id})


class LocalJsonStore:
    """Simple JSON-file store mirroring DynamoDBStore for local dev and demos."""

    def __init__(self, path: Optional[str | Path] = None) -> None:
        self._path = Path(path) if path else None
        self._items: dict[str, dict[str, Any]] = {}
        if self._path and self._path.exists():
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            self._items = {k: v for k, v in raw.items()}

    def _flush(self) -> None:
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._items, indent=2), encoding="utf-8")

    def list_active_trips(self) -> list[TripRecord]:
        return [t for t in self.list_all_trips() if t.active]

    def list_all_trips(self) -> list[TripRecord]:
        return [item_to_trip(item) for item in self._items.values()]

    def get_trip(self, trip_id: str) -> Optional[TripRecord]:
        item = self._items.get(trip_id)
        return item_to_trip(item) if item else None

    def save_trip(self, trip: TripRecord) -> None:
        self._items[trip.trip_id] = trip_to_item(trip)
        self._flush()

    def delete_trip(self, trip_id: str) -> None:
        self._items.pop(trip_id, None)
        self._flush()

    def clear(self) -> None:
        self._items.clear()
        self._flush()
