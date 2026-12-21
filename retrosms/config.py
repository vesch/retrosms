"""Configuration: recipient groups, client tokens and sending limits.

Phone numbers live here and nowhere else: a client asks for a *group*
(``admin``, ``home``) and never learns the numbers behind it. Tokens are stored
as SHA-256 hashes so the configuration file is not a list of live credentials.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass
from typing import Mapping

import yaml

#: Numbers are required in international form; the modem is given them verbatim.
E164 = re.compile(r"^\+[1-9]\d{7,14}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class ConfigError(ValueError):
    """Raised for a configuration that would bring up an unsafe gateway."""


def token_hash(token: str) -> str:
    """Hash a bearer token the way the configuration file stores it."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Client:
    """One API consumer: Alertmanager, openHAB, a laptop."""

    name: str
    token_sha256: str
    groups: tuple[str, ...]
    max_per_hour: int

    def may_send_to(self, group: str) -> bool:
        return group in self.groups


@dataclass(frozen=True)
class Config:
    device: str
    connection: str
    pin: str | None
    groups: Mapping[str, tuple[str, ...]]
    clients: tuple[Client, ...]
    max_per_hour: int
    max_per_day: int
    receive_interval: float
    send_timeout: float
    archive_path: str | None
    listen_host: str
    listen_port: int

    def numbers(self, group: str) -> tuple[str, ...]:
        return self.groups[group]

    def client_for_token(self, token: str) -> Client | None:
        """Return the client owning ``token``, comparing hashes in constant time."""
        if not token:
            return None
        presented = token_hash(token)
        for client in self.clients:
            if hmac.compare_digest(presented, client.token_sha256):
                return client
        return None

    @classmethod
    def load(cls, path: str | None = None) -> "Config":
        path = path or os.getenv("RETROSMS_CONFIG", "/etc/retrosms/config.yaml")
        try:
            with open(path, encoding="utf-8") as handle:
                raw = yaml.safe_load(handle) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"cannot read {path}: {exc}") from exc
        return cls.from_mapping(raw)

    @classmethod
    def from_mapping(cls, raw: Mapping) -> "Config":
        if not isinstance(raw, Mapping):
            raise ConfigError("the configuration must be a mapping")
        modem = _section(raw, "modem")
        limits = _section(raw, "limits")
        server = _section(raw, "server")

        groups = {}
        for name, numbers in _section(raw, "groups").items():
            if not numbers:
                raise ConfigError(f"group {name!r} has no recipients")
            if not isinstance(numbers, list):
                raise ConfigError(f"group {name!r} must be a list of numbers")
            for number in numbers:
                if not E164.match(str(number)):
                    raise ConfigError(
                        f"group {name!r}: {number!r} is not an international number"
                    )
            groups[str(name)] = tuple(str(number) for number in numbers)
        if not groups:
            raise ConfigError("no recipient groups configured")

        entries = raw.get("clients") or []
        if not isinstance(entries, list):
            raise ConfigError("clients must be a list")

        clients = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise ConfigError("each client must be a mapping")
            name = str(entry.get("name") or "")
            digest = str(entry.get("token_sha256") or "").lower()
            allowed = entry.get("groups") or []
            if not isinstance(allowed, list):
                raise ConfigError(f"client {name!r}: groups must be a list")
            allowed = tuple(str(group) for group in allowed)
            if not name:
                raise ConfigError("a client has no name")
            if not _SHA256_HEX.match(digest):
                raise ConfigError(f"client {name!r}: token_sha256 is not a SHA-256 hex digest")
            if not allowed:
                raise ConfigError(f"client {name!r} is allowed no groups")
            for group in allowed:
                if group not in groups:
                    raise ConfigError(f"client {name!r} refers to unknown group {group!r}")
            clients.append(
                Client(
                    name=name,
                    token_sha256=digest,
                    groups=allowed,
                    max_per_hour=_positive(
                        entry.get("max_per_hour", 20), f"client {name!r}: max_per_hour"
                    ),
                )
            )
        if not clients:
            raise ConfigError("no clients configured; the gateway would accept nobody")

        names = [client.name for client in clients]
        if len(set(names)) != len(names):
            raise ConfigError("client names must be unique")

        config = cls(
            device=os.getenv("RETROSMS_DEVICE") or str(modem.get("device") or ""),
            connection=str(modem.get("connection") or "at115200"),
            pin=_pin(modem.get("pin")),
            groups=groups,
            clients=tuple(clients),
            max_per_hour=_positive(limits.get("max_per_hour", 30), "limits.max_per_hour"),
            max_per_day=_positive(limits.get("max_per_day", 100), "limits.max_per_day"),
            receive_interval=_seconds(
                modem.get("receive_interval", 5.0), "modem.receive_interval"
            ),
            # Zero would make every send fail at once, before the modem is asked.
            send_timeout=_seconds(modem.get("send_timeout", 60.0), "modem.send_timeout"),
            archive_path=str(raw.get("archive_path") or "") or None,
            listen_host=str(server.get("host", "0.0.0.0")),
            listen_port=_positive(server.get("port", 5000), "server.port"),
        )

        if not config.device:
            raise ConfigError("modem.device (or RETROSMS_DEVICE) is required")
        return config


def _section(raw: Mapping, key: str) -> Mapping:
    value = raw.get(key) or {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{key} must be a mapping")
    return value


def _positive(value, what: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what} must be a whole number") from None
    if number < 1:
        raise ConfigError(f"{what} must be at least 1")
    return number


def _seconds(value, what: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what} must be a number") from None
    if number <= 0:
        raise ConfigError(f"{what} must be positive")
    return number


def _pin(configured) -> str | None:
    """Return the SIM PIN, refusing anything YAML may have mangled.

    An unquoted ``pin: 0123`` is resolved by YAML as octal and arrives here as
    the integer 83. Offering that to the SIM burns one of three attempts, and
    the reconnect loop would burn the rest within seconds, PUK-locking the card
    for good. So the PIN must be a quoted string of digits, and nothing else.
    """
    from_env = os.getenv("RETROSMS_PIN")
    if from_env:
        pin = from_env
    elif configured is None:
        return None
    elif isinstance(configured, str):
        pin = configured
    else:
        raise ConfigError(
            "modem.pin must be quoted in YAML (pin: \"0123\"): unquoted, a leading "
            "zero makes YAML read it as a number and the wrong PIN would reach the SIM"
        )

    if not pin.isdigit():
        raise ConfigError("modem.pin must contain digits only")
    return pin
