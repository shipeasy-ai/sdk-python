"""The errors module — the ``see()`` family and ambient extras.

    from shipeasy.core import configure
    from shipeasy import errors
    from shipeasy.errors import see

    configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[errors])

    try:
        charge(order)
    except PaymentError as e:
        see(e).causes_the("checkout").to("use the backup processor", {"order_id": order.id})

Covers ``see`` / ``see_violation`` / ``control_flow_exception`` and
``add_extras`` / ``clear_extras``. Fetches nothing; reports go out on the
shared ``/collect`` transport. The WSGI / ASGI / Django middleware (core)
scopes the ambient extras and the browser correlation token per request.
"""

from __future__ import annotations

from . import _modules
from ._see import (
    ErrorsFeature,
    Violation,
    add_extras,
    clear_extras,
    control_flow_exception,
    see,
    see_violation,
    set_default_client,
)

#: The name ``configure(modules=[...])`` knows this entry by.
SHIPEASY_MODULE = "errors"

_modules.register(ErrorsFeature)

__all__ = [
    "SHIPEASY_MODULE",
    "see",
    "see_violation",
    "control_flow_exception",
    "add_extras",
    "clear_extras",
    "Violation",
    "set_default_client",
]
