"""Fog Mode: uncertainty-aware missed-connection alerting."""

from .engine import evaluate_trip, find_fallback_services, fmt_min, parse_hhmm, record_delay_reading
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
    "evaluate_trip",
    "find_fallback_services",
    "fmt_min",
    "parse_hhmm",
    "record_delay_reading",
]
