"""Terminal demo showing SAFE -> WATCH -> AT_RISK -> RECOVERED via Lambda handler."""

from __future__ import annotations

from fog_mode.fog_logic import parse_hhmm
from fog_mode.notifier import LocalLogNotifier
from fog_mode.schedules import DEMO_SCRIPT_STEPS, build_demo_trip
from fog_mode.store import LocalJsonStore
from lambdas.check_connections import run_check_cycle


def _print_step(title: str, note: str, res: dict) -> None:
    print(f"\n[{title}]")
    print(f"  {note}")
    print(
        f"  now={res['now']}  delay={res['delay_known']}m  age={res['age_min']}m  "
        f"sigma={res['sigma_min']}m  ETA={res['eta']}  margin={res['margin_min']:+}m  "
        f"P(miss)={res['p_miss']:.1%}  below={res['below_count']}/2 -> {res['state']}"
    )

    if res["alert_sent"]:
        print("  SNS Alert published:")
        for line in res["alert_sent"]["Message"].splitlines():
            print(f"    | {line}")
    else:
        print("  No alert sent.")

    if res["state"] != "SAFE" and res["fallbacks"]:
        print("  Top fallback services (>= ETA + transfer + sigma):")
        for fb in res["fallbacks"]:
            print(
                f"    * {fb['service_id']} dep {fb['dep']} (Plat {fb['platform']}) "
                f"[{fb['confidence']}, {fb['catch_prob']:.0%} catch]"
            )


def main() -> None:
    store = LocalJsonStore()
    notifier = LocalLogNotifier()
    trip = build_demo_trip()
    store.save_trip(trip)

    print("Fog Mode - Patchy Feed Demo")
    print(f"Trip: {trip.label} | Leg 1 sched arr 14:00 | Transfer p90={trip.transfer_p90_min:.0f}m | Leg 2 dep 14:40")
    print("-" * 78)

    for step in DEMO_SCRIPT_STEPS:
        now_min = parse_hhmm(step["now"])
        updates = {trip.trip_id: step["new_delay"]} if step.get("new_delay") is not None else None
        cycle = run_check_cycle(
            now_min=now_min,
            trip_id=trip.trip_id,
            feed_updates=updates,
            store=store,
            notifier=notifier,
            use_live_api=False,
        )
        _print_step(step["title"], step["note"], cycle["results"][0])

        if step.get("confirm_now"):
            c_now = parse_hhmm(step["confirm_now"])
            c_updates = (
                {trip.trip_id: step["confirm_delay"]}
                if step.get("confirm_delay") is not None
                else None
            )
            cycle2 = run_check_cycle(
                now_min=c_now,
                trip_id=trip.trip_id,
                feed_updates=c_updates,
                store=store,
                notifier=notifier,
                use_live_api=False,
            )
            _print_step(f"{step['title']} (2nd check)", "Confirming hysteresis below_count=2/2.", cycle2["results"][0])

    print("\n" + "-" * 78)
    print(f"Total SNS alerts sent: {len(notifier.sent)}")


if __name__ == "__main__":
    main()
