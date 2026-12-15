"""The events module — ``track()`` metric / conversion events.

    from shipeasy.core import configure, Client
    from shipeasy import events

    configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[events])
    Client(current_user).track("checkout_completed", {"amount": 42})

Fetches nothing; events go out fire-and-forget on the shared ``/collect``
transport (private attributes stripped, no-op offline / in tests).
"""

from __future__ import annotations

from . import _modules
from ._events import EventsFeature

#: The name ``configure(modules=[...])`` knows this entry by.
SHIPEASY_MODULE = "events"

_modules.register(EventsFeature)

__all__ = ["SHIPEASY_MODULE"]
