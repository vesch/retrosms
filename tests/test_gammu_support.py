"""Encoding, which is where Cyrillic costs money.

Skipped unless python-gammu is importable: it is built inside the container
image, so these run there and in CI rather than on a laptop.
"""

from __future__ import annotations

import pytest

gammu = pytest.importorskip("gammu")

from retrosms.gammu_support import encode_sms  # noqa: E402  (after importorskip)


def test_ascii_stays_in_the_gsm_alphabet():
    parts = encode_sms("plain text", "+9991234567")
    assert len(parts) == 1
    assert parts[0]["Number"] == "+9991234567"


def test_cyrillic_forces_unicode_and_costs_more_parts():
    # 100 Cyrillic characters: one GSM-7 part would hold 160, but UCS-2 holds
    # only 70, so this has to split.
    text = "я" * 100
    assert len(encode_sms(text, "+9991234567")) > 1


def test_a_short_cyrillic_message_is_one_part():
    assert len(encode_sms("тепло 21", "+9991234567")) == 1


def test_the_smsc_defaults_to_the_one_on_the_sim():
    part = encode_sms("hi", "+9991234567")[0]
    assert part["SMSC"] == {"Location": 1}


def test_an_explicit_smsc_is_used():
    part = encode_sms("hi", "+9991234567", smsc="+9990000000")[0]
    assert part["SMSC"] == {"Number": "+9990000000"}
