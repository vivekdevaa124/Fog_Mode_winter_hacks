# Fog Mode

Missed-connection monitor for two-train journeys when live rail feeds go patchy.

Instead of stacking fixed buffers (which either cry wolf on minor delays or fail silently when feeds stall), Fog Mode models arrival uncertainty as a normal distribution whose spread grows continuously with feed staleness, then computes `P(miss)` against a high-percentile (p90) platform transfer time.

## How the model works (Steps 0–12)

Implemented in [`fog_mode/fog_logic.py`](fog_mode/fog_logic.py) using **timezone-aware UTC epoch minutes** so midnight crossings (`23:50 -> 00:10`) are exact:

- **Step 1 (Freshness)**: `age = now - last_update` (flags `ts_missing` when no timestamp exists).
- **Step 2 (Trend)**: slope `(delay_last - delay_first) / (t_last - t_first)` over the last 2–3 readings, floored at `0`.
- **Step 3 (Projected ETA)**: `extra = min(15, trend * min(age, 30))`, `eta = leg1_sched_arr + last_delay + extra`.
- **Step 4 (Uncertainty)**: `sigma = min(20, 2 + 0.3 * age)` (`15` if delay missing, `20` if timestamp missing).
- **Step 5 (Margin)**: `margin = (leg2_sched_dep + leg2_delay) - (eta + transfer_p90)` (`transfer_p90`: `5`m same platform, `12`m platform change, `20`m+ with luggage).
- **Step 6–7 (Miss Probability & State)**: `P(miss) = 1 - Phi(margin / sigma)` (or `1.0` if `leg2_cancelled`), mapping to `SAFE` (`<15%`), `WATCH` (`15–50%`), `AT_RISK` (`>=50%`).
- **Step 8 (Urgency override)**: if stale (`age > 45m` or missing) and Leg 2 departs in `< 30m`, escalate one level; if `> 2h` away, don't alert on staleness alone.
- **Step 9–10 (Hysteresis & Alerts)**: downgrades require `P < 0.40` (`AT_RISK -> WATCH`) or `P < 0.10` (`WATCH -> SAFE`) for `below_count = 2` consecutive checks; alerts fire on worsening, `>= 10m` slip while `AT_RISK`, or once on `RECOVERED` from `AT_RISK`.
- **Step 11–12 (Fallbacks & DynamoDB)**: surfaces top 2–3 non-cancelled departures `>= eta + transfer_p90 + sigma` labeled `comfortable` (`> 1*sigma` above earliest) or `tight`, and persists `current_state`, `below_count`, `last_alerted_state`, `last_alerted_eta`, `last_delay`, `last_update`, and `prev_delay` in DynamoDB.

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
