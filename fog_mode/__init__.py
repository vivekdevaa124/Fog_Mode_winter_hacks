"""Fog Mode: uncertainty-aware missed-connection alerting."""

from .fog_logic import (
    current_epoch_minutes,
    epoch_minutes_to_dt,
    evaluate_trip,
    find_fallback_services,
    fmt_min,
    parse_hhmm,
    record_delay_reading,
    to_epoch_minutes,
)
from .models import (
    AlertEvent,
    CandidateService,
    DelayReading,
    EvaluationResult,
    FallbackOption,
    LegInfo,
    RiskState,
    TripRecord,
)

__all__ = [
    "AlertEvent",
    "CandidateService",
    "DelayReading",
    "EvaluationResult",
    "FallbackOption",
    "LegInfo",
    "RiskState",
    "TripRecord",
    "current_epoch_minutes",
    "epoch_minutes_to_dt",
    "evaluate_trip",
    "find_fallback_services",
    "fmt_min",
    "parse_hhmm",
    "record_delay_reading",
    "to_epoch_minutes",
]
