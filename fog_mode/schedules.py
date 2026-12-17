"""Indian Railways sample schedules and winter-fog demo timeline."""

from __future__ import annotations

from .engine import parse_hhmm, record_delay_reading
from .models import CandidateService, LegInfo, TripRecord

TRANSFER_PRESETS = {
    "same_station": {
        "label": "Same station / foot overbridge (12 min)",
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
    # Seed initial +20m report at 13:25 so two steady readings give trend=0
    record_delay_reading(trip, parse_hhmm("13:25"), 20.0)
    return trip


# Scripted steps for the 3-minute hackathon demo: SAFE -> WATCH -> AT_RISK -> RECOVERED
DEMO_SCRIPT_STEPS = [
    {
        "title": "1. +20m delay, fresh NTES ping (SAFE)",
        "now": "13:35",
        "new_delay": 20.0,
        "note": "12003 Shatabdi reports +20m at 13:25 and 13:35 (trend 0). Expected NDLS arrival 14:20, ±2m range, +8m cushion before 12045 at 14:40 -> SAFE.",
    },
    {
        "title": "2. Fog corridor: NTES silent for 30m (WATCH)",
        "now": "14:05",
        "new_delay": None,
        "note": "No station ping since 13:35 (age 30m -> range ±11m). Same +8m cushion now gives 23.4% miss risk -> WATCH. SNS alert fires.",
    },
    {
        "title": "3. Still patchy at 14:15, 25m to Train 2 (AT_RISK)",
        "now": "14:15",
        "new_delay": None,
        "note": "Still no ping (age 40m -> ±14m) with 12045 leaving NDLS in 25m -> escalates to AT_RISK and surfaces 12925/12005/22455 backups (skipping cancelled 14095).",
    },
    {
        "title": "4. Train crosses Ghaziabad at +10m (RECOVERED)",
        "now": "14:22",
        "new_delay": 10.0,
        "note": "Fresh ping at 14:22: 12003 made up time to +10m (expected 14:10, ±2m, +18m cushion). Drops to SAFE and sends one 'recovered' alert.",
    },
]
