"""The flags module — feature flags (gates), dynamic configs and kill switches.

    from shipeasy.core import configure, Client
    from shipeasy import flags

    configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[flags])
    client = Client(current_user)
    client.get_flag("new_checkout")
    client.get_config("checkout_copy", default={})
    client.get_killswitch("payments")

Covers ``Client.get_flag`` / ``get_flag_detail`` / ``get_config`` /
``get_killswitch`` and the ``override_flag`` / ``override_config`` test helpers.
Fetches ``/sdk/flags``. Loads the shared rules evaluator, never the
experiments, events, errors or i18n code.
"""

from __future__ import annotations

from typing import Any

from . import _client, _modules
from ._detail import (
    CLIENT_NOT_READY,
    DEFAULT,
    FLAG_NOT_FOUND,
    OFF,
    OVERRIDE,
    RULE_MATCH,
    FlagDetail,
)
from ._flags import FlagsFeature

#: The name ``configure(modules=[...])`` knows this entry by.
SHIPEASY_MODULE = "flags"

_modules.register(FlagsFeature)


def override_flag(name: str, value: bool) -> None:
    """Force ``get_flag(name)`` → ``value`` until :func:`shipeasy.core.clear_overrides`.
    A test helper: raises if the flags module is not configured."""
    _client._require_global("override_flag").override_flag(name, value)


def override_config(name: str, value: Any) -> None:
    """Force ``get_config(name)`` → ``value`` (see :func:`override_flag`)."""
    _client._require_global("override_config").override_config(name, value)


__all__ = [
    "SHIPEASY_MODULE",
    "override_flag",
    "override_config",
    "FlagDetail",
    "CLIENT_NOT_READY",
    "FLAG_NOT_FOUND",
    "OFF",
    "OVERRIDE",
    "RULE_MATCH",
    "DEFAULT",
]
