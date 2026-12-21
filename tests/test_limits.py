"""Rate limiting, including the part that is easy to get wrong: a request for
several recipients must consume every budget or none of them."""

from __future__ import annotations

from conftest import make_config
from retrosms.config import Client
from retrosms.limits import Limiter, SlidingWindow


def client_named(config, name):
    return next(client for client in config.clients if client.name == name)


def test_window_forgets_old_events():
    window = SlidingWindow(limit=2, window=10)
    window.record(now=0)
    window.record(now=1)
    assert window.used(now=5) == 2
    assert window.used(now=12) == 0


def test_client_budget_is_per_client():
    config = make_config(limits={"max_per_hour": 100, "max_per_day": 100})
    limiter = Limiter(config)
    alertmanager = client_named(config, "alertmanager")
    openhab = client_named(config, "openhab")

    for _ in range(5):
        assert limiter.check(alertmanager, now=0) is None
    assert limiter.check(alertmanager, now=0) == "client"
    # The other client still has its own allowance.
    assert limiter.check(openhab, now=0) is None


def test_global_hourly_cap_stops_everyone():
    config = make_config(limits={"max_per_hour": 2, "max_per_day": 100})
    limiter = Limiter(config)
    alertmanager = client_named(config, "alertmanager")
    openhab = client_named(config, "openhab")

    assert limiter.check(alertmanager, now=0) is None
    assert limiter.check(openhab, now=0) is None
    assert limiter.check(openhab, now=0) == "global_hour"


def test_a_refused_request_consumes_nothing():
    config = make_config(limits={"max_per_hour": 3, "max_per_day": 100})
    limiter = Limiter(config)
    openhab = client_named(config, "openhab")

    # Two recipients at a time: the third request does not fit in the cap of
    # three and must leave the budget untouched, so a single-recipient send
    # still succeeds afterwards.
    assert limiter.check(openhab, count=2, now=0) is None
    assert limiter.check(openhab, count=2, now=0) == "global_hour"
    assert limiter.check(openhab, count=1, now=0) is None


def test_budgets_recover_with_time():
    config = make_config(limits={"max_per_hour": 1, "max_per_day": 100})
    limiter = Limiter(config)
    openhab = client_named(config, "openhab")

    assert limiter.check(openhab, now=0) is None
    assert limiter.check(openhab, now=10) == "global_hour"
    assert limiter.check(openhab, now=3601) is None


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
    stranger = Client(name="nobody", token_sha256="0" * 64, groups=("admin",), max_per_hour=5)
    assert limiter.check(stranger) == "unknown_client"
