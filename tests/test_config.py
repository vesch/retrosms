"""Configuration validation: the gateway must refuse to start unsafely."""

from __future__ import annotations

from pathlib import Path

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
        {**BASE, "limits": {"max_per_day": "many"}},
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


def test_the_example_configuration_loads():
    example = Path(__file__).parent.parent / "config.example.yaml"
    config = Config.load(str(example))
    assert config.clients and config.groups


# -- alert templates ---------------------------------------------------------


def test_a_group_can_have_an_alert_template():
    config = Config.from_mapping({**BASE, "alert_templates": {"admin": "{{ status }}"}})
    assert set(config.alert_templates) == {"admin"}


def test_no_alert_templates_is_the_default():
    assert Config.from_mapping(BASE).alert_templates == {}


@pytest.mark.parametrize(
    "templates, message",
    [
        ({"nope": "{{ status }}"}, "unknown group"),
        ({"admin": "{% if %}"}, "line 1"),
        ({"admin": ["{{ status }}"]}, "must be text"),
        ({"admin": "  "}, "must be text"),
        ("{{ status }}", "must be a mapping"),
    ],
)
def test_a_wrong_alert_template_is_a_config_error(templates, message):
    with pytest.raises(ConfigError, match=message):
        Config.from_mapping({**BASE, "alert_templates": templates})
