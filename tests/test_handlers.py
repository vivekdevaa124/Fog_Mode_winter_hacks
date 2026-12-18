"""Integration tests for Lambda handlers, DynamoDB/SNS mocks, and Function URL routing."""

import json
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
            from fog_mode.fog_logic import parse_hhmm

            updates = {trip.trip_id: step["new_delay"]} if step["new_delay"] is not None else None
            cycle = run_check_cycle(
                now_min=parse_hhmm(step["now"]),
                trip_id=trip.trip_id,
                feed_updates=updates,
                store=store,
                notifier=notifier,
                use_live_api=False,
            )
            if step.get("confirm_now"):
                c_updates = (
                    {trip.trip_id: step["confirm_delay"]}
                    if step.get("confirm_delay") is not None
                    else None
                )
                cycle = run_check_cycle(
                    now_min=parse_hhmm(step["confirm_now"]),
                    trip_id=trip.trip_id,
                    feed_updates=c_updates,
                    store=store,
                    notifier=notifier,
                    use_live_api=False,
                )
            states.append(cycle["results"][0]["state"])

        self.assertEqual(states, ["SAFE", "WATCH", "AT_RISK", "SAFE"])
        kinds = [a["Attributes"]["kind"] for a in notifier.sent]
        self.assertEqual(kinds, ["ESCALATION", "ESCALATION", "RECOVERED"])

        saved = store.get_trip(trip.trip_id)
        self.assertIsNotNone(saved)
        self.assertEqual(saved.last_alerted_state.value, "SAFE")
        self.assertEqual(saved.last_delay, 10.0)
        self.assertEqual(saved.prev_delay, 10.0)
        self.assertEqual(saved.below_count, 0)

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

        # Force WATCH at 14:05 after a 13:25 +20m ping (age=40m -> sigma=14m)
        run_check_cycle(
            now_min=parse_hhmm("13:25"),
            trip_id=trip.trip_id,
            feed_updates={trip.trip_id: 20.0},
            store=store,
            notifier=notifier,
            use_live_api=False,
        )
        cycle = run_check_cycle(
            now_min=parse_hhmm("14:05"),
            trip_id=trip.trip_id,
            store=store,
            notifier=notifier,
            use_live_api=False,
        )

        self.assertEqual(cycle["results"][0]["state"], "WATCH")
        self.assertEqual(len(fake_sns.published), 1)
        stored_item = fake_table.items[trip.trip_id]
        self.assertEqual(stored_item["last_alerted_state"], "WATCH")
        self.assertEqual(stored_item["last_update"], "13:25")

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
                "now": "13:25",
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

    def test_lambda_function_url_and_local_router(self) -> None:
        from lambdas.api_handler import FogModeRouter, _get_lambda_router, lambda_handler
        import lambdas.api_handler as api_mod

        router = FogModeRouter(
            store=LocalJsonStore(),
            notifier=LocalLogNotifier(),
            seed_demo=True,
        )
        api_mod._LAMBDA_ROUTER = router
        try:
            html_resp = lambda_handler(
                {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/"}
            )
            self.assertEqual(html_resp["statusCode"], 200)
            self.assertIn("text/html", html_resp["headers"]["Content-Type"])
            self.assertIn("Fog Mode", html_resp["body"])

            js_resp = lambda_handler(
                {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/static/app.js"}
            )
            self.assertEqual(js_resp["statusCode"], 200)
            self.assertIn("application/javascript", js_resp["headers"]["Content-Type"])

            s1 = json.loads(
                lambda_handler(
                    {"requestContext": {"http": {"method": "POST"}}, "rawPath": "/api/demo/step/1"}
                )["body"]
            )
            self.assertEqual(s1["trips"][0]["evaluation"]["state"], "WATCH")
            self.assertEqual(len(s1["alerts"]), 1)

            s2 = json.loads(
                lambda_handler(
                    {"requestContext": {"http": {"method": "POST"}}, "rawPath": "/api/demo/step/2"}
                )["body"]
            )
            self.assertEqual(s2["trips"][0]["evaluation"]["state"], "AT_RISK")
            self.assertGreaterEqual(len(s2["trips"][0]["evaluation"]["fallbacks"]), 1)

            s3 = json.loads(
                lambda_handler(
                    {"requestContext": {"http": {"method": "POST"}}, "rawPath": "/api/demo/step/3"}
                )["body"]
            )
            self.assertEqual(s3["trips"][0]["evaluation"]["state"], "SAFE")
            self.assertEqual(len(s3["alerts"]), 3)
        finally:
            api_mod._LAMBDA_ROUTER = None


if __name__ == "__main__":
    unittest.main()
