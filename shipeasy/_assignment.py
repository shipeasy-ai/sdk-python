"""The ``Assignment`` result type of ``universe(name).assign()``.

Core (a return TYPE, not logic): ``Client.universe(name).assign()`` hands back a
not-enrolled ``Assignment`` when the experiments module is not configured, so
the class must be loadable without the experiments code.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional


class Assignment:
    """The result of ``universe(name).assign(user)`` — a user's standing in a
    universe. A universe is a mutual-exclusion pool, so a unit lands in **at most
    one** experiment. Never throws: an un-enrolled unit still resolves ``get()``
    to the universe defaults (or your fallback).

    Exposure is logged **on read** (spec step 7): the single exposure fires the
    first time an enrolled unit's param is actually read via ``get()``, not at
    ``assign()`` time — so an assignment that is computed but never read logs
    nothing. Deduped per process; the durable per-(unit, experiment, group) dedup
    lives server-side. Pass ``exposure=False`` to read without logging (peek).
    """

    __slots__ = ("name", "group", "_params", "_on_expose", "_exposed")

    def __init__(
        self,
        name: Optional[str],
        group: Optional[str],
        # Already merged (universeDefaults ⊕ variantOverride) when enrolled;
        # defaults-only (or {}) when not.
        params: Optional[Mapping[str, Any]],
        # Fires the single exposure the first time an enrolled param is read.
        # ``None`` when not enrolled (nothing to expose). Deduped downstream.
        on_expose: Optional[Callable[[], None]] = None,
    ) -> None:
        self.name = name
        self.group = group
        self._params: Dict[str, Any] = dict(params) if params else {}
        self._on_expose = on_expose
        self._exposed = False

    @property
    def enrolled(self) -> bool:
        """True iff the unit is enrolled in an experiment in this universe.
        Reading it does NOT log an exposure (only ``get()`` of a param does)."""
        return self.group is not None

    def get(self, field: str, fallback: Any = None, *, exposure: bool = True) -> Any:
        """Read a resolved param: the assigned variant's override, else the
        universe default, else ``fallback``. Works even when not enrolled (the
        variant layer is absent, so you get ``universeDefault ?? fallback``). The
        first enrolled read logs the single exposure; pass ``exposure=False`` to
        suppress it (peek)."""
        # On-read exposure: the first param read of an enrolled assignment logs
        # one exposure, unless the caller opted out with ``exposure=False``.
        if exposure and not self._exposed and self._on_expose is not None:
            self._exposed = True
            self._on_expose()
        if field in self._params:
            return self._params[field]
        return fallback

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Assignment(name={self.name!r}, group={self.group!r})"
