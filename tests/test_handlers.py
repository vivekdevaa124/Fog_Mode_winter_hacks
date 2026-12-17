"""Integration tests for Lambda handlers, DynamoDB/SNS mocks, and API routing."""

import unittest

from fog_mode.notifier import LocalLogNotifier
from fog_mode.schedules import DEMO_SCRIPT_STEPS, build_demo_trip
from fog_mode.store import LocalJsonStore
from lambdas.api_handler import handle_api_request
from lambdas.check_connections import run_check_cycle


class FakeDynamoTable:
    """Minimal in-memory DynamoDB Table stub verifying Decimal round-trips."""

    def __init__(self) -> None:
        self.items = {}

    def put_item(self, Item):
        self.items[Item["trip_id"]] = Item

    def get_item(self, Key):
        item = self.items.get(Key["trip_id"])
        return {"Item": item} if item else {}

    def scan(self, **kwargs):
        return {"Items": list(self.items.values())}

    def delete_item(self, Key):
        self.items.pop(Key["trip_id"], None)


class FakeSNSClient:
    def __init__(self) -> None:
        self.published = []

    def publish(self, **kwargs):
        self.published.append(kwargs)
        return {"MessageId": f"sns-{len(self.published)}"}


class HandlerTests(unittest.TestCase):
    def test_demo_scenario_transitions_and_alerts(self) -> None:
        store = LocalJsonStore()
        notifier = LocalLogNotifier()
        trip = build_demo_trip()
        store.save_trip(trip)

        states = []
        for step in DEMO_SCRIPT_STEPS:
            from fog_mode.engine import parse_hhmm

            updates = {trip.trip_id: step["new_delay"]} if step["new_delay"] is not None else None
            cycle = run_check_cycle(
                now_min=parse_hhmm(step["now"]),
                trip_id=trip.trip_id,
                feed_updates=updates,
                store=store,
                notifier=notifier,
            )
            states.append(cycle["results"][0]["state"])

        self.assertEqual(states, ["SAFE", "WATCH", "AT_RISK", "SAFE"])
        kinds = [a["Attributes"]["kind"] for a in notifier.sent]
        self.assertEqual(kinds, ["ESCALATION", "ESCALATION", "RECOVERED"])

        saved = store.get_trip(trip.trip_id)
        self.assertIsNotNone(saved)
        self.assertEqual(saved.last_alerted_state.value, "SAFE")
        self.assertEqual(saved.last_delay, 10.0)
        self.assertEqual(saved.prev_delay, 20.0)

    def test_dynamodb_and_sns_adapters_roundtrip(self) -> None:
        from fog_mode.engine import parse_hhmm
        from fog_mode.notifier import SNSNotifier
        from fog_mode.store import DynamoDBStore

        fake_table = FakeDynamoTable()
        fake_sns = FakeSNSClient()
        store = DynamoDBStore("fog-mode-trips", boto_table=fake_table)
        notifier = SNSNotifier("arn:aws:sns:us-east-1:123456789012:fog-mode", sns_client=fake_sns)

        trip = build_demo_trip()
        store.save_trip(trip)

        # Force WATCH at 14:05 after a 13:35 +20m ping
        run_check_cycle(
            now_min=parse_hhmm("13:35"),
            trip_id=trip.trip_id,
            feed_updates={trip.trip_id: 20.0},
            store=store,
            notifier=notifier,
        )
        cycle = run_check_cycle(
            now_min=parse_hhmm("14:05"),
            trip_id=trip.trip_id,
            store=store,
            notifier=notifier,
        )

        self.assertEqual(cycle["results"][0]["state"], "WATCH")
        self.assertEqual(len(fake_sns.published), 1)
        stored_item = fake_table.items[trip.trip_id]
        self.assertEqual(stored_item["last_alerted_state"], "WATCH")
        self.assertEqual(stored_item["last_update"], "13:35")

    def test_api_create_update_and_delete(self) -> None:
        store = LocalJsonStore()
        notifier = LocalLogNotifier()

        status, body = handle_api_request(
            "POST",
            "/trips",
            body={
                "trip_id": "custom-1",
                "leg1": {
                    "service_id": "1W24",
                    "origin": "CRE",
                    "destination": "MAN",
                    "sched_dep": "13:18",
                    "sched_arr": "14:00",
                },
                "leg2": {
                    "service_id": "1E40",
                    "origin": "MAN",
                    "destination": "LDS",
                    "sched_dep": "14:40",
                    "sched_arr": "15:36",
                },
                "transfer_p90_min": 12,
                "now": "13:35",
                "initial_delay": 20,
            },
            store=store,
            notifier=notifier,
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["trip"]["trip_id"], "custom-1")

        status, check_body = handle_api_request(
            "POST",
            "/trips/custom-1/check",
            body={"now": "14:05"},
            store=store,
            notifier=notifier,
        )
        self.assertEqual(status, 200)
        self.assertEqual(check_body["check"]["results"][0]["state"], "WATCH")

        status, _ = handle_api_request("DELETE", "/trips/custom-1", store=store, notifier=notifier)
        self.assertEqual(status, 200)
        self.assertIsNone(store.get_trip("custom-1"))

    def test_local_flask_app_demo_and_feed_routes(self) -> None:
        from local_server import create_app

        client = create_app().test_client()
        home_resp = client.get("/")
        self.assertEqual(home_resp.status_code, 200)
        home_resp.close()

        s1 = client.post("/api/demo/step/1").get_json()
        self.assertEqual(s1["trips"][0]["evaluation"]["state"], "WATCH")
        self.assertEqual(len(s1["alerts"]), 1)

        s2 = client.post("/api/demo/step/2").get_json()
        self.assertEqual(s2["trips"][0]["evaluation"]["state"], "AT_RISK")
        self.assertGreaterEqual(len(s2["trips"][0]["evaluation"]["fallbacks"]), 1)

        s3 = client.post("/api/demo/step/3").get_json()
        self.assertEqual(s3["trips"][0]["evaluation"]["state"], "SAFE")
        self.assertEqual(len(s3["alerts"]), 3)


if __name__ == "__main__":
    unittest.main()
