"""Plural selection for ``t()``, mirroring sdk-ts's ``i18n.t()`` and sdk-ruby's
``Shipeasy::I18n::Plurals``:

1. Suffix keys — with a numeric ``count``, ``t("q.count", count=5)`` looks up
   ``q.count.<category>`` (zero/one/two/few/many/other), then ``q.count.other``,
   then ``q.count``.
2. ICU blocks in a value — ``{count, plural, =0 {…} one {# …} other {# …}}``;
   ``#`` is the count and an exact ``=N`` branch wins over the category.

The CLDR cardinal rules are inlined below — a straight port of sdk-ruby's RULES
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


def _is_number(v: Any) -> bool:
    # bool is an int subclass in Python, but `count=True` is not a count (Ruby's
    # `true.is_a?(Numeric)` is false too).
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        return False
    try:
        return math.isfinite(v)
    except (TypeError, ValueError):
        return False


def category(locale: Any, n: Any) -> str:
    """CLDR cardinal category of ``n`` for ``locale`` (``"ru"``, ``"pt-BR"``,
    ``"ru:prod"`` — anything before the first ``:``/``_``/``-`` is the
    language). Unknown locales use the English rule."""
    lang = re.split(r"[:_\-]", str(locale or ""))[0].lower()
    a = abs(n)
    i = int(math.floor(a))
    is_int = isinstance(n, int) or a == i
    return RULES.get(lang, _one_other)(a, i, is_int)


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


def fmt_num(v: Any) -> str:
    """``3.0`` → ``"3"``; everything else as Python prints it."""
    if isinstance(v, float) and v == math.floor(v):
        return str(int(v))
    return str(v)


# ASCII \w, like Ruby's regex default — a variable name is an identifier.
_HEAD = re.compile(r"\{\s*(\w+)\s*,\s*plural\s*,", re.ASCII)


def _balanced_end(s: str, open_idx: int) -> Optional[int]:
    """Index just past the ``}`` closing the ``{`` at ``open_idx``, or None."""
    depth = 0
    for i in range(open_idx, len(s)):
        ch = s[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return None


def _parse_branches(spec: str) -> Optional[Dict[str, str]]:
    branches: Dict[str, str] = {}
    i = 0
    n = len(spec)
    while True:
        while i < n and spec[i].isspace():
            i += 1
        if i >= n:
            break
        sel_start = i
        while i < n and spec[i] != "{" and not spec[i].isspace():
            i += 1
        selector = spec[sel_start:i]
        while i < n and spec[i].isspace():
            i += 1
        if not selector or i >= n or spec[i] != "{":
            return None
        close = _balanced_end(spec, i)
        if close is None:
            return None
        branches[selector] = spec[i + 1 : close - 1]
        i = close
    return branches


def format_plural(text: Any, variables: Optional[Mapping[str, Any]], locale: Any) -> Any:
    """Expand ICU plural blocks in ``text``. Malformed blocks or a non-numeric
    variable leave the text verbatim."""
    if not isinstance(text, str) or "plural" not in text:
        return text
    variables = variables or {}
    out: List[str] = []
    last = 0
    pos = 0
    while True:
        m = _HEAD.search(text, pos)
        if m is None:
            break
        start = m.start()
        pos = m.end()
        block_end = _balanced_end(text, start)
        try:
            v = variables.get(m.group(1))
        except Exception:  # noqa: BLE001
            v = None
        if block_end is None or not _is_number(v):
            continue
        branches = _parse_branches(text[m.end() : block_end - 1])
        if branches is None:
            continue
        # Explicit None checks: an empty branch (`=0 {}`) is a real choice.
        chosen = branches.get(f"={fmt_num(v)}")
        if chosen is None:
            chosen = branches.get(category(locale, v))
        if chosen is None:
            chosen = branches.get("other")
        if chosen is None:
            continue
        out.append(text[last:start])
        out.append(format_plural(chosen, variables, locale).replace("#", fmt_num(v)))
        last = pos = block_end
    if last == 0:
        return text
    out.append(text[last:])
    return "".join(out)
