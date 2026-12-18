"""Indian Railways sample schedules and winter-fog demo timeline (UTC epoch minutes)."""

from __future__ import annotations

from .fog_logic import parse_hhmm, record_delay_reading
from .models import CandidateService, LegInfo, TripRecord

TRANSFER_PRESETS = {
    "same_platform": {
        "label": "Same platform (5 min)",
        "p90_min": 5.0,
    },
    "same_station": {
        "label": "Platform change / foot overbridge (12 min)",
        "p90_min": 12.0,
    },
    "luggage": {
        "label": "Large junction with luggage, e.g. NDLS/HWH (20 min)",
        "p90_min": 20.0,
    },
    "cross_terminal": {
        "label": "Nearby terminal, e.g. NDLS <-> ANVT / CSMT <-> LTT (35 min)",
        "p90_min": 35.0,
    },
}


def sample_fallback_board() -> list[CandidateService]:
    """Afternoon departures from New Delhi (NDLS) toward Chandigarh (CDG)."""
    return [
        CandidateService(
            service_id="12057",  # NDLS - UHL Jan Shatabdi
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("14:36"),
            sched_arr_min=parse_hhmm("18:05"),
            platform="8",
            delay_min=0.0,
            cancelled=False,
        ),
        CandidateService(
            service_id="12045",  # Booked Train 2: NDLS - CDG Shatabdi
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("14:40"),
            sched_arr_min=parse_hhmm("18:00"),
            platform="3",
            delay_min=0.0,
            cancelled=False,
        ),
        CandidateService(
            service_id="14095",  # Cancelled due to dense fog
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("14:48"),
            sched_arr_min=parse_hhmm("19:10"),
            platform="9",
            delay_min=0.0,
            cancelled=True,
        ),
        CandidateService(
            service_id="12925",  # Paschim Express
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("14:55"),
            sched_arr_min=parse_hhmm("18:45"),
            platform="6",
            delay_min=0.0,
            cancelled=False,
        ),
        CandidateService(
            service_id="12005",  # NDLS - KLK Shatabdi
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("15:10"),
            sched_arr_min=parse_hhmm("18:30"),
            platform="1",
            delay_min=0.0,
            cancelled=False,
        ),
        CandidateService(
            service_id="22455",  # SNSI - KLK Superfast
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("15:25"),
            sched_arr_min=parse_hhmm("19:02"),
            platform="5",
            delay_min=0.0,
            cancelled=False,
        ),
    ]


def build_demo_trip() -> TripRecord:
    """Create the default Indian Railways winter-fog connection (CNB -> NDLS -> CDG)."""
    trip = TripRecord(
        trip_id="demo-cnb-ndls-cdg",
        label="Kanpur (CNB) -> New Delhi (NDLS) -> Chandigarh (CDG)",
        leg1=LegInfo(
            service_id="12003",
            origin="CNB",
            destination="NDLS",
            sched_dep_min=parse_hhmm("09:05"),
            sched_arr_min=parse_hhmm("14:00"),
            platform="1",
        ),
        leg2=LegInfo(
            service_id="12045",
            origin="NDLS",
            destination="CDG",
            sched_dep_min=parse_hhmm("14:40"),
            sched_arr_min=parse_hhmm("18:00"),
            platform="3",
        ),
        transfer_p90_min=12.0,
        subscriber_label="commuter-sms@sns",
        active=True,
    )
    # Initial +20m reading at 13:15 so two steady readings by 13:25 give trend=0
    record_delay_reading(trip, parse_hhmm("13:15"), 20.0)
    return trip


# Scripted 4-step demo: SAFE -> WATCH -> AT_RISK -> RECOVERED
# Step 2 (14:05): age 40m -> sigma 14.0m -> P(miss)=28.4% -> WATCH.
# Step 3 (14:15): age 50m (>45m stale) & leg 2 in 25m (<30m) -> urgency override -> AT_RISK.
# Step 4 (14:22 & 14:24): two consecutive +10m checks clear 2-check hysteresis -> RECOVERED.
DEMO_SCRIPT_STEPS = [
    {
        "title": "1. +20m delay, fresh NTES ping (SAFE)",
        "now": "13:25",
        "new_delay": 20.0,
        "note": "12003 Shatabdi reports +20m at 13:15 & 13:25 (trend 0). Expected NDLS arrival 14:20, sigma 2.0m, +8m cushion -> SAFE.",
    },
    {
        "title": "2. Fog corridor: NTES silent for 40m (WATCH)",
        "now": "14:05",
        "new_delay": None,
        "note": "No station ping since 13:25 (age 40m -> sigma 14.0m). Same +8m cushion gives 28.4% miss risk -> WATCH. SNS alert fires.",
    },
    {
        "title": "3. Still silent at 14:15 (>45m stale, <30m left -> AT_RISK)",
        "now": "14:15",
        "new_delay": None,
        "note": "Feed 50m stale (>45m) with 12045 leaving NDLS in 25m -> urgency override escalates to AT_RISK and shows reachable backups.",
    },
    {
        "title": "4. Crosses Ghaziabad at +10m, 2 checks confirm (RECOVERED)",
        "now": "14:22",
        "new_delay": 10.0,
        "confirm_now": "14:24",
        "confirm_delay": 10.0,
        "note": "Two consecutive +10m pings at 14:22 & 14:24 clear 2-check hysteresis (below_count=2) -> drops to SAFE with one 'recovered' alert.",
    },
]
