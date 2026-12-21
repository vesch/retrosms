"""An HTTP front end for a GSM modem, so monitoring and home automation
can send SMS.

Sends through a GSM modem over gammu, so the channel survives an internet
outage at the monitored site — which is the one failure an IP-based notifier
cannot report on.
"""

__version__ = "0.1.0.dev0"
