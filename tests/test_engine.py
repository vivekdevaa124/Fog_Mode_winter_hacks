"""Unit tests for Steps 0-12 uncertainty model, epoch minutes, hysteresis, and fallbacks."""

import unittest

from fog_mode.fog_logic import (
    evaluate_trip,
    find_fallback_services,
    fmt_min,
    parse_hhmm,
    record_delay_reading,
)
from fog_mode.models import CandidateService, LegInfo, RiskState, TripRecord


def _make_trip(
    sched_arr: str = "14:00",
    leg2_dep: str = "14:40",
    transfer_p90: float = 12.0,
) -> TripRecord:
    l1_dep = parse_hhmm("13:18")
    l1_arr = parse_hhmm(sched_arr, after_epoch_min=l1_dep - 60)
    l2_dep = parse_hhmm(leg2_dep, after_epoch_min=l1_arr - 60)
    return TripRecord(
        trip_id="t1",
        label="CRE -> MAN -> LDS",
        leg1=LegInfo(
            service_id="1W24",
            origin="CRE",
            destination="MAN",
            sched_dep_min=l1_dep,
            sched_arr_min=l1_arr,
        ),
        leg2=LegInfo(
            service_id="1E40",
            origin="MAN",
            destination="LDS",
            sched_dep_min=l2_dep,
            sched_arr_min=l2_dep + 56,
        ),
        transfer_p90_min=transfer_p90,
    )


class EngineTests(unittest.TestCase):
    def test_timezone_epoch_minutes_across_midnight(self) -> None:
        arr = parse_hhmm("23:50")
        dep = parse_hhmm("00:10", after_epoch_min=arr)
        self.assertEqual(dep - arr, 20.0)
        self.assertEqual(fmt_min(dep), "00:10")

    def test_worked_example_watch(self) -> None:
        trip = _make_trip()
        record_delay_reading(trip, parse_hhmm("13:25"), 20.0)
        record_delay_reading(trip, parse_hhmm("13:35"), 20.0)

        res = evaluate_trip(trip, now_min=parse_hhmm("14:05"))
        self.assertEqual(res.age_min, 30.0)
        self.assertEqual(res.sigma_min, 11.0)
        self.assertEqual(res.eta_min, parse_hhmm("14:20"))
        self.assertEqual(res.margin_min, 8.0)
        self.assertAlmostEqual(res.p_miss, 0.2335, places=3)
        self.assertEqual(res.next_state, RiskState.WATCH)
        self.assertIsNotNone(res.alert)
        self.assertEqual(res.alert.kind, "ESCALATION")

    def test_ts_missing_gives_sigma_20_and_delay_missing_gives_15(self) -> None:
        trip = _make_trip(sched_arr="14:00", leg2_dep="14:30", transfer_p90=12.0)
        res = evaluate_trip(trip, now_min=parse_hhmm("13:45"))
        self.assertTrue(res.ts_missing)
        self.assertEqual(res.projected_delay_min, 0.0)
        self.assertEqual(res.sigma_min, 20.0)
        self.assertEqual(res.margin_min, 18.0)

        # Known timestamp, missing delay value -> sigma = 15
        trip.last_update_min = parse_hhmm("13:40")
        trip.last_delay = None
        res2 = evaluate_trip(trip, now_min=parse_hhmm("13:45"))
        self.assertFalse(res2.ts_missing)
        self.assertEqual(res2.sigma_min, 15.0)

    def test_early_missing_feed_two_hours_away_does_not_alert(self) -> None:
        trip = _make_trip(sched_arr="14:00", leg2_dep="14:20", transfer_p90=12.0)
        res = evaluate_trip(trip, now_min=parse_hhmm("12:10"))
        self.assertEqual(res.next_state, RiskState.SAFE)
        self.assertIsNone(res.alert)

    def test_leg2_cancelled_forces_at_risk_immediately(self) -> None:
        trip = _make_trip(sched_arr="14:00", leg2_dep="15:00", transfer_p90=12.0)
        trip.leg2.cancelled = True
        record_delay_reading(trip, parse_hhmm("13:30"), 0.0)

        res = evaluate_trip(trip, now_min=parse_hhmm("13:35"))
        self.assertEqual(res.p_miss, 1.0)
        self.assertEqual(res.next_state, RiskState.AT_RISK)
        self.assertIsNotNone(res.alert)
        self.assertEqual(res.alert.kind, "ESCALATION")

    def test_trend_extrapolation_caps_age_at_30_and_extra_at_15(self) -> None:
        trip = _make_trip()
        # Delay rises +0.3 min/min (10 -> 16 over 20m)
        record_delay_reading(trip, parse_hhmm("13:00"), 10.0)
        record_delay_reading(trip, parse_hhmm("13:20"), 16.0)

        # At 14:10, age=50m -> min(age, 30)=30 -> extra = 0.3 * 30 = 9.0 -> projected = 25.0
        res = evaluate_trip(trip, now_min=parse_hhmm("14:10"))
        self.assertAlmostEqual(res.trend_per_min, 0.3, places=3)
        self.assertAlmostEqual(res.projected_delay_min, 25.0, places=2)

        # Very steep trend: +1.5/min over 40m -> 1.5*30=45 capped at +15 -> 25+15=40
        trip_fast = _make_trip()
        record_delay_reading(trip_fast, parse_hhmm("13:10"), 10.0)
        record_delay_reading(trip_fast, parse_hhmm("13:20"), 25.0)
        res_fast = evaluate_trip(trip_fast, now_min=parse_hhmm("14:00"))
        self.assertEqual(res_fast.projected_delay_min, 40.0)

        # Improving delay (25 -> 15) floors trend at 0
        trip2 = _make_trip()
        record_delay_reading(trip2, parse_hhmm("13:10"), 25.0)
        record_delay_reading(trip2, parse_hhmm("13:20"), 15.0)
        res2 = evaluate_trip(trip2, now_min=parse_hhmm("13:30"))
        self.assertEqual(res2.trend_per_min, 0.0)
        self.assertEqual(res2.projected_delay_min, 15.0)

    def test_stale_urgency_override_requires_over_45m_and_under_30m(self) -> None:
        trip = _make_trip()
        record_delay_reading(trip, parse_hhmm("13:15"), 20.0)
        record_delay_reading(trip, parse_hhmm("13:25"), 20.0)

        # At 14:15: age = 50m (>45m stale), leg 2 in 25m (<30m) => WATCH escalates to AT_RISK
        res = evaluate_trip(trip, now_min=parse_hhmm("14:15"))
        self.assertTrue(res.escalated_by_urgency)
        self.assertEqual(res.raw_state, RiskState.WATCH)
        self.assertEqual(res.next_state, RiskState.AT_RISK)

    def test_hysteresis_requires_two_checks_below_040_and_010(self) -> None:
        trip = _make_trip()
        record_delay_reading(trip, parse_hhmm("13:40"), 32.0)
        r1 = evaluate_trip(trip, now_min=parse_hhmm("13:40"))
        self.assertEqual(r1.next_state, RiskState.AT_RISK)
        self.assertEqual(r1.alert.kind, "ESCALATION")

        # Margin = +1.0m, sigma = 2.0m => P(miss) = 1 - Phi(0.5) ~ 0.3085 (< 0.40)
        # Check 1: below_count = 1, stays AT_RISK
        record_delay_reading(trip, parse_hhmm("13:44"), 27.0)
        record_delay_reading(trip, parse_hhmm("13:45"), 27.0)
        r2 = evaluate_trip(trip, now_min=parse_hhmm("13:45"))
        self.assertEqual(r2.next_state, RiskState.AT_RISK)
        self.assertEqual(r2.below_count, 1)
        self.assertIsNone(r2.alert)

        # Check 2: below_count reaches 2 -> downgrades AT_RISK -> WATCH and fires one RECOVERED alert
        r3 = evaluate_trip(trip, now_min=parse_hhmm("13:46"))
        self.assertEqual(r3.next_state, RiskState.WATCH)
        self.assertEqual(r3.below_count, 0)
        self.assertIsNotNone(r3.alert)
        self.assertEqual(r3.alert.kind, "RECOVERED")

        # Next check still WATCH -> no duplicate recovery alert
        r4 = evaluate_trip(trip, now_min=parse_hhmm("13:47"))
        self.assertIsNone(r4.alert)

    def test_at_risk_further_slip_realerts_at_10_min(self) -> None:
        trip = _make_trip()
        record_delay_reading(trip, parse_hhmm("13:40"), 30.0)
        r1 = evaluate_trip(trip, now_min=parse_hhmm("13:40"))
        self.assertEqual(r1.next_state, RiskState.AT_RISK)

        # +6m slip -> no re-alert yet
        record_delay_reading(trip, parse_hhmm("13:42"), 36.0)
        record_delay_reading(trip, parse_hhmm("13:43"), 36.0)
        r2 = evaluate_trip(trip, now_min=parse_hhmm("13:43"))
        self.assertIsNone(r2.alert)

        # +12m slip since last alerted ETA (30 -> 42) -> SLIP alert fires
        record_delay_reading(trip, parse_hhmm("13:45"), 42.0)
        record_delay_reading(trip, parse_hhmm("13:46"), 42.0)
        r3 = evaluate_trip(trip, now_min=parse_hhmm("13:46"))
        self.assertIsNotNone(r3.alert)
        self.assertEqual(r3.alert.kind, "SLIP")

    def test_fallback_filtering_and_comfortable_vs_tight_labels(self) -> None:
        eta = parse_hhmm("14:20")
        transfer = 12.0
        sigma = 10.0
        # earliest = 14:20 + 12 + 10 = 14:42; comfortable requires > 14:52 (+1 sigma above earliest)
        candidates = [
            CandidateService("1E40", "MAN", "LDS", parse_hhmm("14:40"), parse_hhmm("15:36"), "14"),  # booked leg2
            CandidateService("1E41", "MAN", "LDS", parse_hhmm("14:41"), parse_hhmm("15:38"), "13"),  # too early
            CandidateService("1E45", "MAN", "LDS", parse_hhmm("14:45"), parse_hhmm("15:40"), "13"),  # tight (+3m above earliest)
            CandidateService("1E48", "MAN", "LDS", parse_hhmm("14:48"), parse_hhmm("15:44"), "14", cancelled=True),  # cancelled
            CandidateService("1E58", "MAN", "LDS", parse_hhmm("14:58"), parse_hhmm("15:55"), "14"),  # comfortable (+16m above earliest)
        ]

        options = find_fallback_services(candidates, eta, transfer, sigma, exclude_service_id="1E40")
        self.assertEqual([o.service_id for o in options], ["1E45", "1E58"])
        self.assertEqual(options[0].confidence, "tight")
        self.assertEqual(options[1].confidence, "comfortable")


if __name__ == "__main__":
    unittest.main()
