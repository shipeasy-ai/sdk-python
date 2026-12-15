"""Shipeasy core — ``from shipeasy.core import configure, Client``.

Shared infrastructure only, no feature logic: ``configure()`` and its
``configure_for_testing()`` / ``configure_for_offline()`` siblings, the
``Client(user)`` read handle, the ``attributes`` transform and anonymous id
(plus its WSGI / ASGI middleware), logging, usage telemetry, the network
switch, the shared ``/collect`` transport, ``on_change`` / ``clear_overrides``
and the SSR bootstrap + devtools tags.

Add the modules you use — each its own import — and list them in configure::

    from shipeasy.core import configure, Client
    from shipeasy import flags, errors      # or: import shipeasy.flags, shipeasy.errors

    configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[flags, errors])

The six modules: ``shipeasy.flags`` (flags, configs, kill switches),
``shipeasy.experiments`` (universes, assign, exposures), ``shipeasy.events``
(track), ``shipeasy.errors`` (see()), ``shipeasy.i18n`` (t, formatters, i18n
tags) and ``shipeasy.bug_reports`` (public bug / feature intake).

Unlike ``shipeasy.configure`` (the full entry, every module by default), this
``configure`` starts only what ``modules=`` lists; with no list it starts none
and warns once. ``configure_for_testing`` / ``configure_for_offline`` default to
every module whose entry you imported. A read whose module is not configured
never raises: it warns once and returns the not-ready default.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from . import _client
from ._assignment import Assignment
from ._client import (
    AttributesFn,
    Client,
    Engine,
    bootstrap_script_tag,
    clear_overrides,
    configure_for_offline,
    configure_for_testing,
    devtools_script_tag,
    get_global_engine,
    on_change,
    reset_global,
)
from ._detail import (
    CLIENT_NOT_READY,
    DEFAULT,
    FLAG_NOT_FOUND,
    OFF,
    OVERRIDE,
    RULE_MATCH,
    FlagDetail,
)
from ._env import is_production_env
from ._request_overrides import request_overrides
from ._version import SDK_VERSION
from .middleware import AnonIdASGIMiddleware, AnonIdMiddleware


def configure(
    api_key: str,
    *,
    modules: Optional[Iterable[Any]] = None,
    attributes: Optional[AttributesFn] = None,
    init: bool = True,
    poll: bool = False,
    **engine_opts: Any,
) -> Engine:
    """Configure Shipeasy with an explicit module list — the modular entry.

    ``modules`` lists the modules to start: module entries
    (``from shipeasy import flags`` → ``modules=[flags]``) or their names
    (``modules=["flags", "errors"]`` imports them for you). Only listed modules
    fetch, poll and answer. With no list nothing is started and the SDK warns
    once, naming the module entries you imported; ``modules=[]`` is taken as
    deliberate and stays quiet.

    Every other argument is :func:`shipeasy.configure`'s: ``attributes``,
    ``init`` / ``poll`` and the engine options (``base_url``, ``env``,
    ``is_network_enabled``, ``disable_telemetry``, ``private_attributes``,
    ``sticky_store``, ``log_level``, ``client_key``, ``profile`` …).
    First-config-wins.
    """
    return _client._configure(
        api_key,
        modules=modules,
        default="none",
        attributes=attributes,
        init=init,
        poll=poll,
        engine_opts=engine_opts,
    )


__all__ = [
    "configure",
    "configure_for_testing",
    "configure_for_offline",
    "Client",
    "AttributesFn",
    "on_change",
    "clear_overrides",
    "bootstrap_script_tag",
    "devtools_script_tag",
    "get_global_engine",
    "reset_global",
    "request_overrides",
    "is_production_env",
    "AnonIdMiddleware",
    "AnonIdASGIMiddleware",
    "Assignment",
    "FlagDetail",
    "CLIENT_NOT_READY",
    "FLAG_NOT_FOUND",
    "OFF",
    "OVERRIDE",
    "RULE_MATCH",
    "DEFAULT",
    "SDK_VERSION",
]
