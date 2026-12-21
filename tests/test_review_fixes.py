"""Regression tests for the bugs a code review of the first draft turned up.

Each test names the failure it prevents rather than the function it calls.
"""

from __future__ import annotations

import pytest

from conftest import TOKEN, FakeWorker, auth, make_config
from retrosms.alerts import DEFAULT_LIMIT, render
from retrosms.api import create_app
from retrosms.config import Config, ConfigError
from retrosms.errors import ModemUnavailable
from retrosms.limits import Limiter

BASE = {
    "modem": {"device": "/dev/null"},
    "groups": {"admin": ["+9991234567"]},
    "clients": [
        {
            "name": "a",
            "token_sha256": "0" * 64,
            "groups": ["admin"],
        }
    ],
}


def with_modem(**modem) -> dict:
    raw = {**BASE, "modem": {**BASE["modem"], **modem}}
    return raw


# -- the PIN, which is the one bug that can destroy hardware ---------------


def test_an_unquoted_pin_is_refused_rather_than_sent_to_the_sim():
    # YAML resolves an unquoted 0123 as octal 83. Offering that to the SIM
    # spends one of three attempts, and the reconnect loop would spend the
    # rest in seconds, PUK-locking the card permanently.
    with pytest.raises(ConfigError, match="quoted"):
        Config.from_mapping(with_modem(pin=83))


def test_a_quoted_pin_keeps_its_leading_zero():
    assert Config.from_mapping(with_modem(pin="0123")).pin == "0123"


def test_a_pin_with_non_digits_is_refused():
    with pytest.raises(ConfigError, match="digits"):
        Config.from_mapping(with_modem(pin="12a4"))


def test_no_pin_is_fine():
    assert Config.from_mapping(BASE).pin is None


# -- configuration values that would silently disable the gateway ----------


def test_a_zero_send_timeout_is_refused():
    # It would make every send fail instantly with 503, the modem never asked.
    with pytest.raises(ConfigError, match="send_timeout"):
        Config.from_mapping(with_modem(send_timeout=0))


def test_a_zero_client_allowance_is_refused():
    raw = {**BASE, "clients": [{**BASE["clients"][0], "max_per_hour": 0}]}
    with pytest.raises(ConfigError, match="max_per_hour"):
        Config.from_mapping(raw)


# -- budgets must not be spent on messages that never went out -------------


def test_a_failed_send_refunds_the_budget():
    config = make_config(limits={"max_per_hour": 3, "max_per_day": 3})
    limiter = Limiter(config)
    worker = FakeWorker(failure=ModemUnavailable("modem is down"))
    http = create_app(config, worker, limiter).test_client()

    for _ in range(5):
        response = http.post("/message/admin", json={"text": "hi"}, headers=auth(TOKEN))
        assert response.status_code == 503

    # The modem comes back. Without the refund the daily cap would already be
    # gone and this would be a 429 — which Alertmanager does not retry.
    worker.failure = None
    assert http.post(
        "/message/admin", json={"text": "hi"}, headers=auth(TOKEN)
    ).status_code == 200


def test_the_limiter_refunds_only_what_was_spent():
    config = make_config(limits={"max_per_hour": 2, "max_per_day": 10})
    limiter = Limiter(config)
    client = config.clients[0]

    assert limiter.check(client, now=0) is None
    limiter.refund(client)
    limiter.refund(client)  # nothing left to give back; must not go negative
    assert limiter.check(client, now=0) is None
    assert limiter.check(client, now=0) is None
    assert limiter.check(client, now=0) == "global_hour"


def test_an_unknown_client_is_refused_rather_than_unlimited():
    config = make_config()
    limiter = Limiter(config)
    stranger = config.clients[0].__class__(
        name="nobody", token_sha256="0" * 64, groups=("admin",), max_per_hour=5
    )
    assert limiter.check(stranger) == "unknown_client"


# -- the API must not invent messages or claim false health ----------------


@pytest.mark.parametrize("body", [b"not json", b"", b"[1,2,3]"])
def test_a_malformed_alertmanager_payload_sends_nothing(body):
    config = make_config()
    worker = FakeWorker()
    http = create_app(config, worker, Limiter(config)).test_client()

    response = http.post(
        "/alertmanager/admin",
        data=body,
        content_type="application/json",
        headers=auth(TOKEN),
    )
    assert response.status_code == 400
    assert worker.sent == []


def test_healthz_is_unhealthy_when_the_modem_is_not_registered():
    config = make_config()
    worker = FakeWorker(registered=False)
    http = create_app(config, worker, Limiter(config)).test_client()

    response = http.get("/healthz")
    assert response.status_code == 503
    assert response.get_json()["network_state"] == "NoNetwork"


# -- rendering stays inside its budget whatever arrives --------------------


def test_a_hostile_status_cannot_blow_the_length_budget():
    payload = {"status": "x" * 500, "alerts": []}
    assert len(render(payload)) <= DEFAULT_LIMIT

    payload = {"status": "y" * 500, "alerts": [{"labels": {"alertname": "A"}}]}
    assert len(render(payload)) <= DEFAULT_LIMIT
