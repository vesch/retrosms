"""Gammu plumbing: reading, decoding, deleting and encoding messages.

Derived from sms-gammu-gateway by pajikos and contributors (Apache-2.0), via
the maintained fork https://github.com/bnutzer/sms-gammu-gateway. See NOTICE.

One difference from upstream. Upstream's ``retrieveAllSms`` reads as many
messages as the ``GetSMSStatus`` counters promise. The counters do not always
match what ``GetNextSMS`` returns, so that loop can raise ``ERR_EMPTY`` or stop
early and leave messages in the modem. Here the loop reads until gammu says
the folder is empty.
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

    Non-ASCII text is sent as UCS-2. One part holds 70 characters of it
    against 160 for GSM-7. A split message holds fewer in each part, 67
    against 153, because each part also says where it belongs. gammu does
    the split.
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
