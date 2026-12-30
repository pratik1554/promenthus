"""Alert routing: matches incoming alerts to configured receivers by labels."""

import json
from dataclasses import dataclass, field
from pathlib import Path

from .webhooks import validate_webhook_url


@dataclass
class Receiver:
    name: str
    matchers: dict = field(default_factory=dict)
    webhook: str = ""
    webhook_secret: str = ""


DEFAULT_RECEIVERS = [
    Receiver("default", {}),
    Receiver("critical-pages", {"severity": "critical"}),
]

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "receivers.json"
RECEIVERS_PATH = DEFAULT_CONFIG_PATH


class Router:
    def __init__(self, receivers=None):
        if receivers is None:
            receivers = DEFAULT_RECEIVERS
        self.receivers = list(receivers)

    @classmethod
    def from_config(cls, path=DEFAULT_CONFIG_PATH):
        path = Path(path)
        if not path.is_file():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("receivers config must be a JSON list")
        receivers = []
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
                raise ValueError("each receiver needs a non-empty string 'name'")
            matchers = item.get("matchers", {})
            if not isinstance(matchers, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in matchers.items()
            ):
                raise ValueError(f"receiver '{item['name']}' matchers must map strings to strings")
            webhook = item.get("webhook", "")
            if not isinstance(webhook, str):
                raise ValueError(f"receiver '{item['name']}' webhook must be a string")
            if webhook:
                validate_webhook_url(webhook, resolve_dns=False)
            secret = item.get("webhook_secret", "")
            if not isinstance(secret, str):
                raise ValueError(f"receiver '{item['name']}' webhook_secret must be a string")
            receivers.append(Receiver(item["name"], dict(matchers), webhook, secret))
        return cls(receivers)

    def route(self, alert):
        labels = alert.get("labels", {})
        if not isinstance(labels, dict):
            raise ValueError("alert.labels must be an object")
        matches = []
        for receiver in self.receivers:
            if all(labels.get(k) == v for k, v in receiver.matchers.items()):
                matches.append(receiver.name)
        return {
            "alert": alert,
            "receivers": matches,
            "routed": bool(matches),
        }
