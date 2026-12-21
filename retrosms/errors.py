"""Errors shared between the modem worker and the API.

Kept in a module of its own so that the API — and its tests — need not import
:mod:`gammu`, which only exists inside the container image.
"""


class ModemUnavailable(RuntimeError):
    """The modem cannot serve the request now.

    The API answers 503 for this, which is deliberate: Alertmanager retries a
    5xx by itself, so a modem that is briefly busy or reconnecting costs a
    delay rather than a lost alert.
    """
