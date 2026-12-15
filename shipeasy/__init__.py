"""Shipeasy server SDK for Python.

Two ways in:

- **Full entry** — ``import shipeasy``: every public name below, every module
  started by ``shipeasy.configure`` (the behaviour from before modules existed).
- **Modular** — ``from shipeasy.core import configure, Client`` plus only the
  modules you use (``from shipeasy import flags, errors``), listed in
  ``configure(..., modules=[flags, errors])``. Nothing else is imported.

This file is deliberately light: ``import shipeasy.flags`` runs it first, so it
must not load any module. The full-entry names resolve lazily (PEP 562
``__getattr__``) from ``shipeasy._barrel`` on first access — ``import shipeasy``
followed by ``shipeasy.configure(...)`` / ``shipeasy.Client`` / ``from shipeasy
import see`` works exactly as before.
"""

from __future__ import annotations

import importlib
from typing import Any

from ._version import SDK_VERSION

__version__ = SDK_VERSION

# Public submodules reachable as ``shipeasy.<name>`` without an explicit import.
_SUBMODULES = frozenset(
    {"core", "flags", "experiments", "events", "errors", "i18n", "bug_reports"}
)

__all__ = [
    "Engine",
    "Client",
    "is_production_env",
    "configure",
    "configure_for_testing",
    "configure_for_offline",
    "override_flag",
    "override_config",
    "override_experiment",
    "clear_overrides",
    "on_change",
    "i18n_script_tag",
    "i18n_head_tags",
    "i18n_inline_data",
    "i18n_locale",
    "i18n_format",
    "I18nFormat",
    "t",
    "bootstrap_script_tag",
    "devtools_script_tag",
    "get_global_engine",
    "reset_global",
    "AttributesFn",
    "ExperimentResult",
    "Assignment",
    "FlagDetail",
    "CLIENT_NOT_READY",
    "FLAG_NOT_FOUND",
    "OFF",
    "OVERRIDE",
    "RULE_MATCH",
    "DEFAULT",
    "murmur3",
    "StickyBucketStore",
    "InMemoryStickyStore",
    "StickyEntry",
    "AnonIdMiddleware",
    "AnonIdASGIMiddleware",
    "request_overrides",
    "Violation",
    "see",
    "see_violation",
    "control_flow_exception",
    "add_extras",
    "clear_extras",
    "set_default_client",
]

_BARREL_NAMES = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name in _BARREL_NAMES:
        barrel = importlib.import_module("._barrel", __name__)
        # Bind every full-entry name at once so later lookups skip this hook.
        g = globals()
        for n in __all__:
            g[n] = getattr(barrel, n)
        return g[name]
    if name in _SUBMODULES:
        return importlib.import_module(f".{name}", __name__)
    # Anything else (including private submodules during `from shipeasy import
    # _x`) is a plain miss — never a reason to load the barrel.
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list:
    return sorted(set(globals()) | set(__all__) | _SUBMODULES)
