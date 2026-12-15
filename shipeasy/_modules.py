"""The module registry — what makes the SDK modular. CORE.

The SDK is one core plus six modules, each its own import:

    from shipeasy.core import configure, Client
    from shipeasy import flags, errors      # imports shipeasy.flags / shipeasy.errors

    configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[flags, errors])

Each module's entry file (``shipeasy/flags.py`` …) registers its feature class
here when it is imported. Core never imports a module at import time; it
imports one only when ``configure`` is asked to start it (``modules=["flags"]``
or the full ``shipeasy.configure`` default of every module).

A call into a module that is not configured never raises: it logs ONE warning
per (module, API) naming the module to add, then returns the same default as a
client that has not fetched yet. Test helpers (``override_flag`` …) raise
instead — see :func:`require`.
"""

from __future__ import annotations

import importlib
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import _logging as _log

# Canonical names, shared with every other Shipeasy SDK, in start order.
NAMES: Tuple[str, ...] = ("errors", "i18n", "experiments", "flags", "bug_reports", "events")

_registry: Dict[str, Any] = {}
_warned: set = set()
_lock = threading.Lock()


def register(feature_cls: Any) -> Any:
    """Called by each module's entry file once its code is imported."""
    name = getattr(feature_cls, "name", None)
    if name not in NAMES:
        raise ValueError(f"unknown Shipeasy module {name!r}")
    with _lock:
        _registry[name] = feature_cls
    return feature_cls


def loaded_names() -> List[str]:
    """The modules whose entry has been imported, in canonical order."""
    with _lock:
        return [n for n in NAMES if n in _registry]


def feature_class(name: str) -> Any:
    """The registered feature class for ``name``, importing its entry
    (``shipeasy.<name>``) on demand."""
    with _lock:
        cls = _registry.get(name)
    if cls is None:
        importlib.import_module(f"shipeasy.{name}")
        with _lock:
            cls = _registry[name]
    return cls


def name_of(entry: Any) -> Optional[str]:
    """The canonical name of one ``modules=`` entry: a module entry
    (``shipeasy.flags``, which carries ``SHIPEASY_MODULE``) or its name
    (``"flags"``, ``"bug-reports"``). ``None`` when it names nothing we know."""
    name = getattr(entry, "SHIPEASY_MODULE", None)
    if name is None and isinstance(entry, str):
        name = entry.strip().lower().replace("-", "_")
    return name if name in NAMES else None


def resolve(entries: Iterable[Any]) -> List[str]:
    """Resolve a ``modules=`` list to canonical names (deduped, canonical
    order). An entry that is not a module is dropped with a warning — never an
    exception."""
    names: List[str] = []
    for entry in entries:
        name = name_of(entry)
        if name is None:
            _log.warn(
                "configure(modules=...): %r is not a Shipeasy module — ignored (known: %s)",
                entry,
                ", ".join(NAMES),
            )
            continue
        if name not in names:
            names.append(name)
    return [n for n in NAMES if n in names]


def warn_unlisted() -> None:
    """Core ``configure()`` was called with no ``modules=`` list: it starts no
    module. Say so once, naming the module entries already imported."""
    unlisted = loaded_names()
    if unlisted:
        _log.warn(
            "configure() got no modules= list, so no module is started — imported but "
            "unlisted: %s. Pass modules=[%s] (or use shipeasy.configure for every module)",
            ", ".join(f"shipeasy.{n}" for n in unlisted),
            ", ".join(unlisted),
        )
    else:
        _log.warn(
            "configure() got no modules= list, so no module is started — pass "
            "modules=[...] (e.g. from shipeasy import flags; modules=[flags]), "
            "or use shipeasy.configure for every module"
        )


def warn_missing(name: str, api: str) -> None:
    """Log ONE warning per (module, API) for a call into a module that is not
    configured. ``api`` names what the caller invoked."""
    key = (name, api)
    with _lock:
        if key in _warned:
            return
        _warned.add(key)
    _log.warn(
        "%s needs the %s module, which is not configured — import shipeasy.%s and add it "
        "to configure(modules=[...]). Returning the default",
        api,
        name,
        name,
    )


def missing_error(name: str, api: str) -> RuntimeError:
    """The error a TEST HELPER raises when its module is not configured — a
    silently ignored override would hide a broken test."""
    return RuntimeError(
        f"shipeasy.{api}() needs the {name} module, which is not configured — import "
        f"shipeasy.{name} and add it to configure(modules=[...])"
    )


def reset_warnings() -> None:
    """Forget which (module, API) pairs have warned (tests; ``reset_global``)."""
    with _lock:
        _warned.clear()
