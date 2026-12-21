"""Configuration validation: the gateway must refuse to start unsafely."""

from __future__ import annotations

import pytest

from conftest import TOKEN, make_config
from retrosms.config import Config, ConfigError, token_hash

BASE = {
    "modem": {"device": "/dev/null"},
    "groups": {"admin": ["+9991234567"]},
    "clients": [
        {"name": "a", "token_sha256": token_hash("t"), "groups": ["admin"]}
    ],
}


def without(key, value=None):
    raw = {**BASE}
    if value is None:
        raw.pop(key, None)
    else:
        raw[key] = value
    return raw


def test_a_token_matches_its_client():
    config = make_config()
    assert config.client_for_token(TOKEN).name == "alertmanager"


def test_an_unknown_token_matches_nobody():
    config = make_config()
    assert config.client_for_token("wrong") is None
    assert config.client_for_token("") is None


def test_numbers_must_be_international():
    with pytest.raises(ConfigError, match="international"):
        Config.from_mapping(without("groups", {"admin": ["89991234567"]}))


def test_a_group_needs_recipients():
    with pytest.raises(ConfigError, match="no recipients"):
        Config.from_mapping(without("groups", {"admin": []}))


def test_no_clients_is_refused():
    with pytest.raises(ConfigError, match="no clients"):
        Config.from_mapping(without("clients", []))


def test_a_client_cannot_refer_to_an_unknown_group():
    raw = without("clients", [
        {"name": "a", "token_sha256": token_hash("t"), "groups": ["nope"]}
    ])
    with pytest.raises(ConfigError, match="unknown group"):
        Config.from_mapping(raw)


def test_a_token_hash_must_look_like_one():
    raw = without("clients", [
        {"name": "a", "token_sha256": "plaintext", "groups": ["admin"]}
    ])
    with pytest.raises(ConfigError, match="SHA-256"):
        Config.from_mapping(raw)


def test_client_names_must_be_unique():
    raw = without("clients", [
        {"name": "a", "token_sha256": token_hash("t"), "groups": ["admin"]},
        {"name": "a", "token_sha256": token_hash("u"), "groups": ["admin"]},
    ])
    with pytest.raises(ConfigError, match="unique"):
        Config.from_mapping(raw)


def test_a_device_is_required():
    with pytest.raises(ConfigError, match="device"):
        Config.from_mapping(without("modem", {}))


def test_environment_overrides_the_device(monkeypatch):
    monkeypatch.setenv("RETROSMS_DEVICE", "/dev/serial/by-id/modem")
    assert Config.from_mapping(BASE).device == "/dev/serial/by-id/modem"


def test_groups_resolve_to_numbers():
    assert make_config().numbers("home") == ("+9991234567", "+9997654321")


def with_modem(**modem) -> dict:
    return {**BASE, "modem": {**BASE["modem"], **modem}}


# -- the PIN: a wrong one can lock the SIM for good ---------------------------


def test_an_unquoted_pin_is_refused_rather_than_sent_to_the_sim():
    # YAML reads an unquoted 0123 as octal 83. Three wrong PINs lock the SIM,
    # and the reconnect loop would spend all three within seconds.
    with pytest.raises(ConfigError, match="quoted"):
        Config.from_mapping(with_modem(pin=83))


def test_a_quoted_pin_keeps_its_leading_zero():
    assert Config.from_mapping(with_modem(pin="0123")).pin == "0123"


def test_a_pin_with_non_digits_is_refused():
    with pytest.raises(ConfigError, match="digits"):
        Config.from_mapping(with_modem(pin="12a4"))


def test_no_pin_is_fine():
    assert Config.from_mapping(BASE).pin is None


# -- values that would quietly disable the gateway ----------------------------


def test_a_zero_send_timeout_is_refused():
    # Every send would fail at once with 503, before the modem is asked.
    with pytest.raises(ConfigError, match="send_timeout"):
        Config.from_mapping(with_modem(send_timeout=0))


def test_a_zero_client_allowance_is_refused():
    raw = {**BASE, "clients": [{**BASE["clients"][0], "max_per_hour": 0}]}
    with pytest.raises(ConfigError, match="max_per_hour"):
        Config.from_mapping(raw)


# -- a wrong type is a configuration error, not a traceback -------------------


@pytest.mark.parametrize(
    "raw",
    [
        ["not", "a", "mapping"],
        {**BASE, "limits": [30]},
        {**BASE, "limits": {"max_per_hour": "many"}},
        {**BASE, "modem": {"device": "/dev/null", "send_timeout": "soon"}},
        {**BASE, "server": {"port": "http"}},
        {**BASE, "groups": {"admin": "+9991234567"}},
        {**BASE, "clients": "alertmanager"},
        {**BASE, "clients": ["alertmanager"]},
        {**BASE, "clients": [{**BASE["clients"][0], "groups": "admin"}]},
    ],
)
def test_a_wrong_type_is_a_config_error(raw):
    with pytest.raises(ConfigError):
        Config.from_mapping(raw)


def test_broken_yaml_is_a_config_error(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("modem: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot read"):
        Config.load(str(path))
