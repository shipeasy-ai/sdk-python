"""The i18n module — server-side ``t()``, locale formatters and the SSR i18n tags.

    from shipeasy.core import configure
    from shipeasy import i18n
    from shipeasy.i18n import t

    configure(
        api_key=os.environ["SHIPEASY_SERVER_KEY"],
        client_key=os.environ["SHIPEASY_CLIENT_KEY"],
        profile="en:prod",
        modules=[i18n],
    )
    t("email.welcome.subject", "Welcome, {{name}}", name=user.name)

Covers ``t``, ``i18n_locale``, ``i18n_format`` (``I18nFormat``),
``i18n_inline_data``, ``i18n_head_tags`` and ``i18n_script_tag``. Fetches the
profile's strings blob on first render (cached in-process). ``babel`` — the
``i18n`` extra, for locale-aware date / number formatting — is imported by this
module only.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from . import _client, _modules
from ._i18n import I18nFeature
from ._i18n_format import I18nFormat

#: The name ``configure(modules=[...])`` knows this entry by.
SHIPEASY_MODULE = "i18n"

_modules.register(I18nFeature)


def t(
    key: str,
    fallback: Any = None,
    variables: Optional[Mapping[str, Any]] = None,
    *,
    profile: Optional[str] = None,
    **kw: Any,
) -> str:
    """Translate ``key`` server-side — usable anywhere, not just templates
    (emails, jobs, scripts)::

        t("email.welcome.subject", "Welcome, {{name}}", name=user.name)
        t("cart.count", count=3)

    A missing key (or an unfetchable profile) renders ``fallback`` with the same
    variables and plural rules; with no fallback, the key. Variables as a
    mapping and/or keywords; a mapping in the ``fallback`` position is taken as
    the variables. ``profile`` defaults to what ``configure()`` set. Plurals via
    ``key.<category>`` suffix keys or ICU ``{count, plural, …}`` blocks; ICU
    ``select`` / ``selectordinal`` / ``number`` / ``date`` / ``time`` and
    ``{name}`` work in values and fallbacks alike. Returns the key verbatim
    under ``configure_for_testing``. Never raises once configured.
    """
    return _client._require_global("t").t(key, fallback, variables, profile=profile, **kw)


def i18n_locale(profile: Optional[str] = None) -> str:
    """BCP 47 locale for ``profile`` (default: configured): the published
    blob's ``locale``, else the profile's language (``ru`` for ``ru:prod``),
    else ``en``."""
    return _client._require_global("i18n_locale").i18n_locale(profile)


def i18n_format(profile: Optional[str] = None) -> I18nFormat:
    """Formatters bound to :func:`i18n_locale` — ``.date`` / ``.time`` /
    ``.number`` / ``.currency`` / ``.list`` / ``.relative``. Never raise."""
    return _client._require_global("i18n_format").i18n_format(profile)


def i18n_inline_data(profile: Optional[str] = None) -> str:
    """``<script id="i18n-data" type="application/json">`` with the profile's
    strings, for first-paint translations without a round-trip ("" when
    unavailable)."""
    return _client._require_global("i18n_inline_data").i18n_inline_data(profile)


def i18n_head_tags(profile: Optional[str] = None, *, hide_until_ready: bool = False) -> str:
    """Inline data + loader tag for ``<head>``, both carrying the same profile."""
    return _client._require_global("i18n_head_tags").i18n_head_tags(
        profile, hide_until_ready=hide_until_ready
    )


def i18n_script_tag(
    client_key: Optional[str] = None,
    profile: Optional[str] = None,
    *,
    base_url: Optional[str] = None,
    hide_until_ready: bool = False,
) -> str:
    """The i18n loader ``<script>`` tag (public client key) for SSR. Every
    argument falls back to what ``configure()`` set (``client_key`` /
    ``profile`` / ``cdn_base_url``)."""
    return _client._require_global("i18n_script_tag").i18n_script_tag(
        client_key, profile, base_url=base_url, hide_until_ready=hide_until_ready
    )


__all__ = [
    "SHIPEASY_MODULE",
    "t",
    "i18n_locale",
    "i18n_format",
    "i18n_inline_data",
    "i18n_head_tags",
    "i18n_script_tag",
    "I18nFormat",
]
