"""Rendering an Alertmanager payload into one short message."""

from __future__ import annotations

import pytest

from retrosms.alerts import DEFAULT_LIMIT, render


def test_a_long_status_cannot_break_the_length_limit():
    payload = {"status": "x" * 500, "alerts": []}
    assert len(render(payload)) <= DEFAULT_LIMIT

    payload = {"status": "y" * 500, "alerts": [{"labels": {"alertname": "A"}}]}
    assert len(render(payload)) <= DEFAULT_LIMIT


@pytest.mark.parametrize(
    "payload",
    [{"alerts": "many"}, {"alerts": [1]}, {"alerts": [{"labels": "Leak"}]}],
)
def test_a_payload_of_the_wrong_shape_is_refused(payload):
    with pytest.raises(ValueError):
        render(payload)


def alert(name, instance=None, summary=None):
    labels = {"alertname": name}
    if instance:
        labels["instance"] = instance
    annotations = {"summary": summary} if summary else {}
    return {"labels": labels, "annotations": annotations}


def test_no_alerts_still_says_something():
    assert render({"status": "resolved", "alerts": []}) == "[RESOLVED]"


def test_a_single_alert():
    payload = {"status": "firing", "alerts": [alert("Leak", "bath", "water on the floor")]}
    assert render(payload) == "[FIRING 1] Leak bath: water on the floor"


def test_several_alerts_are_joined():
    payload = {
        "status": "firing",
        "alerts": [alert("Leak", "bath"), alert("HostDown", "web01.example")],
    }
    assert render(payload) == "[FIRING 2] Leak bath; HostDown web01.example"


def test_a_long_list_is_cut_and_counted():
    payload = {
        "status": "firing",
        "alerts": [alert(f"Alert{index}", f"host{index}", "x" * 40) for index in range(10)],
    }
    text = render(payload)

    assert text.startswith("[FIRING 10]")
    assert len(text) <= 210
    assert "(+" in text


def test_the_header_counts_all_alerts_even_when_cut():
    payload = {"status": "firing", "alerts": [alert("A" * 300)]}
    text = render(payload)
    assert text.startswith("[FIRING 1]")
    assert len(text) <= 210
