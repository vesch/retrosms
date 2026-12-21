"""Prometheus metrics.

The gateway's own silence is indistinguishable from health — the failure mode
that this whole channel exists to cover — so the interesting series are the
ones that keep moving: signal, registration, and a weekly test message.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest
from prometheus_client import CONTENT_TYPE_LATEST  # noqa: F401  (re-exported)

registry = CollectorRegistry()

modem_connected = Gauge(
    "retrosms_modem_connected", "1 when the gammu connection is up", registry=registry
)
registered = Gauge(
    "retrosms_network_registered", "1 when the modem is registered on a network", registry=registry
)
signal_percent = Gauge(
    "retrosms_signal_percent", "Signal quality reported by the modem", registry=registry
)
queue_depth = Gauge(
    "retrosms_queue_depth", "Jobs waiting for the modem thread", registry=registry
)

messages_sent = Counter(
    "retrosms_messages_sent_total", "Messages accepted by the modem", ["group"], registry=registry
)
message_parts = Counter(
    "retrosms_message_parts_total", "Physical SMS parts handed to the modem", registry=registry
)
send_failures = Counter(
    "retrosms_send_failures_total", "Send attempts that the modem refused", registry=registry
)
received = Counter(
    "retrosms_received_total", "Messages read out of modem memory", registry=registry
)
rejected = Counter(
    "retrosms_rejected_total", "Requests refused by the gateway", ["reason"], registry=registry
)


def render() -> bytes:
    """Return the metrics exposition for ``GET /metrics``."""
    return generate_latest(registry)
