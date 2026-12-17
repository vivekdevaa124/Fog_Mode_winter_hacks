"""Tests for Indian Railways live API parsing and fallback behavior."""

import unittest

from fog_mode.catalog import load_stations, load_trains, search_stations, search_trains
from fog_mode.engine import parse_hhmm
from fog_mode.indian_rail import (
    IndianRailClient,
    parse_railradar_between,
    parse_railradar_live,
    parse_rapidapi_irctc,
)
from fog_mode.notifier import LocalLogNotifier
from fog_mode.schedules import build_demo_trip
from fog_mode.store import LocalJsonStore
from lambdas.api_handler import handle_api_request
from lambdas.check_connections import run_check_cycle


class IndianRailTests(unittest.TestCase):
    def test_parse_railradar_live(self) -> None:
        payload = {
            "success": True,
            "data": {
                "status": "RUNNING",
                "status_text": "Running 24 minutes late",
                "current_station_code": "ALJN",
                "current_station_name": "Aligarh Jn",
                "delay_minutes": 24,
            },
        }
        status = parse_railradar_live("12003", payload)
        self.assertTrue(status.raw_ok)
        self.assertEqual(status.delay_min, 24.0)
        self.assertFalse(status.cancelled)
        self.assertEqual(status.current_station, "Aligarh Jn (ALJN)")

    def test_parse_rapidapi_irctc(self) -> None:
        payload = {
            "status": True,
            "data": {
                "delay": 18,
                "current_station_name": "Ghaziabad (GZB)",
                "status_as_of": "Updated 4 mins ago",
            },
        }
        status = parse_rapidapi_irctc("12003", payload)
        self.assertTrue(status.raw_ok)
        self.assertEqual(status.delay_min, 18.0)
        self.assertEqual(status.current_station, "Ghaziabad (GZB)")

    def test_parse_railradar_between(self) -> None:
        payload = {
            "success": True,
            "data": [
                {
                    "train_number": "12005",
                    "departure_time": "17:15",
                    "arrival_time": "20:35",
                    "platform": "1",
                    "delay_minutes": 0,
                    "status": "RUNNING",
                },
                {
                    "train_number": "14095",
                    "departure_time": "14:48",
                    "arrival_time": "19:10",
                    "status": "CANCELLED",
                },
            ],
        }
        services = parse_railradar_between("NDLS", "CDG", payload)
        self.assertEqual(len(services), 2)
        self.assertEqual(services[0].service_id, "12005")
        self.assertFalse(services[0].cancelled)
        self.assertTrue(services[1].cancelled)

    def test_live_poll_failure_keeps_feed_stale_safely(self) -> None:
        def failing_fetcher(url, headers):
            raise TimeoutError("NTES upstream timeout")

        client = IndianRailClient(railradar_key="rg_test_key", fetcher=failing_fetcher)
        store = LocalJsonStore()
        notifier = LocalLogNotifier()
        trip = build_demo_trip()
        store.save_trip(trip)

        # Seed 13:35 reading, then simulate an API timeout at 14:05 -> age stays 30m -> WATCH
        run_check_cycle(
            now_min=parse_hhmm("13:35"),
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
            rail_client=client,
            use_live_api=True,
        )
        res = cycle["results"][0]
        self.assertEqual(res["state"], "WATCH")
        self.assertEqual(res["age_min"], 30.0)
        self.assertFalse(res["live_feed"]["raw_ok"])

    def test_all_india_station_and_train_catalog(self) -> None:
        stations = load_stations()
        trains = load_trains()
        self.assertGreater(len(stations), 10000)
        self.assertGreater(len(trains), 5300)

        # Verify both modern IRCTC codes and regional stations resolve cleanly
        ndls = search_stations("NDLS", limit=5)
        self.assertEqual(ndls[0]["code"], "NDLS")
        mmct = search_stations("Mumbai Central", limit=5)
        self.assertTrue(any(s["code"] == "MMCT" for s in mmct))
        small_station = search_stations("Badhal", limit=5)
        self.assertTrue(any(s["code"] == "BDHL" for s in small_station))

        # Verify Vande Bharat & classic express train search + stop lookup
        by_num = search_trains("12003", limit=5)
        self.assertTrue(any(t["number"] == "12003" for t in by_num))
        vb = search_trains("22436", limit=5)
        self.assertTrue(any("Vande Bharat" in t["name"] for t in vb))

        # Verify API routes including intermediate stops
        st_code, st_body = handle_api_request("GET", "/india/stations", query={"q": "Ernakulam"})
        self.assertEqual(st_code, 200)
        self.assertTrue(any(s["code"] == "ERS" for s in st_body["stations"]))

        tr_code, tr_body = handle_api_request("GET", "/india/trains", query={"q": "Vande Bharat"})
        self.assertEqual(tr_code, 200)
        self.assertGreaterEqual(len(tr_body["trains"]), 1)

        stops_code, stops_body = handle_api_request("GET", "/india/train/22435/stops")
        self.assertEqual(stops_code, 200)
        self.assertTrue(any(s["code"] == "CNB" and s["arr"] for s in stops_body["stops"]))

    def test_smart_polling_window_skips_distant_trips(self) -> None:
        calls = []

        def tracking_fetcher(url, headers):
            calls.append(url)
            return {"success": True, "data": {"delay_minutes": 10}}

        client = IndianRailClient(railradar_key="rg_test_key", fetcher=tracking_fetcher)
        store = LocalJsonStore()
        notifier = LocalLogNotifier()
        trip = build_demo_trip()  # Leg 2 at 14:40
        store.save_trip(trip)

        # At 09:00 (> 3 hours before 14:40) -> should NOT burn a live API call
        run_check_cycle(
            now_min=parse_hhmm("09:00"),
            trip_id=trip.trip_id,
            store=store,
            notifier=notifier,
            rail_client=client,
            use_live_api=True,
        )
        self.assertEqual(len(calls), 0)

        # At 13:35 (65m before 14:40) -> inside 3h window -> calls live API
        run_check_cycle(
            now_min=parse_hhmm("13:35"),
            trip_id=trip.trip_id,
            store=store,
            notifier=notifier,
            rail_client=client,
            use_live_api=True,
        )
        self.assertGreaterEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
