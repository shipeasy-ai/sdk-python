"""SSR bootstrap script-tag rendering.

Cross-platform bootstrap: the server emits declarative ``<script>`` tags whose
``data-*`` attributes carry the request's evaluated flags/configs/experiments.
The ``/sdk/runtime.js`` browser runtime reads them, installs ``window.shipeasy``,
republishes ``window.__SE_BOOTSTRAP`` for the npm client SDK and writes the anon
cookie; the i18n loader installs translations. No SDK key is ever embedded in
the bootstrap tag.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Mapping, Optional

_DEFAULT_CDN_BASE = "https://cdn.shipeasy.ai"


def _attr(name: str, value: str) -> str:
    return f'{name}="{html.escape(value, quote=True)}"'


def _cdn_base(override: Optional[str]) -> str:
    return (override or _DEFAULT_CDN_BASE).rstrip("/")


def _identity_attrs(identity: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Serialize the server-identified user's traits for the ``data-user``
    attribute — everything except ``anonymous_id`` (which rides ``data-anon-id``).
    Returns ``None`` for an anonymous request (no identified traits), so the tag
    carries no PII when there is no identity to carry."""
    if not identity:
        return None
    traits = {k: v for k, v in identity.items() if k != "anonymous_id" and v is not None}
    if not traits:
        return None
    return json.dumps(traits)


def render_bootstrap_tag(
    payload: Mapping[str, Any],
    *,
    anon_id: Optional[str] = None,
    identity: Optional[Mapping[str, Any]] = None,
    i18n_profile: str = "en:prod",
    base_url: Optional[str] = None,
) -> str:
    """Render the SSR bootstrap tag from an evaluated bootstrap payload.

    The tag loads ``/sdk/runtime.js``, which reads these ``data-*`` attributes,
    installs ``window.shipeasy``, republishes ``window.__SE_BOOTSTRAP`` for the
    npm client SDK and writes the ``__se_anon_id`` cookie. Both marker
    attributes ride the tag: the npm SDK finds it by ``data-se-bootstrap``, the
    runtime finds itself by ``data-se-boot``.

    When ``identity`` carries a server-identified user, its traits ride the tag
    as ``data-user`` so the browser SDK **adopts** the server's identity on first
    paint (no anon→identified flip) and a later ``identify()`` reconciles
    idempotently. Anonymous requests emit no ``data-user``."""
    base = _cdn_base(base_url)
    attrs = [
        "data-se-bootstrap",
        "data-se-boot",
        _attr("data-flags", json.dumps(payload.get("flags", {}))),
        _attr("data-configs", json.dumps(payload.get("configs", {}))),
        _attr("data-experiments", json.dumps(payload.get("experiments", {}))),
        _attr("data-killswitches", json.dumps(payload.get("killswitches", {}))),
        _attr("data-i18n-profile", i18n_profile or "en:prod"),
        _attr("data-api-url", base),
    ]
    if anon_id:
        attrs.append(_attr("data-anon-id", anon_id))
    data_user = _identity_attrs(identity)
    if data_user is not None:
        attrs.append(_attr("data-user", data_user))
    src = html.escape(f"{base}/sdk/runtime.js", quote=True)
    return f'<script src="{src}" ' + " ".join(attrs) + "></script>"


def render_i18n_tag(
    client_key: str,
    profile: str = "en:prod",
    *,
    base_url: Optional[str] = None,
    hide_until_ready: bool = False,
) -> str:
    """Render the i18n loader tag. The loader fetches translations for the
    profile using the PUBLIC client key (safe to embed in HTML).

    ``hide_until_ready`` adds ``data-hide-until-ready="true"``: the loader keeps
    the page hidden until strings are applied, so keys never flash. Always an
    explicit ``</script>`` — HTML has no self-closing script element."""
    base = _cdn_base(base_url)
    src = html.escape(f"{base}/sdk/i18n/loader.js", quote=True)
    attrs = [
        _attr("data-key", client_key or ""),
        _attr("data-profile", profile or "en:prod"),
    ]
    if hide_until_ready:
        attrs.append(_attr("data-hide-until-ready", "true"))
    return f'<script src="{src}" ' + " ".join(attrs) + "></script>"


# Characters that could end the <script> element or start an HTML comment from
# inside a JSON string value (`</script>`, `<!--`), plus the two line
# separators JavaScript once treated as newlines. JSON allows every one of them
# as a \uXXXX escape, so the payload parses back to the same strings.
_INLINE_JSON_ESCAPES = {
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
}
_INLINE_JSON_RE = re.compile("[<>&\u2028\u2029]")


def render_i18n_inline_data(label_file: Mapping[str, Any]) -> str:
    """Render the profile's strings blob as ``<script id="i18n-data"
    type="application/json">`` so the loader applies translations on first
    paint without a round-trip. A translator-authored value containing
    ``</script>`` cannot break out of the element."""
    body = json.dumps(label_file, ensure_ascii=False, separators=(",", ":"))
    body = _INLINE_JSON_RE.sub(lambda m: _INLINE_JSON_ESCAPES[m.group(0)], body)
    return f'<script id="i18n-data" type="application/json">{body}</script>'


def render_devtools_tag(
    project_id: str,
    client_key: str = "",
    *,
    base_url: Optional[str] = None,
    defer: bool = True,
) -> str:
    """Render the devtools overlay tag. ``se-devtools.js`` is a hosted,
    self-executing bundle — nothing to install — that reads the project and the
    PUBLIC client key off the tag. The overlay opens with Shift+Alt+S or on any
    page loaded with ``?se=1``. Deferred by default: a developer tool never
    belongs on the critical rendering path."""
    base = _cdn_base(base_url)
    src = html.escape(f"{base}/se-devtools.js", quote=True)
    attrs = [
        _attr("data-project-id", project_id or ""),
        _attr("data-client-api-key", client_key or ""),
    ]
    if defer:
        attrs.append("defer")
    return f'<script src="{src}" ' + " ".join(attrs) + "></script>"
