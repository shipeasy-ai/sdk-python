"""see() wire format + per-request error context — CORE.

The pieces of the see() machinery that core itself needs, split out of the
errors module (``_see``) so ``shipeasy.core`` can load without it:

- ``build_see_event`` / ``SeeLimiter`` / ``Violation`` / ``sanitize_extras`` —
  the ``type:"error"`` wire event. The SDK's own internal error reporting
  (``_internal_report``, core) ships this format too.
- the per-request ambient-extras buffer and the ``X-SE-Correlation`` token —
  ContextVars the core WSGI/ASGI/Django middleware binds and clears per request.
- the default engine backing the package-level ``see()`` functions.

The public see() family (``see`` / ``see_violation`` / ``control_flow_exception``
/ ``add_extras``) and the fluent chains are the errors module
(``shipeasy.errors``, implemented in ``_see``).
"""

from __future__ import annotations

import contextvars
import re
import threading
import time
import traceback
from typing import Any, Callable, Mapping, Optional


# ---- Limits (mirror core.ts; kept in sync with the worker's /collect) ----
SEE_MAX_MESSAGE = 500
SEE_MAX_STACK = 8000
SEE_MAX_SUBJECT = 200
SEE_MAX_EXTRA_VALUE = 200
SEE_MAX_EXTRA_KEYS = 20
SEE_DEDUP_WINDOW_MS = 30_000
SEE_MAX_PER_PROCESS = 25

# Default consequence parts when a chain omits them.
_DEFAULT_SUBJECT = "app"
_DEFAULT_OUTCOME = "hit an error"

# Marker attribute stamped onto an exception by control_flow_exception().


def _truncate(s: str, limit: int) -> str:
    return s if len(s) <= limit else s[:limit]


def sanitize_extras(
    extras: Optional[Mapping[str, Any]],
) -> Optional[dict]:
    """Drop None values, keep only str/finite-number/bool, truncate strings to
    200 chars, cap at 20 keys (insertion order). Returns None if nothing kept.
    """
    if not extras or not isinstance(extras, Mapping):
        return None
    out: dict[str, Any] = {}
    n = 0
    for k, v in extras.items():
        if v is None:
            continue
        if n >= SEE_MAX_EXTRA_KEYS:
            break
        if isinstance(v, bool):
            out[str(k)] = v
        elif isinstance(v, str):
            out[str(k)] = _truncate(v, SEE_MAX_EXTRA_VALUE)
        elif isinstance(v, (int, float)):
            # bool already handled above; reject inf/nan
            if v != v or v in (float("inf"), float("-inf")):
                continue
            out[str(k)] = v
        else:
            continue
        n += 1
    return out or None


class Violation:
    """A non-exception problem. The name is a stable fingerprint key — put
    variable data in ``.extras()``, never in the name.
    """

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = str(name)


# ---- Wire event construction ----

# Dispatch callable: (event_dict) -> None. Bound per client.
Dispatch = Callable[[dict], None]


def build_see_event(
    problem: Any,
    subject: str,
    outcome: str,
    extras: Optional[Mapping[str, Any]],
    *,
    side: str,
    sdk_version: str,
    env: Optional[str],
    kind_override: Optional[str] = None,
    correlation_id: Optional[str] = None,
) -> dict:
    """Build the ``type:"error"`` event accepted by POST /collect.

    ``correlation_id`` is the browser's per-request ``X-SE-Correlation`` token
    (see :func:`set_correlation_id`); it is emitted only when it is well formed.
    """
    stack: Optional[str] = None
    if isinstance(problem, Violation):
        error_type = problem.name
        message = problem.name
        kind = kind_override or "violation"
    elif isinstance(problem, BaseException):
        error_type = type(problem).__name__ or "Error"
        message = str(problem) or error_type
        try:
            stack = "".join(
                traceback.format_exception(type(problem), problem, problem.__traceback__)
            ).strip() or None
        except Exception:  # noqa: BLE001
            stack = None
        kind = kind_override or "caught"
    else:
        error_type = "Error"
        message = problem if isinstance(problem, str) else repr(problem)
        kind = kind_override or "caught"

    ev: dict = {
        "type": "error",
        "kind": kind,
        "error_type": _truncate(str(error_type), SEE_MAX_SUBJECT),
        "message": _truncate(str(message), SEE_MAX_MESSAGE),
        "subject": _truncate(str(subject), SEE_MAX_SUBJECT),
        "outcome": _truncate(str(outcome), SEE_MAX_SUBJECT),
        "side": side,
        "sdk_version": sdk_version,
        "ts": int(time.time() * 1000),
    }
    if stack:
        ev["stack"] = _truncate(stack, SEE_MAX_STACK)
    clean = sanitize_extras(extras)
    if clean:
        ev["extras"] = clean
    if env:
        ev["env"] = env
    corr = clean_correlation_id(correlation_id)
    if corr:
        ev["correlation_id"] = corr
    return ev


# ---- Spam limiter (mirror SeeLimiter) ----


def _top_stack_line(stack: Optional[str]) -> str:
    if not stack:
        return ""
    for line in stack.splitlines():
        s = line.strip()
        if s.startswith("File ") or s.startswith("at ") or "line " in s:
            return s[:200]
    return ""


class SeeLimiter:
    """Per-process spam guard: identical events within 30s collapse to one send;
    a hard cap bounds total sends. Thread-safe. The worker dedupes by
    fingerprint anyway — this only bounds network chatter from a hot loop.
    """

    def __init__(
        self,
        max_per_process: int = SEE_MAX_PER_PROCESS,
        dedup_window_ms: int = SEE_DEDUP_WINDOW_MS,
    ) -> None:
        self._max = max_per_process
        self._window = dedup_window_ms
        self._last: dict[str, int] = {}
        self._sent = 0
        self._lock = threading.Lock()

    def should_send(self, ev: dict) -> bool:
        with self._lock:
            if self._sent >= self._max:
                return False
            key = "|".join(
                [
                    str(ev.get("kind")),
                    str(ev.get("error_type")),
                    str(ev.get("message", ""))[:200],
                    _top_stack_line(ev.get("stack")),
                ]
            )
            now = int(time.time() * 1000)
            prev = self._last.get(key)
            if prev is not None and now - prev < self._window:
                return False
            self._last[key] = now
            self._sent += 1
            return True


# ---- Ambient per-request extras -------------------------------------------

# A per-request buffer of extras that merge into EVERY see() report firing later
# in the same execution context. Lets a request attach context (order id, route,
# tenant) from anywhere without threading it into the ``except`` block:
# ``shipeasy.add_extras(order_id=oid)`` here, and any subsequent ``see()`` in
# this request carries it.
#
# Backed by a ContextVar (not thread-local), so it scopes correctly under both
# threaded WSGI servers and asyncio/ASGI — concurrent requests / tasks never
# bleed. The WSGI/ASGI/Django middleware clears it at the end of each request;
# outside a request (jobs, scripts) call ``shipeasy.clear_extras`` yourself when
# a logical unit of work ends.
#
# Values are stored raw and sanitized (scalar-only, truncated, 20-key cap,
# private-attribute stripped) at build time, exactly like chained extras.
_ambient: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "shipeasy_see_ambient_extras", default=None
)


def add_ambient_extras(extras: Mapping[str, Any]) -> None:
    """Merge fields into the current context's buffer (string keys, later wins).
    Non-mapping / empty input is ignored. Never raises."""
    try:
        if not extras or not isinstance(extras, Mapping):
            return
        buf = _ambient.get()
        # Copy-on-write so a token reset by the middleware restores cleanly and
        # sibling contexts that inherited the same dict object don't see writes.
        buf = dict(buf) if buf else {}
        for k, v in extras.items():
            buf[str(k)] = v
        _ambient.set(buf)
    except Exception:  # noqa: BLE001 — never raise from context bookkeeping
        pass


def _ambient_extras() -> dict:
    """A snapshot of the current context's buffer, or {} when empty."""
    buf = _ambient.get()
    return dict(buf) if buf else {}


def clear_ambient_extras() -> None:
    """Drop the current context's buffer — and the request's correlation token —
    so neither leaks to the next request handled by this thread/task."""
    _ambient.set(None)
    _correlation.set(None)


# ---- Request correlation token (X-SE-Correlation) ---------------------------

# The browser SDK mints one token per same-origin request and sends it on the
# ``X-SE-Correlation`` header. The WSGI / ASGI / Django middleware parks it here
# for the duration of the request, so every see() fired while serving it carries
# ``correlation_id`` — the value ingest joins on to record this server exception
# as the cause of the browser's error. Same ContextVar scoping (and the same
# end-of-request clear) as the ambient extras above.
CORRELATION_HEADER = "x-se-correlation"
# The shape the collector accepts; anything else is dropped, never sent.
_CORRELATION_RE = re.compile(r"\A[A-Za-z0-9-]{8,64}\Z")

_correlation: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "shipeasy_see_correlation_id", default=None
)


def clean_correlation_id(value: Any) -> Optional[str]:
    """The token when it is well formed, else None. Never raises."""
    try:
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        s = str(value).strip()
        return s if _CORRELATION_RE.match(s) else None
    except Exception:  # noqa: BLE001
        return None


def set_correlation_id(value: Any) -> None:
    """Bind the current request's correlation token. Invalid / blank values
    clear it. Never raises."""
    _correlation.set(clean_correlation_id(value))


def current_correlation_id() -> Optional[str]:
    """The current request's correlation token, or None."""
    return _correlation.get()


# ---- Global default client ----

_default_client: Any = None
_default_lock = threading.Lock()


def set_default_client(client: Any) -> None:
    """Register the client backing the package-level ``see()`` functions.
    Called automatically when a ``Client`` is constructed (last wins)."""
    global _default_client
    with _default_lock:
        _default_client = client


def _resolve_default() -> Any:
    with _default_lock:
        return _default_client
