"""Message formatting for ``t()`` — the ICU MessageFormat subset every Shipeasy
renderer implements identically: sdk-ts's ``i18n.t`` (``src/client/
i18n-message.ts``, the reference), the CDN loader's ``window.i18n.t`` and the
server SDKs. The cross-renderer contract is the golden vectors in
``tests/fixtures/i18n-message-vectors.json`` (vendored byte-for-byte from the
shipeasy monorepo's ``packages/core/src/i18n/__fixtures__/`` — never edit the
copy).

::

    {{name}}                         legacy interpolation (String(value))
    {name}                           ICU simple argument (String(value))
    {n, number}                      locale number; styles: integer, percent
    {d, date} / {d, time}            locale date / time of day; styles:
                                     short, medium, long, full
    {n, plural, [offset:k] =0 {…} one {…} other {…}}
    {n, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}
    {g, select, female {…} male {…} other {…}}
    #                                inside a plural/selectordinal branch: the
                                     number (minus offset), locale-formatted

Branch bodies are messages themselves, so blocks nest. Variable VALUES are
never parsed — a value containing braces renders as-is.

Never raises. An argument whose variable is missing (``None``/absent), whose
value can't be formatted, or whose block doesn't parse (unbalanced braces,
unknown type, no matching branch and no ``other``) renders as its own source
text, verbatim. Braces that don't open an argument (``{"a":1}``, a lone ``{``)
are literal text. There is no apostrophe quoting.

"String(value)" follows JavaScript, so every SDK prints a variable the same
way: ``True`` → ``true``, ``3.0`` → ``3``, ``1e-07`` → ``1e-7``.

Numbers and dates go through the SDK's one locale formatter
(:class:`~shipeasy._i18n_format.I18nFormat`, Babel-backed with the ``[i18n]``
extra) and plural categories through :mod:`~shipeasy._i18n_plurals`.
"""

from __future__ import annotations

import datetime as _dt
import math
import re
from decimal import Decimal
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union

from . import _i18n_plurals as _plurals
from ._i18n_format import I18nFormat, _to_datetime

_LOCALE_TAG = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*")

# `{{name}}` at the cursor. ASCII word characters, like JavaScript's \w.
_LEGACY_ARG = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")
# The head of an argument: `name`, optionally `, type`, optionally `, rest`.
_ARG_HEAD = re.compile(r"\s*([A-Za-z0-9_]+)\s*(?:,\s*([A-Za-z0-9_]+)\s*(?:,(.*))?)?", re.DOTALL)

_DATE_STYLES = frozenset(("short", "medium", "long", "full"))

Number = Union[int, float, Decimal]


def message_locale(locale: Any) -> str:
    """``ru:prod`` → ``ru``; a missing or malformed tag → ``en``."""
    head = str(locale or "").split(":")[0]
    return head if _LOCALE_TAG.fullmatch(head) else "en"


def js_number(n: Number) -> str:
    """``String(n)`` as JavaScript prints it: ``3.0`` → ``"3"``,
    ``1e-07`` → ``"1e-7"``, ``1e21`` → ``"1e+21"``."""
    if isinstance(n, int):
        return str(n)
    if isinstance(n, Decimal):
        if not n.is_finite():
            return js_number(float(n))
        if n == n.to_integral_value():
            return str(int(n))
        return format(n.normalize(), "f")
    if math.isnan(n):
        return "NaN"
    if math.isinf(n):
        return "Infinity" if n > 0 else "-Infinity"
    if n == 0:
        return "0"
    if n == math.floor(n) and abs(n) < 1e21:
        return str(int(n))
    r = repr(n)
    if "e" not in r:
        return r
    mantissa, exp_s = r.split("e")
    exp = int(exp_s)
    if -7 < exp < 21:
        # JS switches to exponent form below 1e-6 and from 1e21 up; Python
        # already does below 1e-4 and from 1e16 up.
        return format(Decimal(r), "f")
    return f"{mantissa}e{'+' if exp > 0 else '-'}{abs(exp)}"


def js_string(v: Any) -> str:
    """``String(v)`` with JavaScript's spelling of booleans and numbers."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float, Decimal)):
        return js_number(v)
    return str(v)


def _to_number(v: Any) -> Optional[Number]:
    """A finite number from a number or a numeric string (``Number(s)``),
    else None. ``True`` is not a number."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, Decimal):
        # A double, like every other renderer (and so `n - offset` mixes).
        return float(v) if v.is_finite() and math.isfinite(float(v)) else None
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, str):
        s = v.strip()
        if not s or "_" in s:  # Python accepts 1_000; JavaScript doesn't
            return None
        try:
            f = float(s)
        except ValueError:
            if s[:2].lower() in ("0x", "0o", "0b"):
                try:
                    return int(s, 0)
                except ValueError:
                    return None
            return None
        return f if math.isfinite(f) else None
    return None


def _to_date(v: Any) -> Optional[_dt.datetime]:
    """A datetime from a ``datetime`` / ``date``, epoch MILLISECONDS (the
    cross-SDK message contract, like JavaScript's ``Date``) or an ISO 8601
    string; None when it isn't a date."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        try:
            if not math.isfinite(v):
                return None
            return _dt.datetime.fromtimestamp(float(v) / 1000.0, tz=_dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(v, (_dt.datetime, _dt.date, str)):
        return _to_datetime(v)
    return None


def _read_braced(s: str, open_idx: int) -> Optional[Tuple[str, int]]:
    """The inner text of the balanced ``{…}`` at ``open_idx`` and the index just
    past its closing brace, or None if unbalanced."""
    depth = 0
    for i in range(open_idx, len(s)):
        ch = s[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[open_idx + 1 : i], i + 1
    return None


def _parse_branches(spec: str, allow_offset: bool) -> Optional[Tuple[Dict[str, str], Number]]:
    """``selector {body}`` pairs of a plural/select block, or None if malformed."""
    branches: Dict[str, str] = {}
    offset: Number = 0
    i = 0
    n = len(spec)
    while i < n:
        while i < n and spec[i].isspace():
            i += 1
        if i >= n:
            break
        sel_start = i
        while i < n and spec[i] != "{" and not spec[i].isspace():
            i += 1
        selector = spec[sel_start:i]
        if allow_offset and not branches and selector.startswith("offset:"):
            raw = selector[7:]
            k = 0 if raw == "" else _to_number(raw)  # Number("") is 0
            if k is None:
                return None
            offset = k
            continue
        while i < n and spec[i].isspace():
            i += 1
        br = _read_braced(spec, i) if i < n and spec[i] == "{" else None
        if not selector or br is None:
            return None
        branches.setdefault(selector, br[0])
        i = br[1]
    return (branches, offset) if branches else None


class _Ctx:
    __slots__ = ("vars", "locale", "_fmt")

    def __init__(self, variables: Mapping[str, Any], locale: str) -> None:
        self.vars = variables
        self.locale = locale
        self._fmt: Optional[I18nFormat] = None

    def fmt(self) -> I18nFormat:
        if self._fmt is None:
            self._fmt = I18nFormat(self.locale)
        return self._fmt

    def get(self, name: str) -> Any:
        try:
            return self.vars.get(name)
        except Exception:  # noqa: BLE001 — a hostile mapping is "missing"
            return None


def _render_arg(body: str, source: str, ctx: _Ctx, pound: Optional[str]) -> Optional[str]:
    head = _ARG_HEAD.fullmatch(body)
    if head is None:
        return None  # not an argument: the caller treats `{` as text
    name, typ, rest = head.group(1), head.group(2), head.group(3)
    v = ctx.get(name)
    if v is None:
        return source
    style = (rest or "").strip()
    if typ is None:
        return js_string(v) if rest is None else source
    if typ == "number":
        n = _to_number(v)
        if n is None:
            return source
        if style == "integer":
            return ctx.fmt()._integer(n)
        if style == "percent":
            return ctx.fmt()._percent(n)
        return ctx.fmt().number(n)
    if typ in ("date", "time"):
        d = _to_date(v)
        if d is None:
            return source
        s = style if style in _DATE_STYLES else None
        return ctx.fmt().date(d, s) if typ == "date" else ctx.fmt().time(d, s)
    if typ in ("plural", "selectordinal"):
        n = _to_number(v)
        if n is None or rest is None:
            return source
        parsed = _parse_branches(rest, typ == "plural")
        if parsed is None:
            return source
        branches, offset = parsed
        shown = n - offset  # type: ignore[operator]
        cat_of: Callable[[Any, Any], str] = (
            _plurals.category if typ == "plural" else _plurals.ordinal_category
        )
        chosen = branches.get(f"={js_number(n)}")
        if chosen is None:
            chosen = branches.get(cat_of(ctx.locale, shown))
        if chosen is None:
            chosen = branches.get("other")
        if chosen is None:
            return source
        return _render(chosen, ctx, ctx.fmt().number(shown))
    if typ == "select":
        if rest is None:
            return source
        parsed = _parse_branches(rest, False)
        if parsed is None:
            return source
        branches = parsed[0]
        chosen = branches.get(js_string(v))
        if chosen is None:
            chosen = branches.get("other")
        if chosen is None:
            return source
        return _render(chosen, ctx, pound)
    return source


def _render(s: str, ctx: _Ctx, pound: Optional[str]) -> str:
    out = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "#" and pound is not None:
            out.append(pound)
            i += 1
            continue
        if ch != "{":
            # Copy the run of plain text up to the next special character.
            j = i + 1
            while j < n and s[j] != "{" and not (s[j] == "#" and pound is not None):
                j += 1
            out.append(s[i:j])
            i = j
            continue
        legacy = _LEGACY_ARG.match(s, i)
        if legacy is not None:
            v = ctx.get(legacy.group(1))
            out.append(legacy.group(0) if v is None else js_string(v))
            i = legacy.end()
            continue
        block = _read_braced(s, i)
        rendered = _render_arg(block[0], s[i : block[1]], ctx, pound) if block else None
        if block is not None and rendered is not None:
            out.append(rendered)
            i = block[1]
        else:
            out.append("{")
            i += 1
    return "".join(out)


def format_message(message: Any, variables: Optional[Mapping[str, Any]], locale: Any) -> str:
    """Format one message: interpolate ``{{name}}`` / ``{name}`` and expand ICU
    number/date/time/plural/selectordinal/select arguments for ``locale`` (a
    BCP 47 tag or a ``<locale>:<env>`` profile name). Never raises — on an
    internal failure the message comes back unformatted."""
    text = str(message)
    if "{" not in text:
        return text
    try:
        return _render(text, _Ctx(variables or {}, message_locale(locale)), None)
    except Exception:  # noqa: BLE001 — e.g. RecursionError on absurd nesting
        return text
