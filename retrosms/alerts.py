"""Rendering an Alertmanager webhook payload into one short message.

Alertmanager posts JSON and cannot format text itself, so the squeezing happens
here. Cyrillic goes out as UCS-2 at 70 characters per part, so the default
budget is deliberately mean: roughly three parts.
"""

from __future__ import annotations

from typing import Mapping

DEFAULT_LIMIT = 210


def _describe(alert: Mapping) -> str:
    labels = alert.get("labels") or {}
    annotations = alert.get("annotations") or {}

    name = labels.get("alertname") or "alert"
    where = labels.get("instance") or labels.get("host") or labels.get("location")
    summary = annotations.get("summary")

    text = name if not where else f"{name} {where}"
    return f"{text}: {summary}" if summary else text


def render(payload: Mapping, limit: int = DEFAULT_LIMIT) -> str:
    """Return the SMS text for one Alertmanager notification."""
    # Alertmanager only ever sends "firing" or "resolved", but the budget has
    # to hold for whatever actually arrives: an unbounded status is the one
    # way a rendered message could exceed the limit.
    status = str(payload.get("status") or "unknown").upper()[:16]
    alerts = list(payload.get("alerts") or [])

    header = f"[{status} {len(alerts)}]" if alerts else f"[{status}]"
    if not alerts:
        return header

    parts: list[str] = []
    text = header
    for index, alert in enumerate(alerts):
        candidate = f"{text} {'; '.join(parts + [_describe(alert)])}"
        remaining = len(alerts) - index
        # Leave room for the "(+N)" that tells the reader the list was cut.
        if len(candidate) > limit - len(f" (+{remaining})"):
            return f"{text} {'; '.join(parts)} (+{remaining})" if parts else (
                f"{header} (+{remaining})"
            )
        parts.append(_describe(alert))

    return f"{header} {'; '.join(parts)}"
