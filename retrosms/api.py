"""The HTTP API.

Two ways in, both addressed by *group* rather than by number: Alertmanager
posts its own JSON, everything else posts ``{"text": ...}``. A request is
answered 200 only once the modem has accepted every part, so a 5xx is a real
"not sent" and Alertmanager's own retry does the right thing.
"""

from __future__ import annotations

import logging

from flask import Flask, Response, jsonify, request

from . import alerts, metrics
from .errors import ModemUnavailable

log = logging.getLogger(__name__)

#: Roughly ten UCS-2 parts. A guard against posting a novel by accident, and
#: against an alert storm rendering into something expensive.
MAX_TEXT = 700


def _error(message: str, status: int, headers: dict | None = None):
    response = jsonify({"status": "error", "message": message})
    response.status_code = status
    if headers:
        response.headers.extend(headers)
    return response


def create_app(config, worker, limiter) -> Flask:
    app = Flask(__name__)

    def authenticated_client():
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        return config.client_for_token(token.strip())

    def deliver(group: str, text: str | None):
        client = authenticated_client()
        if client is None:
            metrics.rejected.labels("unauthenticated").inc()
            return _error("a bearer token is required", 401,
                          {"WWW-Authenticate": "Bearer"})

        if group not in config.groups:
            metrics.rejected.labels("unknown_group").inc()
            return _error(f"unknown group {group!r}", 404)

        if not client.may_send_to(group):
            metrics.rejected.labels("forbidden").inc()
            log.warning("client %s tried to send to group %s", client.name, group)
            return _error("this client may not send to that group", 403)

        text = (text or "").strip()
        if not text:
            metrics.rejected.labels("empty_text").inc()
            return _error("a non-empty text is required", 400)
        if len(text) > MAX_TEXT:
            metrics.rejected.labels("too_long").inc()
            return _error(f"text exceeds {MAX_TEXT} characters", 413)

        numbers = config.numbers(group)
        refused = limiter.check(client, count=len(numbers))
        if refused is not None:
            metrics.rejected.labels(f"limit_{refused}").inc()
            log.warning("client %s hit the %s limit", client.name, refused)
            return _error(f"rate limit reached ({refused})", 429)

        try:
            worker.send(numbers, text)
        except ModemUnavailable as exc:
            # Nothing was sent, so nothing should have been spent. Otherwise an
            # hour of Alertmanager retrying against a dead modem would eat the
            # daily cap, and the first message that could go out would meet a
            # 429 — which Alertmanager does not retry.
            limiter.refund(client, count=len(numbers))
            metrics.rejected.labels("modem_unavailable").inc()
            log.warning("send refused: %s", exc)
            return _error(str(exc), 503)
        except Exception as exc:  # noqa: BLE001 - the modem refused it
            limiter.refund(client, count=len(numbers))
            metrics.rejected.labels("send_failed").inc()
            log.exception("sending failed")
            return _error(f"sending failed: {exc}", 502)

        metrics.messages_sent.labels(group).inc(len(numbers))
        log.info(
            "client %s sent to group %s (%d recipients)", client.name, group, len(numbers)
        )
        return jsonify({"status": "sent", "group": group, "recipients": len(numbers)})

    @app.post("/message/<group>")
    def message(group):
        payload = request.get_json(silent=True) or {}
        return deliver(group, payload.get("text"))

    @app.post("/alertmanager/<group>")
    def alertmanager(group):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            # Without this, malformed JSON or a wrong content type becomes {},
            # renders as "[UNKNOWN]", and is sent as a real, billed SMS — with
            # a 200 telling the client all was well.
            metrics.rejected.labels("bad_payload").inc()
            return _error("a JSON object from Alertmanager is required", 400)
        return deliver(group, alerts.render(payload))

    @app.get("/healthz")
    def healthz():
        try:
            health = worker.health()
        except Exception as exc:  # noqa: BLE001
            return jsonify({"status": "unhealthy", "message": str(exc)}), 503

        if not health.get("registered"):
            # A modem that is connected but unregistered fails every send. For
            # a channel whose job is to report other channels' silence, saying
            # "ok" here would be the worst possible lie.
            response = jsonify(
                {"status": "unhealthy", "message": "not registered on a network", **health}
            )
            response.status_code = 503
            return response
        return jsonify({"status": "ok", **health})

    @app.get("/metrics")
    def metrics_endpoint():
        return Response(metrics.render(), mimetype=metrics.CONTENT_TYPE_LATEST)

    return app
