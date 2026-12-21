"""Gammu plumbing: reading, decoding, deleting and encoding messages.

Derived from sms-gammu-gateway by pajikos and contributors (Apache-2.0), via
the maintained fork https://github.com/bnutzer/sms-gammu-gateway. See NOTICE.

One deliberate difference from upstream. Upstream's ``retrieveAllSms`` loops
``while collected < SIMUsed + PhoneUsed + TemplatesUsed``, taking the counters
from ``GetSMSStatus`` as the number of messages it will be able to walk. Those
counters do not reliably match what ``GetNextSMS`` yields — ``TemplatesUsed``
is not even in folder 0 — so the loop either raises ``ERR_EMPTY`` out of the
caller or, if the counters are too low, stops early and leaves messages in the
modem. Our modem holds 20 messages and silently stops receiving once full, so
we walk until gammu itself says the folder is exhausted.
"""

from __future__ import annotations

import logging

import gammu

log = logging.getLogger(__name__)

# Folder 0 is "all folders" in gammu's numbering; it is what upstream reads and
# what the AT driver fills for a modem with no real folder structure.
_FOLDER_ALL = 0


def retrieve_all_sms(machine) -> list[dict]:
    """Return every message in modem memory, multipart messages reassembled.

    Each item carries ``Number``, ``Text``, ``Date``, ``State`` and the
    ``Locations`` list the message occupies, which :func:`delete_sms` needs.
    """
    parts: list = []
    location = None

    while True:
        try:
            if location is None:
                part = machine.GetNextSMS(Start=True, Folder=_FOLDER_ALL)
            else:
                part = machine.GetNextSMS(Location=location, Folder=_FOLDER_ALL)
        except gammu.ERR_EMPTY:
            break
        if not part:
            break
        parts.append(part)
        location = part[0]["Location"]

    results = []
    for message in gammu.LinkSMS(parts):
        first = message[0]
        entry = {
            "Number": first["Number"],
            "Date": str(first["DateTime"]),
            "State": first["State"],
            "Locations": [part["Location"] for part in message],
        }

        decoded = gammu.DecodeSMS(message)
        if decoded is None:
            entry["Text"] = first["Text"]
        else:
            text = ""
            for part in decoded["Entries"]:
                if part.get("Buffer") is not None:
                    text += part["Buffer"]
            entry["Text"] = text

        results.append(entry)

    return results


def delete_sms(machine, sms: dict) -> None:
    """Delete every physical part of one reassembled message."""
    for location in sms["Locations"]:
        machine.DeleteSMS(Folder=_FOLDER_ALL, Location=location)


def encode_sms(text: str, number: str) -> list[dict]:
    """Split ``text`` into ready-to-send parts addressed to ``number``.

    Cyrillic forces UCS-2, which costs 70 characters per part against 160 for
    plain GSM-7, so the split is left to gammu rather than guessed.
    """
    smsinfo = {
        "Class": -1,
        "Unicode": not text.isascii(),
        "Entries": [{"ID": "ConcatenatedTextLong", "Buffer": text}],
    }

    messages = []
    for message in gammu.EncodeSMS(smsinfo):
        message["Number"] = number
        # The message centre number stored on the SIM.
        message["SMSC"] = {"Location": 1}
        messages.append(message)
    return messages
