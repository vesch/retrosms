"""Rendering an Alertmanager webhook payload into one short message.

Alertmanager posts JSON and cannot format text itself, so the text is built
here: by the template of the group, or in the built-in format when the group
has none. The default limit is three parts of non-ASCII text. That goes out
as UCS-2, and a part of a split message holds 67 characters of it.
"""

from __future__ import annotations

import logging
from typing import Mapping

from jinja2 import ChainableUndefined, Template, TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment

log = logging.getLogger(__name__)

DEFAULT_LIMIT = 201

# A label or annotation that an alert lacks renders as nothing. The block
# options keep the line breaks of the tags out of the message.
_ENVIRONMENT = SandboxedEnvironment(
    undefined=ChainableUndefined, trim_blocks=True, lstrip_blocks=True
)


def compile_template(source: str) -> Template:
    """Return the template for ``source``.

    Raises :class:`ValueError` for a syntax error, so a wrong template stops
    the gateway when it starts and not when an alert arrives.
    """
    try:
        return _ENVIRONMENT.from_string(source)
    except TemplateSyntaxError as exc:
        raise ValueError(f"line {exc.lineno}: {exc.message}") from exc


def _mapping(value, what: str) -> Mapping:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{what} must be an object")
    return value


def _checked_alerts(payload: Mapping) -> list:
    alerts = payload.get("alerts") or []
    if not isinstance(alerts, list):
        raise ValueError("alerts must be a list")
    for alert in alerts:
        if not isinstance(alert, Mapping):
            raise ValueError("an alert must be an object")
        _mapping(alert.get("labels"), "labels")
        _mapping(alert.get("annotations"), "annotations")
    return alerts


def _describe(alert: Mapping) -> str:
    labels = _mapping(alert.get("labels"), "labels")
    annotations = _mapping(alert.get("annotations"), "annotations")

    name = labels.get("alertname") or "alert"
    where = labels.get("instance") or labels.get("host") or labels.get("location")
    summary = annotations.get("summary")

    text = name if not where else f"{name} {where}"
    return f"{text}: {summary}" if summary else text


def _from_template(template: Template, payload: Mapping, limit: int) -> str | None:
    """Return the text ``template`` gives, or None when it gives none."""
    try:
        text = template.render(payload).strip()
    except Exception:  # noqa: BLE001 - a wrong template must not lose an alert
        log.exception("the alert template failed; using the built-in format")
        return None
    if not text:
        log.warning("the alert template gave no text; using the built-in format")
        return None
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def render(payload: Mapping, template: Template | None = None, limit: int = DEFAULT_LIMIT) -> str:
    """Return the SMS text for one Alertmanager notification.

    ``template`` gets the payload as Alertmanager sent it. When it fails or
    gives no text, the built-in format is used, so the alert still goes out.

    Raises :class:`ValueError` for a payload that is not shaped like one.
    """
    alerts = _checked_alerts(payload)
    if template is not None:
        text = _from_template(template, payload, limit)
        if text:
            return text

    # Alertmanager sends only "firing" or "resolved". The cut keeps any other
    # status from pushing the message over the limit.
    status = str(payload.get("status") or "unknown").upper()[:16]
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
