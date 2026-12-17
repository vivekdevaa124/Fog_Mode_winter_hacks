# Fog Mode

Missed-connection monitor for two-train journeys when live rail feeds go patchy.

Instead of stacking fixed buffers (which either cry wolf on minor delays or fail silently when feeds stall), Fog Mode models arrival uncertainty as a normal distribution whose spread grows continuously with feed staleness, then computes `P(miss)` against a high-percentile (p90) platform transfer time.

## How the model works

- **Projected ETA**: `projected_delay = last_delay + min(15, max(0, trend) * age)` using the slope of the last 2-3 delay readings.
- **Continuous uncertainty**: `sigma = min(20, 2 + 0.3 * age)` minutes (`sigma = 15` with a `0`m prior if no delay has been reported yet).
- **Transfer time**: uses `platform_change_p90` (12m same-station, 20m with luggage) rather than an average walk time.
- **Miss probability**: `margin = (leg2_sched_dep + leg2_delay) - (eta + transfer_p90)` and `P(miss) = 1 - Phi(margin / sigma)`.
- **States & urgency**:
  - `SAFE`: `P(miss) < 0.15`
  - `WATCH`: `0.15 <= P(miss) < 0.50`
  - `AT_RISK`: `P(miss) >= 0.50`
  - Stale urgency override: if the feed is stale (`age >= 25m` or missing) and leg 2 departs in `< 30m`, escalate one level.
- **Hysteresis & alerting**:
  - Alert on worsening (`SAFE -> WATCH -> AT_RISK`), on a further `>= 10m` slip while `AT_RISK`, and once with a `RECOVERED` message when `AT_RISK` drops back to `WATCH` or `SAFE`.
  - Downgrades require clearing a hysteresis band (`P < 0.10` for `WATCH -> SAFE`, `P < 0.40` for `AT_RISK -> WATCH`) or 2 consecutive checks below threshold.
- **Fallback trains**: non-cancelled departures with `dep >= eta + transfer_p90 + 1*sigma` (including earlier services if still catchable), ranked and labeled `comfortable`, `good`, or `tight`.

## Live Indian Railways API

Fog Mode supports live running status and train-between-station lookups via:

- **RailRadar API** (`https://api.railradar.in/v1/trains/{number}/live` — free non-commercial tier: 500 req/month): set `RAILRADAR_API_KEY` (or paste your `rg_...` key in the UI). Also supports `/v1/lookup/search/stations` and `/v1/lookup/search/trains`.
- **RapidAPI IRCTC1** (`https://irctc1.p.rapidapi.com/api/v1/liveTrainStatus`): optional fallback via `RAPIDAPI_KEY`.
- **All-India Stations & Trains Directory**: bundled compact index merging [datameet/railways](https://github.com/datameet/railways), [IamYVJ/Indian_Railway_Stations_JSON](https://github.com/IamYVJ/Indian_Railway_Stations_JSON), and [SyaamantakDas/IVB](https://github.com/SyaamantakDas/IVB) (**10,756 stations** and **5,373 trains**, including all 170 Vande Bharat Express trains with stop-by-stop schedules) for instant typeahead in **+ Track my trip**.
- **Smart Free-Tier Polling**: EventBridge/Lambda only calls the external live API within 3 hours of Leg 2 departure (`LIVE_POLL_WINDOW_MIN = 180`), keeping monthly usage well inside RailRadar's 500 free calls.

If no API key is set — or if the upstream NTES feed times out — the uncertainty model treats the connection as stale (`sigma` widens with age) instead of silently failing.

## AWS architecture (strictly 4 services)

Defined in [`template.yaml`](template.yaml) using **only** the 4 AWS services from the brief (no API Gateway, S3, or extra infrastructure):

- **Amazon EventBridge** (`rate(2 minutes)`): triggers the checker Lambda on a fixed schedule.
- **AWS Lambda** ([`lambdas/check_connections.py`](lambdas/check_connections.py) and [`lambdas/api_handler.py`](lambdas/api_handler.py)): runs the uncertainty engine and serves the web dashboard + JSON endpoints via a native **Lambda Function URL** with zero external Python runtime dependencies beyond `boto3`.
- **Amazon DynamoDB** (`fog-mode-trips`): stores trip legs, `last_alerted_state`, `last_alerted_eta`, `last_delay`, `last_update`, `prev_delay`, and `downgrade_streak`.
- **Amazon SNS** (`fog-mode-alerts`): delivers escalation, slip, and recovery alerts with reachable fallback services.

## Running locally

Requirements: Python 3.11+ only (zero third-party `pip install` needed).

Run the test suite:

```bash
python -m unittest discover -s tests -v
```

Run the terminal walkthrough (`SAFE -> WATCH -> AT_RISK -> RECOVERED`):

```bash
python demo_cli.py
```

Start the interactive web dashboard:

```bash
python local_server.py
```

Then open `http://127.0.0.1:5050` in your browser. You can step through the scripted patchy-feed scenario, advance the clock with no new train pings, or add your own two-leg trip.

## Deploying to AWS (SAM)

```bash
sam build
sam deploy --guided --parameter-overrides AlertEmail=you@example.com
```

Confirm the SNS subscription email that AWS sends after deploy, then open the `DashboardUrl` output (served directly by AWS Lambda Function URL) or invoke `fog-mode-checker` manually with a test payload:

```json
{
  "now": "14:05",
  "trip_id": "demo-man-lds"
}
```
