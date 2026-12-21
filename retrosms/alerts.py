"""Rendering an Alertmanager webhook payload into one short message.

Alertmanager posts JSON and cannot format text itself, so the text is built
here. The default limit is three parts of non-ASCII text, which goes out as
UCS-2 at 70 characters per part.
"""

from __future__ import annotations

from typing import Mapping

DEFAULT_LIMIT = 210


def _mapping(value, what: str) -> Mapping:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{what} must be an object")
    return value


def _describe(alert) -> str:
    alert = _mapping(alert, "an alert")
    labels = _mapping(alert.get("labels"), "labels")
    annotations = _mapping(alert.get("annotations"), "annotations")

    name = labels.get("alertname") or "alert"
    where = labels.get("instance") or labels.get("host") or labels.get("location")
    summary = annotations.get("summary")

    text = name if not where else f"{name} {where}"
    return f"{text}: {summary}" if summary else text


def render(payload: Mapping, limit: int = DEFAULT_LIMIT) -> str:
    """Return the SMS text for one Alertmanager notification.

    Raises :class:`ValueError` for a payload that is not shaped like one.
    """
    # Alertmanager sends only "firing" or "resolved". The cut keeps any other
    # status from pushing the message over the limit.
    status = str(payload.get("status") or "unknown").upper()[:16]
    alerts = payload.get("alerts") or []
    if not isinstance(alerts, list):
        raise ValueError("alerts must be a list")

    if not alerts:
        return f"[{status}]"
    header = f"[{status} {len(alerts)}]"

    parts: list[str] = []
    for index, alert in enumerate(alerts):
        described = _describe(alert)
        candidate = f"{header} {'; '.join(parts + [described])}"
        remaining = len(alerts) - index
        # Leave room for the "(+N)" that tells the reader the list was cut.
        if len(candidate) > limit - len(f" (+{remaining})"):
            shown = f" {'; '.join(parts)}" if parts else ""
            return f"{header}{shown} (+{remaining})"
        parts.append(described)

    return f"{header} {'; '.join(parts)}"
