"""Uncertainty-based connection risk engine for Fog Mode."""

from __future__ import annotations

import math
from typing import Iterable, Optional

from .models import (
    AlertEvent,
    CandidateService,
    DelayReading,
    EvaluationResult,
    FallbackOption,
    RiskState,
    TripRecord,
)

# Model tuning constants
BASE_SIGMA_MIN = 2.0
SIGMA_GROWTH_PER_MIN = 0.3
MAX_SIGMA_MIN = 20.0
MISSING_DELAY_SIGMA_MIN = 15.0
MAX_TREND_GROWTH_MIN = 15.0

WATCH_THRESHOLD = 0.15
AT_RISK_THRESHOLD = 0.50

# Hysteresis thresholds (prevent state flapping around boundaries)
WATCH_TO_SAFE_P = 0.10
AT_RISK_TO_WATCH_P = 0.40
HYSTERESIS_STREAK_REQUIRED = 2

STALE_AGE_MIN = 25.0
URGENCY_WINDOW_MIN = 30.0
EARLY_NO_FEED_SUPPRESS_MIN = 120.0
AT_RISK_SLIP_REALERT_MIN = 10.0


def fmt_min(minutes: float) -> str:
    """Format minutes since 00:00 as HH:MM (wraps cleanly past midnight)."""
    total = int(round(minutes)) % (24 * 60)
    hh, mm = divmod(total, 60)
    return f"{hh:02d}:{mm:02d}"


def parse_hhmm(hhmm: str) -> float:
    """Parse 'HH:MM' into minutes since 00:00."""
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM time string, got {hhmm!r}")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh < 48 and 0 <= mm < 60):
        raise ValueError(f"Time out of range: {hhmm!r}")
    return float(hh * 60 + mm)


def normal_cdf(z: float) -> float:
    """Standard normal CDF via math.erf."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def miss_probability(margin_min: float, sigma_min: float) -> float:
    """Probability that actual arrival + transfer exceeds leg 2 departure."""
    if sigma_min <= 0:
        return 1.0 if margin_min < 0 else 0.0
    # 1 - Phi(margin / sigma) == 0.5 * erfc(z / sqrt(2)), accurate in tails
    z = margin_min / sigma_min
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def compute_trend(trip: TripRecord) -> float:
    """Compute delay growth rate (min/min) over the last 2-3 readings, floored at 0."""
    if len(trip.readings) >= 2:
        window = trip.readings[-3:]
        dt = window[-1].timestamp_min - window[0].timestamp_min
        if dt > 0:
            slope = (window[-1].delay_min - window[0].delay_min) / dt
            return max(0.0, slope)

    if (
        trip.last_delay is not None
        and trip.prev_delay is not None
        and trip.last_update_min is not None
        and trip.prev_update_min is not None
    ):
        dt = trip.last_update_min - trip.prev_update_min
        if dt > 0:
            slope = (trip.last_delay - trip.prev_delay) / dt
            return max(0.0, slope)

    return 0.0


def record_delay_reading(trip: TripRecord, timestamp_min: float, delay_min: Optional[float]) -> None:
    """Update trip feed history with a new reading (or leave stale if None)."""
    if delay_min is None:
        return

    if trip.last_delay is not None:
        trip.prev_delay = trip.last_delay
        trip.prev_update_min = trip.last_update_min

    trip.last_delay = float(delay_min)
    trip.last_update_min = float(timestamp_min)
    trip.readings.append(DelayReading(timestamp_min=float(timestamp_min), delay_min=float(delay_min)))
    if len(trip.readings) > 5:
        trip.readings = trip.readings[-5:]


def classify_raw_state(p_miss: float) -> RiskState:
    if p_miss >= AT_RISK_THRESHOLD:
        return RiskState.AT_RISK
    if p_miss >= WATCH_THRESHOLD:
        return RiskState.WATCH
    return RiskState.SAFE


def find_fallback_services(
    candidates: Iterable[CandidateService],
    eta_min: float,
    transfer_p90_min: float,
    sigma_min: float,
    exclude_service_id: str,
    limit: int = 3,
) -> list[FallbackOption]:
    """Return top reachable non-cancelled alternatives departing >= ETA + transfer + 1*sigma."""
    min_dep = eta_min + transfer_p90_min + sigma_min
    options: list[FallbackOption] = []

    for svc in candidates:
        if svc.cancelled:
            continue
        if svc.service_id == exclude_service_id:
            continue

        dep = svc.eff_dep_min
        if dep < min_dep:
            continue

        slack = dep - (eta_min + transfer_p90_min)
        z = slack / sigma_min if sigma_min > 0 else 5.0
        catch_prob = normal_cdf(z)

        if z >= 2.0:
            confidence = "comfortable"
        elif z >= 1.3:
            confidence = "good"
        else:
            confidence = "tight"

        options.append(
            FallbackOption(
                service_id=svc.service_id,
                origin=svc.origin,
                destination=svc.destination,
                dep_min=dep,
                arr_min=svc.sched_arr_min + svc.delay_min,
                platform=svc.platform,
                slack_min=round(slack, 1),
                z_score=round(z, 2),
                catch_prob=round(catch_prob, 3),
                confidence=confidence,
            )
        )

    options.sort(key=lambda opt: opt.dep_min)
    return options[:limit]


def _apply_hysteresis(
    prev_state: RiskState,
    target_state: RiskState,
    p_miss: float,
    prev_streak: int,
    escalated_by_urgency: bool,
) -> tuple[RiskState, int]:
    """Prevent flapping when P(miss) hovers near state boundaries."""
    if target_state.severity > prev_state.severity:
        return target_state, 0

    if target_state == prev_state:
        return prev_state, 0

    # If urgency escalation bumped the target state, don't drop below it.
    if escalated_by_urgency:
        return target_state, 0

    streak = prev_streak + 1

    if prev_state == RiskState.AT_RISK:
        if p_miss < WATCH_TO_SAFE_P:
            return RiskState.SAFE, 0
        if p_miss < AT_RISK_TO_WATCH_P or streak >= HYSTERESIS_STREAK_REQUIRED:
            next_s = RiskState.SAFE if (target_state == RiskState.SAFE and streak >= HYSTERESIS_STREAK_REQUIRED) else RiskState.WATCH
            return next_s, 0
        return RiskState.AT_RISK, streak

    if prev_state == RiskState.WATCH:
        if p_miss < WATCH_TO_SAFE_P or streak >= HYSTERESIS_STREAK_REQUIRED:
            return RiskState.SAFE, 0
        return RiskState.WATCH, streak

    return target_state, 0


def _build_alert_message(
    trip: TripRecord,
    kind: str,
    from_state: RiskState,
    to_state: RiskState,
    p_miss: float,
    eta_min: float,
    sigma_min: float,
    margin_min: float,
    fallbacks: list[FallbackOption],
) -> str:
    pct = round(p_miss * 100)
    eta_str = fmt_min(eta_min)
    dep_str = fmt_min(trip.leg2.sched_dep_min + trip.leg2.delay_min)
    conf_labels = {
        "comfortable": "Plenty of time",
        "good": "Likely catchable",
        "tight": "Tight connection",
    }

    if kind == "RECOVERED":
        header = f"Good news — back on track: {trip.label}"
        body = (
            f"Your connection looks catchable again. Train 1 is expected at {eta_str} "
            f"(±{sigma_min:.0f}m range) before Train 2 leaves at {dep_str} ({100 - pct}% chance)."
        )
    elif kind == "SLIP":
        header = f"Further delay warning: {trip.label}"
        body = (
            f"Train 1 ({trip.leg1.service_id}) slipped again -> expected {eta_str} "
            f"(±{sigma_min:.0f}m range), leaving {margin_min:+.0f}m cushion before {dep_str} ({pct}% miss risk)."
        )
    elif to_state == RiskState.AT_RISK:
        header = f"Likely to miss connection ({pct}% risk): {trip.label}"
        body = (
            f"Train 1 ({trip.leg1.service_id}) expected at {eta_str} (±{sigma_min:.0f}m range) "
            f"with a {trip.transfer_p90_min:.0f}m walk leaves {margin_min:+.0f}m before Train 2 ({trip.leg2.service_id}) at {dep_str}."
        )
    else:
        header = f"Connection getting tight ({pct}% risk): {trip.label}"
        body = (
            f"Train 1 ({trip.leg1.service_id}) expected at {eta_str} (±{sigma_min:.0f}m range) "
            f"with a {trip.transfer_p90_min:.0f}m walk leaves {margin_min:+.0f}m before Train 2 ({trip.leg2.service_id}) at {dep_str}."
        )

    if fallbacks and to_state != RiskState.SAFE:
        fb_lines = [
            f"  - {fb.service_id} at {fmt_min(fb.dep_min)} "
            f"(Platform {fb.platform or '?'} — {conf_labels.get(fb.confidence, fb.confidence)}, {round(fb.catch_prob * 100)}% chance)"
            for fb in fallbacks
        ]
        return f"{header}\n{body}\nBackup trains you can catch:\n" + "\n".join(fb_lines)

    return f"{header}\n{body}"


def evaluate_trip(
    trip: TripRecord,
    now_min: float,
    candidates: Iterable[CandidateService] = (),
    mutate_trip: bool = True,
) -> EvaluationResult:
    """Run one check cycle for a trip and return the state, fallbacks, and any alert."""
    delay_known = trip.last_delay
    if delay_known is not None and trip.last_update_min is not None:
        age_min = max(0.0, now_min - trip.last_update_min)
    else:
        age_min = 0.0

    trend = compute_trend(trip)

    if delay_known is None:
        projected_delay = 0.0
        sigma = MISSING_DELAY_SIGMA_MIN
    else:
        # Cap trend extrapolation at +15m so stale feeds don't blow up linearly.
        trend_extra = min(MAX_TREND_GROWTH_MIN, trend * age_min)
        projected_delay = delay_known + trend_extra
        sigma = min(MAX_SIGMA_MIN, BASE_SIGMA_MIN + SIGMA_GROWTH_PER_MIN * age_min)

    eta_min = trip.leg1.sched_arr_min + projected_delay
    transfer = trip.transfer_p90_min
    leg2_dep_eff = trip.leg2.sched_dep_min + trip.leg2.delay_min
    margin_min = leg2_dep_eff - (eta_min + transfer)
    p_miss = miss_probability(margin_min, sigma)

    raw_state = classify_raw_state(p_miss)
    time_to_leg2 = leg2_dep_eff - now_min
    is_stale = delay_known is None or age_min >= STALE_AGE_MIN

    escalated_by_urgency = False
    target_state = raw_state
    if is_stale and 0 <= time_to_leg2 < URGENCY_WINDOW_MIN and raw_state != RiskState.AT_RISK:
        target_state = raw_state.escalate()
        escalated_by_urgency = True

    prev_state = trip.current_state
    next_state, next_streak = _apply_hysteresis(
        prev_state=prev_state,
        target_state=target_state,
        p_miss=p_miss,
        prev_streak=trip.downgrade_streak,
        escalated_by_urgency=escalated_by_urgency,
    )

    fallbacks = find_fallback_services(
        candidates=candidates,
        eta_min=eta_min,
        transfer_p90_min=transfer,
        sigma_min=sigma,
        exclude_service_id=trip.leg2.service_id,
    )

    alert: Optional[AlertEvent] = None
    last_alerted = trip.last_alerted_state or RiskState.SAFE
    suppress_early_missing = delay_known is None and time_to_leg2 > EARLY_NO_FEED_SUPPRESS_MIN

    if not suppress_early_missing:
        if next_state.severity > last_alerted.severity:
            alert = AlertEvent(
                trip_id=trip.trip_id,
                kind="ESCALATION",
                from_state=last_alerted,
                to_state=next_state,
                p_miss=p_miss,
                eta_min=eta_min,
                sigma_min=sigma,
                margin_min=margin_min,
                message="",
                fallbacks=fallbacks,
                timestamp_min=now_min,
            )
        elif (
            next_state == RiskState.AT_RISK
            and last_alerted == RiskState.AT_RISK
            and trip.last_alerted_eta_min is not None
            and (eta_min - trip.last_alerted_eta_min) >= AT_RISK_SLIP_REALERT_MIN
        ):
            alert = AlertEvent(
                trip_id=trip.trip_id,
                kind="SLIP",
                from_state=RiskState.AT_RISK,
                to_state=RiskState.AT_RISK,
                p_miss=p_miss,
                eta_min=eta_min,
                sigma_min=sigma,
                margin_min=margin_min,
                message="",
                fallbacks=fallbacks,
                timestamp_min=now_min,
            )
        elif last_alerted == RiskState.AT_RISK and next_state in (RiskState.WATCH, RiskState.SAFE):
            alert = AlertEvent(
                trip_id=trip.trip_id,
                kind="RECOVERED",
                from_state=RiskState.AT_RISK,
                to_state=next_state,
                p_miss=p_miss,
                eta_min=eta_min,
                sigma_min=sigma,
                margin_min=margin_min,
                message="",
                fallbacks=fallbacks,
                timestamp_min=now_min,
            )

    if alert is not None:
        alert.message = _build_alert_message(
            trip=trip,
            kind=alert.kind,
            from_state=alert.from_state,
            to_state=alert.to_state,
            p_miss=p_miss,
            eta_min=eta_min,
            sigma_min=sigma,
            margin_min=margin_min,
            fallbacks=fallbacks,
        )

    reason_parts = [f"P(miss)={p_miss:.1%}", f"sigma={sigma:.1f}m", f"margin={margin_min:+.1f}m"]
    if escalated_by_urgency:
        reason_parts.append(f"stale urgency override (<{URGENCY_WINDOW_MIN:.0f}m to leg 2)")
    if next_streak > 0:
        reason_parts.append(f"hysteresis hold ({next_streak}/{HYSTERESIS_STREAK_REQUIRED})")

    if mutate_trip:
        trip.current_state = next_state
        trip.downgrade_streak = next_streak
        trip.last_p_miss = round(p_miss, 4)
        trip.last_checked_min = now_min
        if alert is not None:
            trip.last_alerted_state = next_state
            trip.last_alerted_eta_min = eta_min
        elif next_state == RiskState.SAFE and last_alerted == RiskState.WATCH:
            # Quietly clear WATCH -> SAFE without sending a recovery ping.
            trip.last_alerted_state = RiskState.SAFE
            trip.last_alerted_eta_min = eta_min

    return EvaluationResult(
        trip_id=trip.trip_id,
        now_min=now_min,
        delay_known=delay_known,
        age_min=round(age_min, 2),
        trend_per_min=round(trend, 3),
        projected_delay_min=round(projected_delay, 2),
        eta_min=round(eta_min, 2),
        sigma_min=round(sigma, 2),
        transfer_p90_min=transfer,
        leg2_dep_eff_min=leg2_dep_eff,
        margin_min=round(margin_min, 2),
        p_miss=round(p_miss, 4),
        raw_state=raw_state,
        escalated_by_urgency=escalated_by_urgency,
        next_state=next_state,
        downgrade_streak=next_streak,
        fallbacks=fallbacks,
        alert=alert,
        reason=", ".join(reason_parts),
    )
