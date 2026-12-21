"""The HTTP contract, especially the parts Alertmanager depends on."""

from __future__ import annotations

import pytest

from conftest import OTHER_TOKEN, TOKEN, FakeWorker, auth, make_config
from retrosms.api import MAX_TEXT, create_app
from retrosms.errors import ModemUnavailable
from retrosms.limits import Limiter


def test_message_requires_a_token(client):
    response = client.post("/message/admin", json={"text": "hi"})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_message_rejects_a_wrong_token(client):
    response = client.post("/message/admin", json={"text": "hi"}, headers=auth("nope"))
    assert response.status_code == 401


def test_message_is_sent_to_every_number_in_the_group(client, worker):
    # The degree sign is deliberate: it keeps a non-ASCII character on the path
    # from JSON body to modem, where mangling would otherwise go unnoticed.
    sent = "25 °C in the greenhouse"
    response = client.post("/message/home", json={"text": sent}, headers=auth(OTHER_TOKEN))
    assert response.status_code == 200
    assert response.get_json()["recipients"] == 2
    numbers, text = worker.sent[0]
    assert numbers == ("+9991234567", "+9997654321")
    assert text == sent


def test_client_may_not_send_to_a_group_it_lacks(client):
    response = client.post("/message/home", json={"text": "hi"}, headers=auth(TOKEN))
    assert response.status_code == 403


def test_unknown_group_is_404(client):
    response = client.post("/message/nowhere", json={"text": "hi"}, headers=auth(TOKEN))
    assert response.status_code == 404


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_text_is_rejected(client, text):
    response = client.post("/message/admin", json={"text": text}, headers=auth(TOKEN))
    assert response.status_code == 400


def test_overlong_text_is_rejected(client):
    response = client.post(
        "/message/admin", json={"text": "x" * (MAX_TEXT + 1)}, headers=auth(TOKEN)
    )
    assert response.status_code == 413


def test_modem_unavailable_is_503_so_alertmanager_retries():
    config = make_config()
    worker = FakeWorker(failure=ModemUnavailable("modem is reconnecting"))
    app = create_app(config, worker, Limiter(config))
    response = app.test_client().post(
        "/alertmanager/admin",
        json={"status": "firing", "alerts": [{"labels": {"alertname": "Leak"}}]},
        headers=auth(TOKEN),
    )
    assert response.status_code == 503


def test_send_failure_is_502():
    config = make_config()
    worker = FakeWorker(failure=RuntimeError("the modem said no"))
    app = create_app(config, worker, Limiter(config))
    response = app.test_client().post(
        "/message/admin", json={"text": "hi"}, headers=auth(TOKEN)
    )
    assert response.status_code == 502


def test_rate_limit_eventually_refuses():
    config = make_config(limits={"max_per_hour": 3, "max_per_day": 10})
    worker = FakeWorker()
    app = create_app(config, worker, Limiter(config))
    http = app.test_client()

    codes = [
        http.post("/message/admin", json={"text": "hi"}, headers=auth(TOKEN)).status_code
        for _ in range(4)
    ]
    assert codes[:3] == [200, 200, 200]
    assert codes[3] == 429
    assert len(worker.sent) == 3


def test_alertmanager_payload_is_rendered(client, worker):
    payload = {
        "status": "firing",
        "alerts": [
            {"labels": {"alertname": "Leak", "instance": "bath"},
             "annotations": {"summary": "water"}}
        ],
    }
    response = client.post("/alertmanager/admin", json=payload, headers=auth(TOKEN))
    assert response.status_code == 200
    assert worker.sent[0][1] == "[FIRING 1] Leak bath: water"


def test_healthz_reports_the_modem(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json()["signal_percent"] == 55


def test_healthz_is_503_when_the_modem_is_down():
    config = make_config()
    worker = FakeWorker(failure=ModemUnavailable("no modem"))
    app = create_app(config, worker, Limiter(config))
    assert app.test_client().get("/healthz").status_code == 503


def test_metrics_are_exposed(client):
    response = client.get("/metrics")
    assert response.status_code == 200
    assert b"retrosms_modem_connected" in response.data
