"""Shared fixtures.

Everything here avoids :mod:`gammu`, which only exists inside the container
image — so the API, configuration, limits and rendering are all testable on a
laptop. The modem itself is covered separately against gammu's dummy driver.
"""

from __future__ import annotations

import pytest

from retrosms.api import create_app
from retrosms.config import Config, token_hash
from retrosms.limits import Limiter

TOKEN = "a-test-token"
OTHER_TOKEN = "another-test-token"


def make_config(**overrides) -> Config:
    raw = {
        "modem": {"device": "/dev/null"},
        "groups": {
            "admin": ["+9991234567"],
            "home": ["+9991234567", "+9997654321"],
        },
        "clients": [
            {
                "name": "alertmanager",
                "token_sha256": token_hash(TOKEN),
                "groups": ["admin"],
                "max_per_hour": 5,
            },
            {
                "name": "openhab",
                "token_sha256": token_hash(OTHER_TOKEN),
                "groups": ["admin", "home"],
                "max_per_hour": 5,
            },
        ],
        "limits": {"max_per_hour": 50, "max_per_day": 100},
    }
    raw.update(overrides)
    return Config.from_mapping(raw)


class FakeWorker:
    """Stands in for the modem thread: records what it was asked to send."""

    def __init__(self, failure: Exception | None = None, registered: bool = True):
        self.sent: list[tuple[tuple[str, ...], str]] = []
        self.failure = failure
        self.registered = registered

    def send(self, numbers, text, timeout=None):
        if self.failure is not None:
            raise self.failure
        self.sent.append((tuple(numbers), text))
        return ["reference"]

    def health(self, timeout=15.0):
        if self.failure is not None:
            raise self.failure
        return {
            "signal_percent": 55,
            "network_state": "HomeNetwork" if self.registered else "NoNetwork",
            "registered": self.registered,
        }


@pytest.fixture
def config():
    return make_config()


@pytest.fixture
def worker():
    return FakeWorker()


@pytest.fixture
def client(config, worker):
    app = create_app(config, worker, Limiter(config))
    app.config.update(TESTING=True)
    return app.test_client()


def auth(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}
