"""Steps 0-12 uncertainty connection risk engine (timezone-aware UTC epoch minutes)."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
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

# Timezone constants (default IST = UTC+05:30; anchor demo date keeps epoch-minute arithmetic clean)
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_REF_DATE_IST = date(2026, 12, 18)

# Model constants matching Steps 1-12
BASE_SIGMA_MIN = 2.0
SIGMA_GROWTH_PER_MIN = 0.3
MAX_SIGMA_MIN = 20.0
MISSING_DELAY_SIGMA_MIN = 15.0
MISSING_TS_SIGMA_MIN = 20.0

MAX_EXTRAPOLATE_AGE_MIN = 30.0
MAX_TREND_GROWTH_MIN = 15.0

WATCH_THRESHOLD = 0.15
AT_RISK_THRESHOLD = 0.50

# Step 9 hysteresis thresholds
AT_RISK_TO_WATCH_P = 0.40
WATCH_TO_SAFE_P = 0.10
HYSTERESIS_CHECKS_REQUIRED = 2

# Step 8 urgency thresholds
STALE_AGE_MIN = 45.0
URGENCY_WINDOW_MIN = 30.0
EARLY_NO_ALERT_WINDOW_MIN = 120.0
AT_RISK_SLIP_REALERT_MIN = 10.0


def to_epoch_minutes(dt: datetime) -> float:
    """Convert a timezone-aware datetime (or UTC naive) to UTC epoch minutes."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).timestamp() / 60.0


def epoch_minutes_to_dt(epoch_min: float, tz: timezone = IST) -> datetime:
    """Convert UTC epoch minutes to a timezone-aware datetime."""
    return datetime.fromtimestamp(float(epoch_min) * 60.0, tz=timezone.utc).astimezone(tz)


def fmt_min(epoch_min: float, tz: timezone = IST) -> str:
    """Format UTC epoch minutes as local HH:MM (default IST)."""
    return epoch_minutes_to_dt(epoch_min, tz=tz).strftime("%H:%M")


def parse_hhmm(
    value: str,
    ref_date: date = DEFAULT_REF_DATE_IST,
    tz: timezone = IST,
    after_epoch_min: Optional[float] = None,
) -> float:
    """Parse ISO-8601 datetime or 'HH:MM' in local tz into UTC epoch minutes.

    If `after_epoch_min` is given and 'HH:MM' falls earlier than it (e.g. 00:10
    after 23:50), it automatically rolls forward +24 hours across midnight.
    """
    raw = value.strip()
    if "T" in raw or "-" in raw:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return to_epoch_minutes(dt)

    parts = raw.split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM or ISO datetime, got {value!r}")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh < 48 and 0 <= mm < 60):
        raise ValueError(f"Time out of range: {value!r}")

    day_offset, hh_mod = divmod(hh, 24)
    dt = datetime(ref_date.year, ref_date.month, ref_date.day, hh_mod, mm, tzinfo=tz) + timedelta(
        days=day_offset
    )
    epoch_m = to_epoch_minutes(dt)
    if after_epoch_min is not None and epoch_m < after_epoch_min - 60.0:
        epoch_m += 24 * 60.0
    return epoch_m


def current_epoch_minutes() -> float:
    """Current UTC time in epoch minutes."""
    return to_epoch_minutes(datetime.now(timezone.utc))


def normal_cdf(z: float) -> float:
    """Standard normal CDF Phi(z)."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def miss_probability(margin_min: float, sigma_min: float) -> float:
    """Step 6: P(miss) = 1 - Phi(margin / sigma)."""
    if sigma_min <= 0:
        return 1.0 if margin_min < 0 else 0.0
    return 0.5 * math.erfc((margin_min / sigma_min) / math.sqrt(2.0))


def compute_trend(trip: TripRecord) -> float:
    """Step 2: Delay slope (min/min) over last 2-3 readings, floored at 0."""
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


def record_delay_reading(
    trip: TripRecord, timestamp_min: float, delay_min: Optional[float]
) -> None:
    """Append a (timestamp, delay) reading in epoch minutes (keep last 3)."""
    if delay_min is None:
        return

    if trip.last_delay is not None:
        trip.prev_delay = trip.last_delay
        trip.prev_update_min = trip.last_update_min

    trip.last_delay = float(delay_min)
    trip.last_update_min = float(timestamp_min)
    trip.readings.append(
        DelayReading(timestamp_min=float(timestamp_min), delay_min=float(delay_min))
    )
    if len(trip.readings) > 3:
        trip.readings = trip.readings[-3:]


def classify_raw_state(p_miss: float) -> RiskState:
    """Step 7: Convert P(miss) into SAFE / WATCH / AT_RISK."""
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
    """Step 11: Services departing >= earliest (eta + transfer + sigma), sorted by dep."""
    earliest = eta_min + transfer_p90_min + sigma_min
    options: list[FallbackOption] = []

    for svc in candidates:
        if svc.cancelled or svc.service_id == exclude_service_id:
            continue

        dep = svc.eff_dep_min
        if dep < earliest:
            continue

        slack = dep - (eta_min + transfer_p90_min)
        margin_above_earliest = dep - earliest
        z = slack / sigma_min if sigma_min > 0 else 5.0
        catch_prob = normal_cdf(z)
        confidence = "comfortable" if margin_above_earliest > sigma_min else "tight"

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
    prev_below_count: int,
    escalated_by_urgency: bool,
    leg2_cancelled: bool,
) -> tuple[RiskState, int]:
    """Step 9: Immediate escalation; downgrades require 2 checks clearly below threshold."""
    if leg2_cancelled:
        return RiskState.AT_RISK, 0

    if target_state.severity > prev_state.severity:
        return target_state, 0

    if target_state == prev_state:
        return prev_state, 0

    if escalated_by_urgency:
        return target_state, 0

    if prev_state == RiskState.AT_RISK:
        if p_miss < AT_RISK_TO_WATCH_P:
            count = prev_below_count + 1
            if count >= HYSTERESIS_CHECKS_REQUIRED:
                next_s = RiskState.SAFE if p_miss < WATCH_TO_SAFE_P else RiskState.WATCH
                return next_s, 0
            return RiskState.AT_RISK, count
        return RiskState.AT_RISK, 0

    if prev_state == RiskState.WATCH:
        if p_miss < WATCH_TO_SAFE_P:
            count = prev_below_count + 1
            if count >= HYSTERESIS_CHECKS_REQUIRED:
                return RiskState.SAFE, 0
            return RiskState.WATCH, count
        return RiskState.WATCH, 0

    return target_state, 0


def _build_alert_message(
    trip: TripRecord,
    kind: str,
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

    if trip.leg2.cancelled:
        header = f"Connecting train cancelled ({trip.leg2.service_id}): {trip.label}"
        body = f"Train 2 ({trip.leg2.service_id}) at {dep_str} is cancelled. Check backup trains below."
    elif kind == "RECOVERED":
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
            f"with a {trip.transfer_p90_min:.0f}m transfer leaves {margin_min:+.0f}m before Train 2 ({trip.leg2.service_id}) at {dep_str}."
        )
    else:
        header = f"Connection getting tight ({pct}% risk): {trip.label}"
        body = (
            f"Train 1 ({trip.leg1.service_id}) expected at {eta_str} (±{sigma_min:.0f}m range) "
            f"with a {trip.transfer_p90_min:.0f}m transfer leaves {margin_min:+.0f}m before Train 2 ({trip.leg2.service_id}) at {dep_str}."
        )

    if fallbacks and to_state != RiskState.SAFE:
        conf_labels = {"comfortable": "Plenty of time", "tight": "Tight connection"}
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
    """Execute Steps 1-12 for a trip at `now_min` (UTC epoch minutes)."""
    # Step 1: Data freshness
    delay_known = trip.last_delay
    ts_missing = trip.last_update_min is None
    delay_missing = delay_known is None
    age_min = 0.0 if ts_missing else max(0.0, now_min - float(trip.last_update_min))

    # Step 2: Trend
    trend = compute_trend(trip)

    # Step 3: Projected arrival (cap staleness extrapolation at 30m and +15m extra)
    if ts_missing or delay_missing:
        base_delay = 0.0
        extra = 0.0
    else:
        base_delay = float(delay_known)
        extra = min(MAX_TREND_GROWTH_MIN, trend * min(age_min, MAX_EXTRAPOLATE_AGE_MIN))
    projected_delay = base_delay + extra
    eta_min = trip.leg1.sched_arr_min + projected_delay

    # Step 4: Uncertainty (sigma)
    if ts_missing:
        sigma = MISSING_TS_SIGMA_MIN
    elif delay_missing:
        sigma = MISSING_DELAY_SIGMA_MIN
    else:
        sigma = min(MAX_SIGMA_MIN, BASE_SIGMA_MIN + SIGMA_GROWTH_PER_MIN * age_min)

    # Step 5: Margin
    transfer = trip.transfer_p90_min
    leg2_dep_eff = trip.leg2.sched_dep_min + trip.leg2.delay_min
    margin_min = leg2_dep_eff - (eta_min + transfer)

    # Step 6: Probability of missing
    if trip.leg2.cancelled:
        p_miss = 1.0
    else:
        p_miss = miss_probability(margin_min, sigma)

    # Step 7: Raw state
    raw_state = RiskState.AT_RISK if trip.leg2.cancelled else classify_raw_state(p_miss)

    # Step 8: Urgency override
    mins_to_leg2 = leg2_dep_eff - now_min
    is_stale = ts_missing or delay_missing or (age_min > STALE_AGE_MIN)

    # If > 2 hours out, staleness alone must not escalate or alert when fresh ETA would be SAFE
    fresh_p_miss = miss_probability(margin_min, BASE_SIGMA_MIN)
    stale_only_over_2h = (
        not trip.leg2.cancelled
        and is_stale
        and mins_to_leg2 > EARLY_NO_ALERT_WINDOW_MIN
        and classify_raw_state(fresh_p_miss) == RiskState.SAFE
    )

    escalated_by_urgency = False
    if trip.leg2.cancelled:
        target_state = RiskState.AT_RISK
    elif stale_only_over_2h:
        target_state = RiskState.SAFE
    elif is_stale and 0 <= mins_to_leg2 < URGENCY_WINDOW_MIN and raw_state != RiskState.AT_RISK:
        target_state = raw_state.escalate()
        escalated_by_urgency = True
    else:
        target_state = raw_state

    # Step 9: Hysteresis
    prev_state = trip.current_state
    next_state, next_below_count = _apply_hysteresis(
        prev_state=prev_state,
        target_state=target_state,
        p_miss=p_miss,
        prev_below_count=trip.below_count,
        escalated_by_urgency=escalated_by_urgency,
        leg2_cancelled=trip.leg2.cancelled,
    )

    # Step 11: Fallback services (surfaced in WATCH or AT_RISK)
    fallbacks = (
        find_fallback_services(
            candidates=candidates,
            eta_min=eta_min,
            transfer_p90_min=transfer,
            sigma_min=sigma,
            exclude_service_id=trip.leg2.service_id,
        )
        if next_state in (RiskState.WATCH, RiskState.AT_RISK)
        else []
    )

    # Step 10: Alert decision
    alert: Optional[AlertEvent] = None
    last_alerted = trip.last_alerted_state or RiskState.SAFE

    if not stale_only_over_2h:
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
            to_state=alert.to_state,
            p_miss=p_miss,
            eta_min=eta_min,
            sigma_min=sigma,
            margin_min=margin_min,
            fallbacks=fallbacks,
        )

    reason_parts = [f"P(miss)={p_miss:.1%}", f"sigma={sigma:.1f}m", f"margin={margin_min:+.1f}m"]
    if trip.leg2.cancelled:
        reason_parts.append("leg 2 cancelled")
    elif escalated_by_urgency:
        reason_parts.append("stale urgency override (<30m to leg 2)")
    if next_below_count > 0:
        reason_parts.append(f"hysteresis ({next_below_count}/{HYSTERESIS_CHECKS_REQUIRED})")

    # Step 12: Mutate state for DynamoDB storage
    if mutate_trip:
        trip.current_state = next_state
        trip.below_count = next_below_count
        trip.last_p_miss = round(p_miss, 4)
        trip.last_checked_min = now_min
        if alert is not None:
            trip.last_alerted_state = next_state
            trip.last_alerted_eta_min = eta_min
        elif next_state == RiskState.SAFE and last_alerted == RiskState.WATCH:
            trip.last_alerted_state = RiskState.SAFE
            trip.last_alerted_eta_min = eta_min

    return EvaluationResult(
        trip_id=trip.trip_id,
        now_min=now_min,
        delay_known=delay_known,
        ts_missing=ts_missing,
        age_min=round(age_min, 2),
        trend_per_min=round(trend, 3),
        projected_delay_min=round(projected_delay, 2),
        eta_min=round(eta_min, 2),
        sigma_min=round(sigma, 2),
        transfer_p90_min=transfer,
        leg2_dep_eff_min=leg2_dep_eff,
        leg2_cancelled=trip.leg2.cancelled,
        margin_min=round(margin_min, 2),
        p_miss=round(p_miss, 4),
        raw_state=raw_state,
        escalated_by_urgency=escalated_by_urgency,
        next_state=next_state,
        below_count=next_below_count,
        fallbacks=fallbacks,
        alert=alert,
        reason=", ".join(reason_parts),
    )
