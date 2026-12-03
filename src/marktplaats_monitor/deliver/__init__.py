"""Alert delivery: rendering an alert once, and the channels that send it.

`render` decides how an alert reads, `sendloop` decides what a failed send means, and each
channel module only lays the alert out and talks to its platform.
"""

from marktplaats_monitor.deliver.base import Sender, SenderConfigError, SendResult
from marktplaats_monitor.deliver.preview import TestResult, preview_payload, send_test
from marktplaats_monitor.deliver.render import Alert, ListingView, view
from marktplaats_monitor.deliver.senders import build_sender

__all__ = [
    "Alert",
    "ListingView",
    "SendResult",
    "Sender",
    "SenderConfigError",
    "TestResult",
    "build_sender",
    "preview_payload",
    "send_test",
    "view",
]
