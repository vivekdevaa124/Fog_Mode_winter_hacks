"""Unit tests for the uncertainty model, hysteresis, and fallback filtering."""

import unittest

from fog_mode.engine import evaluate_trip, parse_hhmm, record_delay_reading
from fog_mode.models import CandidateService, LegInfo, RiskState, TripRecord


def _make_trip(
    sched_arr: str = "14:00",
    leg2_dep: str = "14:40",
    transfer_p90: float = 12.0,
) -> TripRecord:
    return TripRecord(
        trip_id="t1",
        label="CRE -> MAN -> LDS",
        leg1=LegInfo(
            service_id="1W24",
            origin="CRE",
            destination="MAN",
            sched_dep_min=parse_hhmm("13:18"),
            sched_arr_min=parse_hhmm(sched_arr),
        ),
        leg2=LegInfo(
            service_id="1E40",
            origin="MAN",
            destination="LDS",
            sched_dep_min=parse_hhmm(leg2_dep),
            sched_arr_min=parse_hhmm("15:36"),
        ),
        transfer_p90_min=transfer_p90,
    )


class EngineTests(unittest.TestCase):
    def test_worked_example_watch(self) -> None:
        # Scheduled arr 14:00, delay 20, age 30, trend 0, transfer 12, leg2 14:40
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

    def test_missing_delay_uses_prior_zero_and_sigma_15(self) -> None:
        trip = _make_trip(sched_arr="14:00", leg2_dep="14:30", transfer_p90=12.0)
        res = evaluate_trip(trip, now_min=parse_hhmm("13:45"))
        self.assertIsNone(res.delay_known)
        self.assertEqual(res.projected_delay_min, 0.0)
        self.assertEqual(res.sigma_min, 15.0)
        self.assertEqual(res.margin_min, 18.0)

    def test_early_missing_feed_two_hours_away_does_not_alert(self) -> None:
        trip = _make_trip(sched_arr="14:00", leg2_dep="14:20", transfer_p90=12.0)
        # 2h10m before leg 2, with no feed data yet
        res = evaluate_trip(trip, now_min=parse_hhmm("12:10"))
        self.assertIsNone(res.alert)

    def test_trend_extrapolation_is_capped_and_floored(self) -> None:
        trip = _make_trip()
        # Delay jumps from 10 to 25 over 10 min => +1.5 min/min
        record_delay_reading(trip, parse_hhmm("13:10"), 10.0)
        record_delay_reading(trip, parse_hhmm("13:20"), 25.0)

        # 20 min later => 1.5 * 20 = 30, capped at +15 => projected delay = 40
        res = evaluate_trip(trip, now_min=parse_hhmm("13:40"))
        self.assertEqual(res.trend_per_min, 1.5)
        self.assertEqual(res.projected_delay_min, 40.0)

        # Improving delay (25 -> 15) floors trend at 0
        trip2 = _make_trip()
        record_delay_reading(trip2, parse_hhmm("13:10"), 25.0)
        record_delay_reading(trip2, parse_hhmm("13:20"), 15.0)
        res2 = evaluate_trip(trip2, now_min=parse_hhmm("13:30"))
        self.assertEqual(res2.trend_per_min, 0.0)
        self.assertEqual(res2.projected_delay_min, 15.0)

    def test_stale_urgency_override_under_30_minutes(self) -> None:
        trip = _make_trip()
        record_delay_reading(trip, parse_hhmm("13:25"), 20.0)
        record_delay_reading(trip, parse_hhmm("13:35"), 20.0)

        # At 14:15: age = 40m (stale), leg 2 in 25m (< 30m) => WATCH escalates to AT_RISK
        res = evaluate_trip(trip, now_min=parse_hhmm("14:15"))
        self.assertTrue(res.escalated_by_urgency)
        self.assertEqual(res.raw_state, RiskState.WATCH)
        self.assertEqual(res.next_state, RiskState.AT_RISK)

    def test_hysteresis_and_single_recovery_alert(self) -> None:
        trip = _make_trip()
        record_delay_reading(trip, parse_hhmm("13:40"), 32.0)
        r1 = evaluate_trip(trip, now_min=parse_hhmm("13:40"))
        self.assertEqual(r1.next_state, RiskState.AT_RISK)
        self.assertEqual(r1.alert.kind, "ESCALATION")

        # Margin slightly positive -> P(miss) drops below 0.50 but stays above 0.40 (hold 1st check)
        # With sigma=2, margin=0.2 gives z=0.1 => P(miss) ~ 0.46
        record_delay_reading(trip, parse_hhmm("13:45"), 27.8)
        record_delay_reading(trip, parse_hhmm("13:46"), 27.8)
        r2 = evaluate_trip(trip, now_min=parse_hhmm("13:46"))
        self.assertEqual(r2.next_state, RiskState.AT_RISK)
        self.assertEqual(r2.downgrade_streak, 1)
        self.assertIsNone(r2.alert)

        # Second consecutive check below 0.50 allows downgrade to WATCH and fires one RECOVERED alert
        r3 = evaluate_trip(trip, now_min=parse_hhmm("13:47"))
        self.assertEqual(r3.next_state, RiskState.WATCH)
        self.assertIsNotNone(r3.alert)
        self.assertEqual(r3.alert.kind, "RECOVERED")

        # Next check still WATCH -> no duplicate recovery alert
        r4 = evaluate_trip(trip, now_min=parse_hhmm("13:48"))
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

    def test_fallback_filtering_excludes_cancelled_and_includes_earlier_catchable(self) -> None:
        trip = _make_trip(sched_arr="14:00", leg2_dep="15:00", transfer_p90=12.0)
        record_delay_reading(trip, parse_hhmm("13:50"), 10.0)
        record_delay_reading(trip, parse_hhmm("13:55"), 10.0)
        # At 13:55: ETA=14:10, sigma=2, transfer=12 => 1*sigma cutoff = 14:24

        candidates = [
            CandidateService("1E20", "MAN", "LDS", parse_hhmm("14:20"), parse_hhmm("15:15"), "13"),  # too tight
            CandidateService("1E26", "MAN", "LDS", parse_hhmm("14:26"), parse_hhmm("15:20"), "13"),  # earlier than leg2 & reachable!
            CandidateService("1E28", "MAN", "LDS", parse_hhmm("14:28"), parse_hhmm("15:22"), "14", cancelled=True),  # cancelled
            CandidateService("1E40", "MAN", "LDS", parse_hhmm("15:00"), parse_hhmm("15:55"), "14"),  # booked leg2 (same id)
            CandidateService("1E50", "MAN", "LDS", parse_hhmm("15:05"), parse_hhmm("16:00"), "14"),  # comfortable
        ]
        # Give booked leg2 the matching id
        trip.leg2.service_id = "1E40"

        res = evaluate_trip(trip, now_min=parse_hhmm("13:55"), candidates=candidates)
        ids = [fb.service_id for fb in res.fallbacks]
        self.assertEqual(ids, ["1E26", "1E50"])
        self.assertEqual(res.fallbacks[0].confidence, "comfortable")


if __name__ == "__main__":
    unittest.main()
