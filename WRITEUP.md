# Fog Mode — Hackathon Writeup

## The Problem

Connecting between two Indian Railways trains — especially during North India winter fog — is stressful when the first train is delayed and NTES live running updates go quiet for 30–60 minutes between stations. Naive connection trackers either use a fixed buffer (e.g. "always add 10 minutes"), which panics passengers over minor delays when updates are fresh, or trust stale ETAs blindly until it is already too late to book an alternative.

## What We Built

**Fog Mode** models arrival uncertainty explicitly rather than guessing fixed buffers:

1. **Continuous uncertainty growth**: `sigma = min(20, 2 + 0.3 * age)` widens as minutes pass without a fresh train ping, and extrapolates worsening delay trends (`max(0, trend) * age`, capped at `+15m`).
2. **Probability-based states**: compares `ETA + transfer_p90` against Leg 2's departure to compute `P(miss) = 1 - Phi(margin / sigma)`, mapping into `SAFE` (`<15%`), `WATCH` (`15–50%`), and `AT_RISK` (`>=50%`), plus an urgency bump when data is stale within 30 minutes of Leg 2.
3. **Anti-flap alerting**: stores prior state and recent delay readings so downgrades require hysteresis (`P < 0.10` or 2 consecutive checks), further slips while `AT_RISK` re-alert at `>= 10m`, and recovery from `AT_RISK` sends one clear "recovered" message.
4. **Reachable fallback trains**: filters out cancelled services and anything departing before `ETA + transfer_p90 + 1*sigma`, returning the top 2–3 catchable alternatives tagged `comfortable`, `good`, or `tight`.

A local web dashboard (`local_server.py`) visualizes the arrival normal curve against the Leg 2 cutoff, the persisted DynamoDB fields, fallback options, and published SNS messages so the patchy-feed behavior is easy to inspect.

## Where AWS Fits

Everything runs strictly on the four serverless AWS Free Tier services in `template.yaml` (zero API Gateway or extra servers):

- **Amazon EventBridge** runs `fog-mode-checker` every 2 minutes.
- **AWS Lambda** runs the pure-Python uncertainty engine (`lambdas/check_connections.py`) and serves both the dashboard UI and JSON endpoints via a native **Lambda Function URL** (`lambdas/api_handler.py`).
- **Amazon DynamoDB** (`fog-mode-trips`) persists `last_alerted_state`, `last_alerted_eta`, `last_delay`, `last_update`, `prev_delay`, and `downgrade_streak`.
- **Amazon SNS** (`fog-mode-alerts`) sends SMS/email notifications when risk state changes or slips.

## AI Tools & Open Data Credits

- **DataMeet Railways** (`github.com/datameet/railways`), **IamYVJ/Indian_Railway_Stations_JSON**, and **SyaamantakDas/IVB**: open datasets powering the 10,756-station and 5,373-train (including Vande Bharat Express) autocomplete index.
- Built with assistance from Antigravity / Gemini for scaffolding the SAM template, frontend chart SVG, and unit test coverage.
