"""The i18n module's engine half: server-side ``t()``, locale, formatters, the
inline strings data and the loader ``<script>`` tag.

Internal — loaded by ``shipeasy.i18n`` (never by core). Same surface as
sdk-ruby's view helpers and sdk-ts's i18n facade (shipeasy ops #743 / #744 /
#740). The strings blob is fetched on first render (``/sdk/i18n/strings``),
cached in-process per profile. ``babel`` (the ``i18n`` extra) is only ever
imported by ``_i18n_format``, which this file loads.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, Mapping, Optional

from . import _i18n_message, _i18n_plurals
from . import _logging as _log
from ._bootstrap import _cdn_base, render_i18n_inline_data, render_i18n_tag
from ._i18n_format import I18nFormat, locale_from_profile

# i18n strings-blob cache. The TTL is how stale a published edit may be on a
# server-rendered page; the timeout bounds how long a render can block on the
# CDN (same 2s budget as sdk-ts's fetchLabelsForSSR). A failed fetch is not
# retried for _I18N_FAILURE_BACKOFF seconds, so a CDN outage costs one slow
# render per profile per backoff window instead of one per request.
DEFAULT_I18N_CACHE_TTL = 60.0
_I18N_FETCH_TIMEOUT = 2.0
_I18N_FAILURE_BACKOFF = 5.0


class I18nFeature:
    name = "i18n"
    # The strings blob is fetched lazily on first render, never on init/poll.
    fetches = ()

    def __init__(self, engine: Any) -> None:
        self._engine = engine
        # profile -> (blob or None, expires_at monotonic). In-process on purpose —
        # every render of a page reads the same blob.
        self._cache: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def clear_overrides(self) -> None:
        pass

    def _profile(self, profile: Optional[str]) -> str:
        return profile or self._engine._profile or "en:prod"

    def script_tag(
        self,
        client_key: Optional[str] = None,
        profile: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        hide_until_ready: bool = False,
    ) -> str:
        """The i18n loader ``<script>`` tag (PUBLIC client key); every argument
        falls back to ``configure()``."""
        e = self._engine
        key = client_key or e._client_key
        e._warn_missing_tag_setting("i18n_script_tag", "client_key", key)
        return render_i18n_tag(
            key or "",
            profile or e._profile or "en:prod",
            base_url=base_url or e._cdn_base_url,
            hide_until_ready=hide_until_ready,
        )

    def labels(self, profile: Optional[str] = None) -> Optional[dict]:
        """The profile's published strings blob (``{"locale", "strings"}``), or
        ``None`` when it cannot be fetched. Cached per profile for
        ``i18n_cache_ttl`` seconds; a failed re-fetch keeps serving the stale
        copy. Offline / test mode never fetches. Never raises."""
        e = self._engine
        try:
            if e._test_mode:
                return None
            prof = self._profile(profile)
            now = time.monotonic()
            with self._lock:
                hit = self._cache.get(prof)
            if hit is not None and now < hit[1]:
                return hit[0]
            fresh = self._fetch_labels(prof)
            ttl = e._i18n_cache_ttl
            backoff = min(ttl, _I18N_FAILURE_BACKOFF)
            blob = fresh if fresh is not None else (hit[0] if hit is not None else None)
            expires = now + (ttl if fresh is not None else backoff)
            with self._lock:
                self._cache[prof] = (blob, expires)
            return blob
        except Exception as err:  # noqa: BLE001 — a render must never fail on i18n
            _log.warn("i18n: label lookup failed: %s", err)
            return None

    def _fetch_labels(self, profile: str) -> Optional[dict]:
        """One GET of the strings blob. Failure → None, logged at warn."""
        e = self._engine
        # The public client key is what the endpoint is built for; the server key
        # also works, so an app that configured only api_key still gets strings.
        key = e._client_key or e._api_key
        if not key:
            e._warn_missing_tag_setting("t", "client_key", key)
            return None
        url = (
            f"{_cdn_base(e._cdn_base_url)}/sdk/i18n/strings?profile="
            f"{urllib.parse.quote(profile, safe='')}"
        )
        try:
            req = urllib.request.Request(
                url,
                headers={"X-SDK-Key": key, "Accept": "application/json"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=_I18N_FETCH_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise RuntimeError(f"HTTP {status}")
                body = json.loads(resp.read())
            if not isinstance(body, dict):
                raise ValueError("strings blob is not a JSON object")
            if not isinstance(body.get("strings"), dict):
                body["strings"] = {}
            return body
        except Exception as err:  # noqa: BLE001
            _log.warn("i18n: failed to fetch labels for profile %r: %s", profile, err)
            return None

    def locale(self, profile: Optional[str] = None) -> str:
        """BCP 47 locale: the blob's ``locale``, else the profile's language,
        else ``"en"``. Never raises."""
        try:
            blob = self.labels(profile)
            loc = blob.get("locale") if blob else None
            if isinstance(loc, str) and loc:
                return loc
            return locale_from_profile(self._profile(profile)) or "en"
        except Exception:  # noqa: BLE001
            return "en"

    def format(self, profile: Optional[str] = None) -> I18nFormat:
        return I18nFormat(self.locale(profile))

    def t(
        self,
        key: str,
        fallback: Any = None,
        variables: Optional[Mapping[str, Any]] = None,
        *,
        profile: Optional[str] = None,
        **kw: Any,
    ) -> str:
        """Translate ``key`` (see :func:`shipeasy.i18n.t`). Never raises."""
        try:
            if isinstance(fallback, Mapping):
                merged = dict(fallback)
                merged.update(variables or {})
                variables, fallback = merged, None
            vars_: dict = dict(variables or {})
            if kw:
                vars_.update(kw)
            if self._engine._test_mode:
                return key
            blob = self.labels(profile)
            strings = blob.get("strings") if blob else None
            if not isinstance(strings, Mapping):
                strings = None
            locale = (blob.get("locale") if blob else None) or self._profile(profile).split(":")[0]
            value: Any = None
            if strings is not None:
                for k in _i18n_plurals.candidate_keys(key, vars_, locale):
                    if strings.get(k) is not None:
                        value = strings[k]
                        break
            if value is None:
                value = fallback if fallback is not None else key
            return _i18n_message.format_message(value, vars_, locale)
        except Exception as err:  # noqa: BLE001
            _log.warn("i18n: t(%r) failed: %s", key, err)
            return fallback if isinstance(fallback, str) else key

    def inline_data(self, profile: Optional[str] = None) -> str:
        """``<script id="i18n-data" type="application/json">`` with the
        profile's strings ("" when unavailable)."""
        try:
            blob = self.labels(profile)
            return render_i18n_inline_data(blob) if blob else ""
        except Exception as err:  # noqa: BLE001
            _log.warn("i18n: inline data failed: %s", err)
            return ""

    def head_tags(self, profile: Optional[str] = None, *, hide_until_ready: bool = False) -> str:
        """Inline data + loader tag for ``<head>``, both for the SAME profile (a
        loader left on the configured profile would replace the inlined per-user
        language with the default one — sdk-ruby #740)."""
        prof = self._profile(profile)
        parts = [
            self.inline_data(prof),
            self.script_tag(profile=prof, hide_until_ready=hide_until_ready),
        ]
        return "\n".join(p for p in parts if p)
