"""Locale-bound formatters — ``shipeasy.i18n_format(profile).date(...)`` and
friends, the server-side counterpart of sdk-ts's ``i18n.format``.

Copy rendered in Russian must come with Russian dates, numbers and lists, not
the server's default locale (shipeasy #743). The formatter is bound to the
profile's locale (``shipeasy.i18n_locale(profile)``).

Locale data comes from ``babel`` when it is importable (``pip install
"shipeasy[i18n]"``). Without it every method still works and renders a
locale-neutral fallback (ISO dates, 24h times, ``1,234.5`` numbers, ``EUR
10.00``, English list/relative words) — the base SDK never forces a dependency
for a formatter.

Never raises: a malformed locale falls back to English data, an unparseable
date renders as ``"Invalid Date"`` (what ``Date#toLocaleString`` returns in
sdk-ts), and any other failure degrades to the neutral rendering, so a bad
value in one table cell can't take a whole render down.
"""

from __future__ import annotations

import datetime as _dt
import functools
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Optional, Tuple, Union

from . import _logging as _log

try:  # Optional extra — every use below checks for None first.
    from babel import Locale as _BabelLocale
    from babel import dates as _bdates
    from babel import numbers as _bnumbers
    from babel import lists as _blists
except Exception:  # noqa: BLE001 — ImportError, or a broken install
    _BabelLocale = None  # type: ignore[assignment,misc]
    _bdates = _bnumbers = _blists = None  # type: ignore[assignment]

INVALID_DATE = "Invalid Date"

DateInput = Union[_dt.datetime, _dt.date, int, float, str]

# Largest unit first; a date is shown in the first unit its distance reaches one
# of — the same table as sdk-ts (a "month" is 30 days, a "year" 365).
_RELATIVE_UNITS: Tuple[Tuple[str, float], ...] = (
    ("year", 365 * 24 * 3600.0),
    ("month", 30 * 24 * 3600.0),
    ("week", 7 * 24 * 3600.0),
    ("day", 24 * 3600.0),
    ("hour", 3600.0),
    ("minute", 60.0),
    ("second", 1.0),
)
_UNITS = {"year", "quarter", "month", "week", "day", "hour", "minute", "second"}

# Profiles are named `<locale>:<env>` (`ru:prod`, `pt-BR:staging`), so the
# profile says which language it serves. Same rule as sdk-ts's
# `localeFromProfile`, the CDN loader and core's i18nLocaleFromProfile: a name
# whose head isn't a BCP 47-shaped tag (a custom `marketing` profile) names no
# locale.
_LOCALE_TAG = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


def locale_from_profile(profile: Optional[str]) -> Optional[str]:
    """``"ru:prod"`` → ``"ru"``, ``"pt-BR:staging"`` → ``"pt-BR"``,
    ``"marketing"`` → ``None``."""
    head = str(profile or "").split(":")[0]
    return head if _LOCALE_TAG.match(head) else None


def babel_available() -> bool:
    """True when ``babel`` is importable (the ``[i18n]`` extra)."""
    return _BabelLocale is not None


@functools.lru_cache(maxsize=64)
def _babel_locale(locale: str) -> Any:
    """Babel ``Locale`` for a BCP 47 tag, degrading ``pt-XX`` → ``pt`` → ``en``.
    Cached: parsing is the expensive part and call sites format in loops."""
    assert _BabelLocale is not None
    tag = (locale or "en").replace("-", "_")
    for candidate in (tag, tag.split("_")[0], "en"):
        try:
            return _BabelLocale.parse(candidate)
        except Exception:  # noqa: BLE001 — UnknownLocaleError, ValueError
            continue
    return _BabelLocale.parse("en")


def _tzinfo(tz: Any) -> Optional[_dt.tzinfo]:
    if tz is None or isinstance(tz, _dt.tzinfo):
        return tz
    if isinstance(tz, str):
        if tz.upper() in ("UTC", "Z"):
            return _dt.timezone.utc
        from zoneinfo import ZoneInfo  # 3.9+

        return ZoneInfo(tz)
    raise TypeError(f"tz must be a tzinfo or IANA name, got {type(tz).__name__}")


def _to_datetime(value: Any, tz: Any = None) -> Optional[_dt.datetime]:
    """Coerce an input to a datetime, or None when it isn't a date.

    Numbers are POSIX timestamps in SECONDS (``time.time()``), the Python
    convention — not sdk-ts's milliseconds. ISO strings may end in ``Z``.
    A ``tz`` converts aware values and labels naive ones as UTC first.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, _dt.datetime):
        d = value
    elif isinstance(value, _dt.date):
        d = _dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, (int, float, Decimal)):
        if not math.isfinite(value):
            return None
        d = _dt.datetime.fromtimestamp(float(value), tz=_dt.timezone.utc)
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            d = _dt.datetime.fromisoformat(s)
        except ValueError:
            return None
    else:
        return None
    zone = _tzinfo(tz)
    if zone is not None:
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
        d = d.astimezone(zone)
    return d


def _num(value: Any) -> Optional[Union[int, float, Decimal]]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, Decimal)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ---- locale-neutral fallbacks ------------------------------------------------


def _neutral_number(v: Any, max_fraction: int = 3) -> str:
    try:
        if isinstance(v, int) or (isinstance(v, (float, Decimal)) and v == int(v)):
            return f"{int(v):,}"
        s = f"{float(v):,.{max_fraction}f}"
        return s.rstrip("0").rstrip(".") if "." in s else s
    except Exception:  # noqa: BLE001
        return str(v)


def _neutral_list(items: list, type: str) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if type == "unit":
        return ", ".join(items)
    word = "or" if type == "disjunction" else "and"
    return f"{', '.join(items[:-1])} {word} {items[-1]}"


_EN_AUTO = {
    "day": {-1: "yesterday", 0: "today", 1: "tomorrow"},
    "second": {0: "now"},
    "minute": {0: "this minute"},
    "hour": {0: "this hour"},
}
for _u in ("year", "quarter", "month", "week"):
    _EN_AUTO[_u] = {-1: f"last {_u}", 0: f"this {_u}", 1: f"next {_u}"}


def _neutral_relative(amount: float, unit: str, numeric: str) -> str:
    if numeric == "auto" and amount == int(amount):
        word = _EN_AUTO.get(unit, {}).get(int(amount))
        if word:
            return word
    n = abs(amount)
    label = unit if n == 1 else unit + "s"
    shown = _neutral_number(n)
    # -0 reads as past, like Intl.
    if amount < 0 or math.copysign(1.0, amount) < 0:
        return f"{shown} {label} ago"
    return f"in {shown} {label}"


def _round_half_up(value: Any, places: int) -> Optional[Decimal]:
    """``value`` rounded to ``places`` decimals, halves away from zero (Intl's
    default ``halfExpand``; babel rounds half-even). None for a non-number."""
    n = _num(value)
    if n is None:
        return None
    try:
        d = n if isinstance(n, Decimal) else Decimal(str(n))
        return d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except Exception:  # noqa: BLE001 — InvalidOperation on a huge exponent
        return None


def _js_round(x: float) -> int:
    # Math.round: halves go toward +infinity (-2.5 → -2), unlike Python's round().
    return int(math.floor(x + 0.5))


class I18nFormat:
    """Formatters bound to one locale. Get one from
    ``shipeasy.i18n_format(profile)``; every method returns a string and never
    raises."""

    __slots__ = ("locale",)

    def __init__(self, locale: Optional[str] = None) -> None:
        self.locale = locale or "en"

    def __repr__(self) -> str:
        return f"I18nFormat(locale={self.locale!r})"

    def _bl(self) -> Any:
        return _babel_locale(self.locale) if _BabelLocale is not None else None

    def date(self, value: DateInput, format: Optional[str] = None, *, tz: Any = None) -> str:
        """A calendar date. Default: the locale's short numeric date
        (``12/11/2026`` en, ``11.12.2026`` ru). ``format`` is ``"short"`` |
        ``"medium"`` | ``"long"`` | ``"full"`` or a CLDR pattern (``"d MMM y"``).
        ``tz`` (tzinfo or IANA name) converts before formatting."""
        try:
            d = _to_datetime(value, tz)
        except Exception:  # noqa: BLE001 — a bad tz
            d = _to_datetime(value)
        if d is None:
            return INVALID_DATE
        try:
            bl = self._bl()
            if bl is not None:
                if format is None:
                    try:
                        return _bdates.format_skeleton("yMd", d, locale=bl)
                    except Exception:  # noqa: BLE001 — very old babel
                        return _bdates.format_date(d, "short", locale=bl)
                return _bdates.format_date(d, format, locale=bl)
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.date fell back: %s", e)
        return d.date().isoformat()

    def time(self, value: DateInput, format: Optional[str] = None, *, tz: Any = None) -> str:
        """Time of day. Default: hour + minute in the locale (``12:00 PM`` en,
        ``12:00`` ru). ``format`` as in :meth:`date`."""
        try:
            d = _to_datetime(value, tz)
        except Exception:  # noqa: BLE001
            d = _to_datetime(value)
        if d is None:
            return INVALID_DATE
        try:
            bl = self._bl()
            if bl is not None:
                # Pass the value's own zone so babel renders the wall-clock time
                # the caller holds instead of re-zoning it.
                return _bdates.format_time(d, format or "short", tzinfo=d.tzinfo, locale=bl)
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.time fell back: %s", e)
        return d.strftime("%H:%M")

    def number(self, value: Any, format: Optional[str] = None) -> str:
        """A decimal number (``1 234 567,5`` ru). ``format`` is an optional CLDR
        number pattern (``"#,##0.00"``). Non-numbers render as ``"NaN"``, like
        ``Intl.NumberFormat``."""
        n = _num(value)
        if n is None:
            return "NaN"
        try:
            bl = self._bl()
            if bl is not None:
                return _bnumbers.format_decimal(n, format=format, locale=bl)
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.number fell back: %s", e)
        return _neutral_number(n)

    def _integer(self, value: Any) -> str:
        """:meth:`number` with no fraction, rounding halves away from zero like
        ``Intl.NumberFormat`` (``1234.5`` → ``1,235``) — backs ICU
        ``{n, number, integer}``."""
        r = _round_half_up(value, 0)
        return "NaN" if r is None else self.number(int(r))

    def _percent(self, value: Any) -> str:
        """``0.25`` → ``25%`` (``25 %`` de) — backs ICU
        ``{n, number, percent}``. No fraction, halves away from zero, like
        ``Intl.NumberFormat({style: "percent"})``."""
        r = _round_half_up(value, 2)  # 0.255 → 0.26 → 26%
        if r is None:
            return "NaN"
        try:
            bl = self._bl()
            if bl is not None:
                return _bnumbers.format_percent(r, locale=bl)
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.percent fell back: %s", e)
        return _neutral_number(r * 100) + "%"

    def currency(self, value: Any, currency: str, format: Optional[str] = None) -> str:
        """A money amount in ISO 4217 ``currency`` (``10,00 €`` ru, ``€10.00``
        en). ``format`` is an optional CLDR currency pattern."""
        n = _num(value)
        code = str(currency or "").upper()
        if n is None:
            return "NaN"
        try:
            bl = self._bl()
            if bl is not None and code:
                return _bnumbers.format_currency(n, code, format=format, locale=bl)
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.currency fell back: %s", e)
        try:
            return f"{code} {float(n):,.2f}".strip()
        except Exception:  # noqa: BLE001
            return f"{code} {n}".strip()

    def list(self, items: Iterable[Any], type: str = "conjunction", style: str = "long") -> str:
        """Join items the locale's way. ``type`` is ``"conjunction"`` (default:
        ``a, b and c``), ``"disjunction"`` (``a or b``) or ``"unit"``; ``style``
        is ``"long"`` | ``"short"`` | ``"narrow"``."""
        try:
            seq = [str(x) for x in items]
        except Exception:  # noqa: BLE001 — not iterable
            return str(items)
        try:
            bl = self._bl()
            if bl is not None and seq:
                base = {"conjunction": "standard", "disjunction": "or", "unit": "unit"}.get(type, "standard")
                styles = [base if style == "long" else f"{base}-{style}", base]
                for st in styles:
                    try:
                        return _blists.format_list(seq, style=st, locale=bl)
                    except TypeError:  # babel without the style argument
                        return _blists.format_list(seq, locale=bl)
                    except Exception:  # noqa: BLE001 — style this locale lacks
                        continue
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.list fell back: %s", e)
        return _neutral_list(seq, type)

    def relative(
        self,
        value: Any,
        unit: Optional[str] = None,
        *,
        now: Any = None,
        numeric: str = "auto",
        style: str = "long",
    ) -> str:
        """``"3 days ago"`` / ``"in 2 hours"`` in the locale.

        Pass a date (the unit is picked from its distance to ``now``, default the
        current time) or an amount with ``unit`` (``relative(-3, "day")``).
        ``numeric="auto"`` (default) words what it can — a day back reads
        ``"yesterday"``; ``numeric="always"`` keeps the number. ``style`` is
        ``"long"`` | ``"short"`` | ``"narrow"``."""
        try:
            if unit is not None:
                # Intl accepts plurals ("days") too.
                u = str(unit).lower()
                if u not in _UNITS and u.endswith("s"):
                    u = u[:-1]
                if u not in _UNITS:
                    return str(value)
                amount = _num(value)
                if amount is None:
                    return str(value)
                amount = float(amount)
            else:
                target = _to_datetime(value)
                ref = _dt.datetime.now(_dt.timezone.utc) if now is None else _to_datetime(now)
                if target is None or ref is None:
                    return INVALID_DATE
                # Naive and aware can't subtract; read naive as UTC.
                if target.tzinfo is None:
                    target = target.replace(tzinfo=_dt.timezone.utc)
                if ref.tzinfo is None:
                    ref = ref.replace(tzinfo=_dt.timezone.utc)
                diff = (target - ref).total_seconds()
                u, amount = "second", 0.0
                for name, secs in _RELATIVE_UNITS:
                    if abs(diff) >= secs or name == "second":
                        u, amount = name, float(_js_round(diff / secs))
                        break
            return self._relative(amount, u, numeric, style)
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.relative failed: %s", e)
            return str(value)

    def _relative(self, amount: float, unit: str, numeric: str, style: str) -> str:
        try:
            bl = self._bl()
            if bl is not None:
                fields = bl._data["date_fields"]
                key = unit if style == "long" else f"{unit}-{style}"
                entry = fields[key] if key in fields else fields[unit]
                if numeric == "auto" and amount == int(amount):
                    word = dict(entry.get("relative", {})).get(int(amount))
                    if word:
                        return word
                past = amount < 0 or math.copysign(1.0, amount) < 0
                patterns = entry["past" if past else "future"]
                n = abs(amount)
                shown_n: Union[int, float] = int(n) if n == int(n) else n
                pattern = patterns.get(bl.plural_form(shown_n)) or patterns.get("other")
                if pattern:
                    return pattern.replace("{0}", _bnumbers.format_decimal(shown_n, locale=bl))
        except Exception as e:  # noqa: BLE001
            _log.debug("i18n_format.relative fell back: %s", e)
        return _neutral_relative(amount, unit, numeric)
