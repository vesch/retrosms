"""Errors shared between the modem worker and the API.

Kept in a module of its own so that the API — and its tests — need not import
:mod:`gammu`, which needs libGammu and is often missing outside the image.
"""


class ModemUnavailable(RuntimeError):
    """The modem cannot serve the request now, and nothing was sent.

    The API answers 503 for this. Alertmanager retries a 5xx by itself, so a
    modem that is busy or reconnecting costs a delay, not a lost alert.
    """


class ModemTimeout(RuntimeError):
    """The modem started the job and did not finish in time.

    Unlike :class:`ModemUnavailable`, the message may still go out. So the
    API answers 504 and does not give the rate-limit budget back.
    """
