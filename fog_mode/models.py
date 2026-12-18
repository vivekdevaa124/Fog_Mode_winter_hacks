"""Core domain models for Fog Mode (timezone-aware UTC epoch minutes)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class RiskState(str, Enum):
    SAFE = "SAFE"
    WATCH = "WATCH"
    AT_RISK = "AT_RISK"

    @property
    def severity(self) -> int:
        return {RiskState.SAFE: 0, RiskState.WATCH: 1, RiskState.AT_RISK: 2}[self]

    def escalate(self) -> "RiskState":
        if self == RiskState.SAFE:
            return RiskState.WATCH
        return RiskState.AT_RISK


@dataclass
class DelayReading:
    timestamp_min: float  # UTC epoch minutes
    delay_min: float


@dataclass
class LegInfo:
    service_id: str
    origin: str
    destination: str
    sched_dep_min: float  # UTC epoch minutes
    sched_arr_min: float  # UTC epoch minutes
    platform: str = ""
    delay_min: float = 0.0
    cancelled: bool = False


@dataclass
class CandidateService:
    service_id: str
    origin: str
    destination: str
    sched_dep_min: float  # UTC epoch minutes
    sched_arr_min: float  # UTC epoch minutes
    platform: str = ""
    delay_min: float = 0.0
    cancelled: bool = False

    @property
    def eff_dep_min(self) -> float:
        return self.sched_dep_min + self.delay_min


@dataclass
class FallbackOption:
    service_id: str
    origin: str
    destination: str
    dep_min: float
    arr_min: float
    platform: str
    slack_min: float
    z_score: float
    catch_prob: float
    confidence: str  # "comfortable" | "tight"


@dataclass
class TripRecord:
    trip_id: str
    label: str
    leg1: LegInfo
    leg2: LegInfo
    transfer_p90_min: float = 12.0
    subscriber_label: str = "commuter@sns"
    active: bool = True

    # Feed state (stored in DynamoDB)
    last_delay: Optional[float] = None
    last_update_min: Optional[float] = None
    prev_delay: Optional[float] = None
    prev_update_min: Optional[float] = None
    readings: list[DelayReading] = field(default_factory=list)

    # Alert & hysteresis state (stored in DynamoDB)
    last_alerted_state: Optional[RiskState] = None
    last_alerted_eta_min: Optional[float] = None
    current_state: RiskState = RiskState.SAFE
    below_count: int = 0
    last_p_miss: Optional[float] = None
    last_checked_min: Optional[float] = None

    @property
    def downgrade_streak(self) -> int:
        return self.below_count

    @downgrade_streak.setter
    def downgrade_streak(self, value: int) -> None:
        self.below_count = value


@dataclass
class AlertEvent:
    trip_id: str
    kind: str  # "ESCALATION" | "SLIP" | "RECOVERED"
    from_state: RiskState
    to_state: RiskState
    p_miss: float
    eta_min: float
    sigma_min: float
    margin_min: float
    message: str
    fallbacks: list[FallbackOption] = field(default_factory=list)
    timestamp_min: float = 0.0


@dataclass
class EvaluationResult:
    trip_id: str
    now_min: float
    delay_known: Optional[float]
    ts_missing: bool
    age_min: float
    trend_per_min: float
    projected_delay_min: float
    eta_min: float
    sigma_min: float
    transfer_p90_min: float
    leg2_dep_eff_min: float
    leg2_cancelled: bool
    margin_min: float
    p_miss: float
    raw_state: RiskState
    escalated_by_urgency: bool
    next_state: RiskState
    below_count: int
    fallbacks: list[FallbackOption]
    alert: Optional[AlertEvent] = None
    reason: str = ""

    @property
    def downgrade_streak(self) -> int:
        return self.below_count
