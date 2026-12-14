"""Plural selection for ``t()``, mirroring sdk-ts's ``i18n.t()`` and sdk-ruby's
``Shipeasy::I18n::Plurals``:

1. Suffix keys — with a numeric ``count``, ``t("q.count", count=5)`` looks up
   ``q.count.<category>`` (zero/one/two/few/many/other), then ``q.count.other``,
   then ``q.count``.
2. ICU blocks in a value — ``{count, plural, =0 {…} one {# …} other {# …}}``
   and ``{n, selectordinal, …}`` — rendered by ``_i18n_message`` with the
   category this module picks (:func:`category` / :func:`ordinal_category`).

The CLDR cardinal and ordinal rules are inlined below — a straight port of sdk-ruby's RULES
table — rather than read from ``babel``: plurals decide WHICH string a user
reads, so they must work without the optional extra and must pick the same form
every other Shipeasy SDK picks for the same locale. Any locale not in the table
uses the English rule.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any, Callable, Dict, List, Mapping, Optional

# (n, i, is_int) -> category. i = integer part of |n|; is_int = no fraction
# (CLDR ``v == 0``).
_Rule = Callable[[Any, int, bool], str]


def _one_other(_n: Any, i: int, is_int: bool) -> str:
    return "one" if is_int and i == 1 else "other"


def _other(_n: Any, _i: int, _is_int: bool) -> str:
    return "other"


def _zero_one(_n: Any, i: int, _is_int: bool) -> str:
    # fr, pt: 0 and 1 (including 1.5) are "one".
    return "one" if i in (0, 1) else "other"


def _east_slavic(_n: Any, i: int, is_int: bool) -> str:
    if not is_int:
        return "other"
    m10, m100 = i % 10, i % 100
    if m10 == 1 and m100 != 11:
        return "one"
    if 2 <= m10 <= 4 and not 12 <= m100 <= 14:
        return "few"
    return "many"


def _polish(_n: Any, i: int, is_int: bool) -> str:
    if not is_int:
        return "other"
    m10, m100 = i % 10, i % 100
    if i == 1:
        return "one"
    if 2 <= m10 <= 4 and not 12 <= m100 <= 14:
        return "few"
    return "many"


def _czech(_n: Any, i: int, is_int: bool) -> str:
    if not is_int:
        return "many"
    if i == 1:
        return "one"
    if 2 <= i <= 4:
        return "few"
    return "other"


def _arabic(_n: Any, i: int, is_int: bool) -> str:
    if not is_int:
        return "other"
    m100 = i % 100
    if i == 0:
        return "zero"
    if i == 1:
        return "one"
    if i == 2:
        return "two"
    if 3 <= m100 <= 10:
        return "few"
    if 11 <= m100 <= 99:
        return "many"
    return "other"


RULES: Dict[str, _Rule] = {
    **{
        lang: _one_other
        for lang in (
            "en", "de", "nl", "sv", "da", "nb", "no", "fi", "et", "it", "es",
            "ca", "el", "hu", "tr", "bg", "he",
        )
    },
    "fr": _zero_one,
    "pt": _zero_one,
    "ru": _east_slavic,
    "uk": _east_slavic,
    "be": _east_slavic,
    "pl": _polish,
    "cs": _czech,
    "sk": _czech,
    "ar": _arabic,
    **{lang: _other for lang in ("ja", "zh", "ko", "vi", "th", "id", "ms")},
}


# ---- ordinal (selectordinal) rules -------------------------------------------
# CLDR ordinals.xml, for every language the cardinal table covers. Ordinal rules
# test the whole value (``n = 1``), so a fraction is always "other".


def _ord_en(_n: Any, i: int, is_int: bool) -> str:
    if not is_int:
        return "other"
    m10, m100 = i % 10, i % 100
    if m10 == 1 and m100 != 11:
        return "one"
    if m10 == 2 and m100 != 12:
        return "two"
    if m10 == 3 and m100 != 13:
        return "few"
    return "other"


def _ord_one_is_1(_n: Any, i: int, is_int: bool) -> str:
    # fr, ms, vi: 1er / 2e.
    return "one" if is_int and i == 1 else "other"


def _ord_sv(_n: Any, i: int, is_int: bool) -> str:
    m10, m100 = i % 10, i % 100
    return "one" if is_int and m10 in (1, 2) and m100 not in (11, 12) else "other"


def _ord_hu(_n: Any, i: int, is_int: bool) -> str:
    return "one" if is_int and i in (1, 5) else "other"


def _ord_it(_n: Any, i: int, is_int: bool) -> str:
    return "many" if is_int and i in (11, 8, 80, 800) else "other"


def _ord_ca(_n: Any, i: int, is_int: bool) -> str:
    if not is_int:
        return "other"
    if i in (1, 3):
        return "one"
    if i == 2:
        return "two"
    if i == 4:
        return "few"
    return "other"


def _ord_uk(_n: Any, i: int, is_int: bool) -> str:
    return "few" if is_int and i % 10 == 3 and i % 100 != 13 else "other"


def _ord_be(_n: Any, i: int, is_int: bool) -> str:
    return "few" if is_int and i % 10 in (2, 3) and i % 100 not in (12, 13) else "other"


ORDINAL_RULES: Dict[str, _Rule] = {
    # Every cardinal-table language is listed; the ones not named here are
    # other-only in CLDR (de, ru, pl, ja, …).
    **{lang: _other for lang in RULES},
    "en": _ord_en,
    "fr": _ord_one_is_1,
    "ms": _ord_one_is_1,
    "vi": _ord_one_is_1,
    "sv": _ord_sv,
    "hu": _ord_hu,
    "it": _ord_it,
    "ca": _ord_ca,
    "uk": _ord_uk,
    "be": _ord_be,
}


def _is_number(v: Any) -> bool:
    # bool is an int subclass in Python, but `count=True` is not a count (Ruby's
    # `true.is_a?(Numeric)` is false too).
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        return False
    try:
        return math.isfinite(v)
    except (TypeError, ValueError):
        return False


def _select(table: Dict[str, _Rule], default: _Rule, locale: Any, n: Any) -> str:
    lang = re.split(r"[:_\-]", str(locale or ""))[0].lower()
    a = abs(n)
    i = int(math.floor(a))
    is_int = isinstance(n, int) or a == i
    return table.get(lang, default)(a, i, is_int)


def category(locale: Any, n: Any) -> str:
    """CLDR cardinal category of ``n`` for ``locale`` (``"ru"``, ``"pt-BR"``,
    ``"ru:prod"`` — anything before the first ``:``/``_``/``-`` is the
    language). Unknown locales use the English rule."""
    return _select(RULES, _one_other, locale, n)


def ordinal_category(locale: Any, n: Any) -> str:
    """CLDR ordinal category of ``n`` for ``locale`` (``selectordinal``): en
    one/two/few/other (1st 2nd 3rd 4th), fr one/other (1er 2e), most languages
    other only. Unknown locales use the English rule."""
    return _select(ORDINAL_RULES, _ord_en, locale, n)


def count_of(variables: Optional[Mapping[str, Any]]) -> Optional[Any]:
    """The numeric ``count`` from a variables mapping, else ``None``."""
    try:
        c = (variables or {}).get("count")
    except Exception:  # noqa: BLE001 — a non-mapping just has no count
        return None
    return c if _is_number(c) else None


def candidate_keys(key: str, variables: Optional[Mapping[str, Any]], locale: Any) -> List[str]:
    """Keys to try, in order, for ``key`` given the variables."""
    n = count_of(variables)
    if n is None:
        return [key]
    cat = category(locale, n)
    if cat == "other":
        return [f"{key}.other", key]
    return [f"{key}.{cat}", f"{key}.other", key]
