"""Alert publishers for AWS SNS and local inspection."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Protocol

from .engine import fmt_min
from .models import AlertEvent


class AlertNotifier(Protocol):
    def publish(self, alert: AlertEvent) -> dict[str, Any]: ...


def format_sns_payload(alert: AlertEvent) -> dict[str, Any]:
    """Build the SNS Subject + Message + Attributes payload."""
    subject = f"Fog Mode [{alert.to_state.value}] {alert.kind}: {alert.trip_id}"[:100]
    return {
        "Subject": subject,
        "Message": alert.message,
        "Attributes": {
            "trip_id": alert.trip_id,
            "kind": alert.kind,
            "from_state": alert.from_state.value,
            "to_state": alert.to_state.value,
            "p_miss": round(alert.p_miss, 4),
            "eta": fmt_min(alert.eta_min),
            "sigma_min": round(alert.sigma_min, 2),
            "margin_min": round(alert.margin_min, 2),
            "sent_at": fmt_min(alert.timestamp_min),
            "fallbacks": [asdict(fb) for fb in alert.fallbacks],
        },
    }


class SNSNotifier:
    """Publishes connection risk alerts to an AWS SNS topic."""

    def __init__(self, topic_arn: str, sns_client: Any = None) -> None:
        self._topic_arn = topic_arn
        if sns_client is not None:
            self._client = sns_client
        else:
            import boto3  # available in AWS Lambda runtime

            self._client = boto3.client("sns")

    def publish(self, alert: AlertEvent) -> dict[str, Any]:
        payload = format_sns_payload(alert)
        resp = self._client.publish(
            TopicArn=self._topic_arn,
            Subject=payload["Subject"],
            Message=payload["Message"],
            MessageAttributes={
                "state": {"DataType": "String", "StringValue": alert.to_state.value},
                "kind": {"DataType": "String", "StringValue": alert.kind},
                "trip_id": {"DataType": "String", "StringValue": alert.trip_id},
            },
        )
        return {
            "channel": "sns",
            "message_id": resp.get("MessageId"),
            "topic_arn": self._topic_arn,
            **payload,
        }


class LocalLogNotifier:
    """In-memory alert log used locally and in tests."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def publish(self, alert: AlertEvent) -> dict[str, Any]:
        payload = format_sns_payload(alert)
        entry = {
            "channel": "local-sns-sim",
            "message_id": f"sim-{len(self.sent) + 1:04d}",
            "json_preview": json.dumps(payload["Attributes"], indent=2),
            **payload,
        }
        self.sent.append(entry)
        return entry

    def clear(self) -> None:
        self.sent.clear()
