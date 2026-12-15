"""The SDK core: the engine, ``configure()`` and the ``Client(user)`` handle.

CORE only — shared infrastructure, no feature logic: the api key, base URLs,
env + the network gate, logging, usage telemetry, internal error reporting,
user identity (the ``attributes`` transform, the anonymous id), the blob fetch
+ poll lifecycle, the shared ``/collect`` transport, the module registry and
the ``Client(user)`` read handle.

Every feature lives in a module (``shipeasy.flags``, ``shipeasy.experiments``,
``shipeasy.events``, ``shipeasy.errors``, ``shipeasy.i18n``,
``shipeasy.bug_reports``). The engine starts the modules it was configured with
and delegates each feature call to the started module by name; a call into a
module that is not started logs one warning (per module + API) and returns the
not-ready default. Nothing here imports a module at import time.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Sequence, Tuple, TypeVar

from . import _anon_id
from . import _logging as _log
from . import _modules
from . import _see_core
from ._assignment import Assignment
from ._bootstrap import render_bootstrap_tag, render_devtools_tag
from ._detail import CLIENT_NOT_READY, FlagDetail
from ._env import is_production_env
from ._internal_report import report_internal_error, set_internal_report_context
from ._logging import set_log_level
from ._telemetry import DEFAULT_TELEMETRY_URL, Telemetry
from ._version import SDK_VERSION

T = TypeVar("T")

# Back-compat alias: the anon-id merge moved to ``_anon_id.with_anon_id``.
_with_anon_id = _anon_id.with_anon_id

_DEFAULT_BASE_URL = "https://api.shipeasy.ai"
_DEFAULT_POLL_INTERVAL = 30
# Kept in sync with ``_i18n.DEFAULT_I18N_CACHE_TTL`` (core must not import it).
_DEFAULT_I18N_CACHE_TTL = 60.0
# Blobs core knows how to fetch, in fetch order. A started module names the
# ones it needs (``Feature.fetches``); nothing else is ever requested.
_BLOBS = ("flags", "experiments")


class _NoopChain:
    """What ``see()`` / ``see_violation()`` / ``control_flow_exception()``
    return when the errors module is not configured: every chained call
    (``causes_the``, ``to``, ``extras``, ``because`` …) returns the chain and
    sends nothing."""

    __slots__ = ()

    def __getattr__(self, _name: str) -> Callable[..., "_NoopChain"]:
        return lambda *_a, **_k: self


_NOOP_CHAIN = _NoopChain()


class Engine:
    """Internal. Owns the key, the blob fetch/poll lifecycle and the transport;
    ``configure()`` builds the one global engine. Not part of the documented
    surface — read through ``shipeasy.Client(user)``."""

    def __init__(
        self,
        api_key: str,
        base_url: Optional[str] = None,
        *,
        env: str = "prod",
        is_network_enabled: Optional[bool] = None,
        disable_telemetry: Optional[bool] = None,
        telemetry_url: Optional[str] = None,
        private_attributes: Optional[Sequence[str]] = None,
        sticky_store: Any = None,
        log_level: str = "warn",
        disable_internal_error_reporting: bool = False,
        client_key: Optional[str] = None,
        profile: Optional[str] = None,
        project_id: Optional[str] = None,
        cdn_base_url: Optional[str] = None,
        dev_overrides: bool = False,
        i18n_cache_ttl: float = _DEFAULT_I18N_CACHE_TTL,
        modules: Optional[Iterable[Any]] = None,
    ) -> None:
        # Set the SDK's internal log verbosity first, so any diagnostic emitted
        # during the rest of construction is already gated.
        set_log_level(log_level)
        self._api_key = api_key
        self._base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        # Deployment env, tagged onto see() error events.
        self._env = env
        # Environment-derived egress defaults (see _env.py): the network switch
        # and usage telemetry default ON in production, OFF everywhere else.
        prod = is_production_env(env)
        # Opt-in unsigned ``se_ov_dev`` URL-override cookie: honored only when
        # the option is on AND the process is non-production.
        self._dev_overrides = bool(dev_overrides) and not prod
        if dev_overrides and prod:
            _log.warn(
                "dev_overrides=True ignored: this process looks like production "
                "(the unsigned se_ov_dev cookie is never honored in production)"
            )
        # Master network gate. Off ⇒ fully OFFLINE: no fetch, track, exposure,
        # see() or telemetry — reads resolve against overrides / defaults.
        self._network_enabled = is_network_enabled if is_network_enabled is not None else prod
        offline = not self._network_enabled
        telemetry_disabled = (disable_telemetry if disable_telemetry is not None else not prod) or offline
        # Attribute keys stripped from every outbound /collect ``properties``
        # bag (they still drive local targeting).
        self._private_attributes = list(private_attributes or [])
        # Pluggable sticky-bucketing store (doc 20 §2), read by experiments.
        self._sticky_store = sticky_store
        self._telemetry = Telemetry(
            endpoint=telemetry_url or DEFAULT_TELEMETRY_URL,
            sdk_key=api_key,
            side="server",
            env=env,
            disabled=telemetry_disabled,
        )
        # SSR tag defaults: the tag helpers take every argument from here unless
        # the callsite passes one. ``client_key`` is the PUBLIC client key.
        self._client_key = client_key
        self._profile = profile
        self._project_id = project_id
        self._cdn_base_url = cdn_base_url
        self._i18n_cache_ttl = float(i18n_cache_ttl)
        # Missing-setting warnings, deduped per (helper, setting).
        self._warned_tag_settings: set = set()
        self._flags_blob: Optional[dict] = None
        # Project verify key for signed DevTools overrides (se_ov cookie), served
        # at the top level of /sdk/flags. Absent -> overrides never trusted.
        self._override_key: Optional[str] = None
        self._override_key_id: Optional[str] = None
        self._exps_blob: Optional[dict] = None
        self._flags_etag: Optional[str] = None
        self._exps_etag: Optional[str] = None
        self._poll_interval = _DEFAULT_POLL_INTERVAL
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._initialized = False
        # Test mode makes init()/track()/exposure/see() no-ops; a disabled
        # network switch reuses it to enforce "fully offline".
        self._test_mode = offline
        # Fired (in the poll thread) after a background fetch returns NEW data.
        self._change_listeners: list = []
        # The default engine backing the package-level see() (last wins).
        _see_core.set_default_client(self)
        # Self-monitoring: a swallowed internal SDK error also ships a see event
        # to Shipeasy's own project. Forced off in test/offline mode.
        set_internal_report_context(
            side="server",
            sdk_version=SDK_VERSION,
            enabled=(not disable_internal_error_reporting) and not offline,
        )
        # Start the configured modules. None (a directly constructed engine)
        # starts every module — the pre-modular behaviour.
        names = list(_modules.NAMES) if modules is None else _modules.resolve(modules)
        self._features: Dict[str, Any] = {n: _modules.feature_class(n)(self) for n in names}
        self._fetches: Tuple[str, ...] = tuple(
            b for b in _BLOBS if any(b in f.fetches for f in self._features.values())
        )
        if offline:
            self._flags_blob = {}
            self._exps_blob = {}
            self._initialized = True

    # ---- modules ----

    @property
    def modules(self) -> Tuple[str, ...]:
        """The names of the modules this engine started, in canonical order."""
        return tuple(n for n in _modules.NAMES if n in self._features)

    def module_enabled(self, name: Any) -> bool:
        """True when ``name`` (a module entry or its name) was started."""
        n = _modules.name_of(name)
        return n is not None and n in self._features

    def _feature(self, name: str, api: str) -> Any:
        """The started module ``name``, or ``None`` after ONE warning per
        (module, api) — the caller then answers its not-ready default."""
        f = self._features.get(name)
        if f is None:
            _modules.warn_missing(name, api)
        return f

    def _require_feature(self, name: str, api: str) -> Any:
        """Like :meth:`_feature`, but raises — for test helpers, where a silently
        ignored override would hide a broken test."""
        f = self._features.get(name)
        if f is None:
            raise _modules.missing_error(name, api)
        return f

    # ---- construction variants ----

    @classmethod
    def for_testing(cls, **engine_opts: Any) -> "Engine":
        """A no-network engine for tests: telemetry off, ``init()`` /
        ``track()`` no-ops, no api key needed, immediately usable."""
        dev = engine_opts.pop("dev_overrides", False)
        client = cls(
            api_key="",
            disable_telemetry=True,
            disable_internal_error_reporting=True,
            **engine_opts,
        )
        client._dev_overrides = bool(dev)  # testing counts as non-production
        client._test_mode = True
        client._flags_blob = {}
        client._exps_blob = {}
        client._initialized = True
        return client

    @classmethod
    def from_snapshot(
        cls, flags: Optional[dict], experiments: Optional[dict], **engine_opts: Any
    ) -> "Engine":
        """An offline engine over in-memory ``/sdk/flags`` + ``/sdk/experiments``
        bodies: the real eval logic, no network, ever."""
        client = cls.for_testing(**engine_opts)
        client._flags_blob = dict(flags) if flags else {}
        client._exps_blob = dict(experiments) if experiments else {}
        return client

    @classmethod
    def from_file(cls, path: str, **engine_opts: Any) -> "Engine":
        """An offline engine from a JSON file ``{"flags": …, "experiments": …}``."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls.from_snapshot(data.get("flags"), data.get("experiments"), **engine_opts)

    # ---- overrides (test helpers: raise when their module is absent) ----

    def override_flag(self, name: str, value: bool) -> None:
        self._require_feature("flags", "override_flag").override_flag(name, value)

    def override_config(self, name: str, value: Any) -> None:
        self._require_feature("flags", "override_config").override_config(name, value)

    def override_experiment(self, name: str, group: str, params: Any) -> None:
        self._require_feature("experiments", "override_experiment").override_experiment(
            name, group, params
        )

    def clear_overrides(self) -> None:
        """Drop every override of every started module."""
        for f in self._features.values():
            f.clear_overrides()

    # ---- lifecycle ----

    def on_change(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Register a listener fired after a background poll fetches NEW data
        (a 200, not a 304). Returns an unsubscribe callable."""
        with self._lock:
            self._change_listeners.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._change_listeners.remove(fn)
                except ValueError:
                    pass

        return unsubscribe

    def _notify_change(self) -> None:
        with self._lock:
            listeners = list(self._change_listeners)
        for fn in listeners:
            try:
                fn()
            except Exception as e:  # noqa: BLE001 -- a listener must not break polling
                _log.warn("on_change listener failed: %s", e)

    def init(self) -> None:
        """Fetch what the started modules need, then start the background poll.
        With nothing to fetch (only errors / events / i18n / bug_reports) this
        marks the engine ready and starts no thread."""
        if self._test_mode:
            return
        if not self._fetches:
            self._initialized = True
            return
        self._fetch_all()
        self._initialized = True
        self._start_poll()

    def init_once(self) -> None:
        if self._test_mode or self._initialized:
            return
        if self._fetches:
            self._fetch_all()
        self._initialized = True

    def destroy(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
            self._thread = None

    def _start_poll(self) -> None:
        def loop() -> None:
            while not self._stop.wait(self._poll_interval):
                try:
                    if self._fetch_all():
                        self._notify_change()
                except Exception as e:  # noqa: BLE001
                    _log.warn("background poll failed: %s", e)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def _fetch_all(self) -> bool:
        """Fetch the blobs the started modules need. True if any returned NEW
        data (a 200)."""
        interval: Optional[int] = None
        flags_changed = exps_changed = False
        if "flags" in self._fetches:
            interval, flags_changed = self._fetch_flags()
        if "experiments" in self._fetches:
            exps_changed = self._fetch_exps()
        if interval and interval != self._poll_interval:
            self._poll_interval = interval
        return flags_changed or exps_changed

    def _fetch_flags(self) -> Tuple[Optional[int], bool]:
        status, headers, body = self._http_get("/sdk/flags", self._flags_etag)
        interval_str = headers.get("X-Poll-Interval") or headers.get("x-poll-interval")
        interval = int(interval_str) if interval_str else None
        if status == 304:
            return interval, False
        if status != 200:
            raise RuntimeError(f"GET /sdk/flags returned {status}")
        with self._lock:
            etag = headers.get("ETag") or headers.get("etag")
            if etag:
                self._flags_etag = etag
            blob = json.loads(body)
            self._flags_blob = blob
            key = blob.get("overrideKey") if isinstance(blob, dict) else None
            key_id = blob.get("overrideKeyId") if isinstance(blob, dict) else None
            ok = isinstance(key, str) and isinstance(key_id, str) and key and key_id
            self._override_key = key if ok else None
            self._override_key_id = key_id if ok else None
        return interval, True

    def _fetch_exps(self) -> bool:
        status, headers, body = self._http_get("/sdk/experiments", self._exps_etag)
        if status == 304:
            return False
        if status != 200:
            raise RuntimeError(f"GET /sdk/experiments returned {status}")
        with self._lock:
            etag = headers.get("ETag") or headers.get("etag")
            if etag:
                self._exps_etag = etag
            self._exps_blob = json.loads(body)
        return True

    def _http_get(self, path: str, etag: Optional[str]) -> Tuple[int, Mapping[str, str], bytes]:
        headers = {"X-SDK-Key": self._api_key}
        if etag:
            headers["If-None-Match"] = etag
        req = urllib.request.Request(f"{self._base_url}{path}", headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read() if e.fp else b""

    # ---- shared /collect transport ----

    def _send_collect(self, data: bytes) -> None:
        """Fire-and-forget POST of one /collect payload (track, exposures,
        see()) on a daemon thread."""
        threading.Thread(target=self._post_silent, args=("/collect", data), daemon=True).start()

    def _post_silent(self, path: str, data: bytes) -> None:
        try:
            req = urllib.request.Request(
                f"{self._base_url}{path}",
                data=data,
                headers={"X-SDK-Key": self._api_key, "Content-Type": "text/plain"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:  # noqa: BLE001
            _log.warn("track failed: %s", e)

    def _strip_private(self, properties: Optional[Mapping[str, Any]]) -> Optional[dict]:
        """Drop caller-marked private attributes from an outbound props bag."""
        if not properties:
            return None
        if not self._private_attributes:
            return dict(properties)
        return {k: v for k, v in properties.items() if k not in self._private_attributes}

    # ---- flags module ----

    def get_flag_detail(self, name: str, user: Mapping[str, Any]) -> FlagDetail:
        f = self._feature("flags", "get_flag_detail")
        if f is None:
            return FlagDetail(value=False, reason=CLIENT_NOT_READY)
        return f.get_flag_detail(name, user)

    def get_flag(self, name: str, user: Mapping[str, Any], default: bool = False) -> bool:
        f = self._feature("flags", "get_flag")
        return default if f is None else f.get_flag(name, user, default)

    def get_config(
        self,
        name: str,
        decode: Optional[Callable[[Any], T]] = None,
        default: Optional[T] = None,
    ) -> Optional[T]:
        f = self._feature("flags", "get_config")
        return default if f is None else f.get_config(name, decode, default)

    def get_killswitch(self, name: str, switch_key: Optional[str] = None) -> bool:
        f = self._feature("flags", "get_killswitch")
        return False if f is None else f.get_killswitch(name, switch_key)

    # ---- experiments module ----

    def assign_universe(self, universe_name: str, user: Mapping[str, Any]) -> Assignment:
        f = self._feature("experiments", "universe(...).assign")
        if f is None:
            return Assignment(None, None, {})
        return f.assign_universe(universe_name, user)

    def universe(self, name: str) -> "_UniverseHandle":
        """``engine.universe("checkout").assign(user)`` — a reusable handle."""
        return _UniverseHandle(self, name)

    # ---- events module ----

    def track(self, user_id: str, event_name: str, properties: Optional[Mapping[str, Any]] = None) -> None:
        f = self._feature("events", "track")
        if f is not None:
            f.track(user_id, event_name, properties)

    # ---- errors module ----

    def see(self, problem: Any) -> Any:
        """Report a caught exception; terminate with ``.to(outcome)``."""
        f = self._feature("errors", "see")
        return _NOOP_CHAIN if f is None else f.see(problem)

    def see_violation(self, name: str) -> Any:
        f = self._feature("errors", "see_violation")
        return _NOOP_CHAIN if f is None else f.see_violation(name)

    seeViolation = see_violation

    def control_flow_exception(self, err: Any) -> Any:
        f = self._feature("errors", "control_flow_exception")
        return _NOOP_CHAIN if f is None else f.control_flow_exception(err)

    controlFlowException = control_flow_exception

    # ---- i18n module ----

    def i18n_script_tag(
        self,
        client_key: Optional[str] = None,
        profile: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        hide_until_ready: bool = False,
    ) -> str:
        f = self._feature("i18n", "i18n_script_tag")
        if f is None:
            return ""
        return f.script_tag(client_key, profile, base_url=base_url, hide_until_ready=hide_until_ready)

    def i18n_labels(self, profile: Optional[str] = None) -> Optional[dict]:
        f = self._feature("i18n", "i18n_labels")
        return None if f is None else f.labels(profile)

    def i18n_locale(self, profile: Optional[str] = None) -> str:
        f = self._feature("i18n", "i18n_locale")
        return "en" if f is None else f.locale(profile)

    def i18n_format(self, profile: Optional[str] = None) -> Any:
        f = self._feature("i18n", "i18n_format")
        if f is None:
            # Only reachable through the i18n entry (which already loaded the
            # formatter), so this import costs nothing extra.
            from ._i18n_format import I18nFormat

            return I18nFormat("en")
        return f.format(profile)

    def t(
        self,
        key: str,
        fallback: Any = None,
        variables: Optional[Mapping[str, Any]] = None,
        *,
        profile: Optional[str] = None,
        **kw: Any,
    ) -> str:
        f = self._feature("i18n", "t")
        if f is None:
            return fallback if isinstance(fallback, str) else key
        return f.t(key, fallback, variables, profile=profile, **kw)

    def i18n_inline_data(self, profile: Optional[str] = None) -> str:
        f = self._feature("i18n", "i18n_inline_data")
        return "" if f is None else f.inline_data(profile)

    def i18n_head_tags(self, profile: Optional[str] = None, *, hide_until_ready: bool = False) -> str:
        f = self._feature("i18n", "i18n_head_tags")
        return "" if f is None else f.head_tags(profile, hide_until_ready=hide_until_ready)

    # ---- SSR bootstrap + devtools (core) ----

    def evaluate(self, user: Mapping[str, Any]) -> dict:
        """Batch-evaluate every loaded gate, config and experiment for ``user``
        into the browser bootstrap payload (``window.__SE_BOOTSTRAP`` shape).
        Only started modules contribute; the rest stay empty. No telemetry."""
        user = _anon_id.with_anon_id(user)
        out: Dict[str, Any] = {
            "flags": {},
            "configs": {},
            "experiments": {},
            "killswitches": {},
            "universes": {},
        }
        for name in ("flags", "experiments"):
            f = self._features.get(name)
            if f is not None:
                f.contribute_bootstrap(user, out)
        return out

    def _warn_missing_tag_setting(self, fn_name: str, setting: str, value: Optional[str]) -> None:
        """A tag built with no key / project id renders, but is never what the
        caller wanted. Logged once per (helper, setting)."""
        if value:
            return
        seen = f"{fn_name}.{setting}"
        if seen in self._warned_tag_settings:
            return
        self._warned_tag_settings.add(seen)
        _log.warn(
            "%s: no %s — pass it, or set %s=... in configure(); the tag will render without it",
            fn_name,
            setting,
            setting,
        )

    def bootstrap_script_tag(
        self,
        user: Optional[Mapping[str, Any]] = None,
        *,
        anon_id: Optional[str] = None,
        i18n_profile: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> str:
        """The cross-platform SSR bootstrap ``<script>`` tag for a request (no
        key embedded). Every argument is optional."""
        user = user or {}
        return render_bootstrap_tag(
            self.evaluate(user),
            anon_id=anon_id,
            identity=user,
            i18n_profile=i18n_profile or self._profile or "en:prod",
            base_url=base_url or self._cdn_base_url,
        )

    def devtools_script_tag(
        self,
        project_id: Optional[str] = None,
        *,
        client_key: Optional[str] = None,
        base_url: Optional[str] = None,
        defer: bool = True,
    ) -> str:
        """The devtools overlay ``<script>`` tag (hosted ``se-devtools.js``)."""
        pid = project_id or self._project_id
        key = client_key or self._client_key
        self._warn_missing_tag_setting("devtools_script_tag", "project_id", pid)
        self._warn_missing_tag_setting("devtools_script_tag", "client_key", key)
        return render_devtools_tag(
            pid or "",
            key or "",
            base_url=base_url or self._cdn_base_url,
            defer=defer,
        )


# ---------------------------------------------------------------------------
# Global configure() + the lightweight, user-bound Client.
#
#   from shipeasy.core import configure, Client
#   from shipeasy import flags
#   configure(api_key="srv_...", modules=[flags], attributes=lambda u: {"user_id": u.id})
#   Client(user).get_flag("new_checkout")
#
# ``configure()`` builds ONE Engine (first-config-wins) and stores it as the
# package-global engine, plus the ``attributes`` transform.
# ---------------------------------------------------------------------------

AttributesFn = Callable[[Any], Mapping[str, Any]]


def _identity_attributes(user: Any) -> Mapping[str, Any]:
    """Default transform: the user object IS already the attribute map."""
    return user


_global_engine: Optional[Engine] = None
_global_attributes: AttributesFn = _identity_attributes
_configure_lock = threading.Lock()


def _resolve_modules(modules: Optional[Iterable[Any]], default: str) -> list:
    """Resolve a ``modules=`` value. ``None`` means ``default``: ``"all"``
    (the full ``shipeasy`` entry), ``"loaded"`` (every module whose entry was
    imported — the test/offline siblings) or ``"none"`` (core ``configure``,
    which warns once)."""
    if modules is not None:
        return _modules.resolve(modules)
    if default == "all":
        return list(_modules.NAMES)
    if default == "loaded":
        return _modules.loaded_names()
    _modules.warn_unlisted()
    return []


def _configure(
    api_key: str,
    *,
    modules: Optional[Iterable[Any]],
    default: str,
    attributes: Optional[AttributesFn],
    init: bool,
    poll: bool,
    engine_opts: Dict[str, Any],
) -> Engine:
    global _global_engine, _global_attributes
    with _configure_lock:
        if _global_engine is not None:
            return _global_engine
        engine = Engine(api_key, modules=_resolve_modules(modules, default), **engine_opts)
        _global_engine = engine
        _global_attributes = attributes or _identity_attributes
    if poll:
        # Background poll: initial fetch + periodic refresh (daemon thread).
        threading.Thread(target=engine.init, daemon=True).start()
    elif init:
        # Fire-and-forget one-shot fetch — never block configure().
        threading.Thread(target=engine.init_once, daemon=True).start()
    return engine


def configure(
    api_key: str,
    *,
    modules: Optional[Iterable[Any]] = None,
    attributes: Optional[AttributesFn] = None,
    init: bool = True,
    poll: bool = False,
    **engine_opts: Any,
) -> Engine:
    """Configure Shipeasy once at process start; read per request with
    ``shipeasy.Client(user)``. First-config-wins.

    This is the full entry's ``configure`` (``shipeasy.configure``): with no
    ``modules=`` it starts every module, exactly as before modules existed.
    ``modules=[flags, errors]`` (module entries or their names) starts only
    those. The modular entry, ``shipeasy.core.configure``, starts only what you
    list. Engine options (``base_url``, ``env``, ``is_network_enabled``,
    ``disable_telemetry``, ``private_attributes``, ``sticky_store``,
    ``log_level`` …) pass as keywords — see the configuration docs.

    Fetch behaviour: default (``init=True``) kicks off a fire-and-forget
    one-shot fetch; ``poll=True`` starts the background poll for a
    long-running server. Only started modules fetch: errors-only makes no
    request at all.
    """
    return _configure(
        api_key,
        modules=modules,
        default="all",
        attributes=attributes,
        init=init,
        poll=poll,
        engine_opts=engine_opts,
    )


def _install_global(engine: Engine, attributes: Optional[AttributesFn]) -> Engine:
    """Replace the package-global engine + transform (the ``configure_for_*``
    siblings replace, so a test suite can reconfigure between cases)."""
    global _global_engine, _global_attributes
    with _configure_lock:
        _global_engine = engine
        _global_attributes = attributes or _identity_attributes
    return engine


def _apply_overrides(
    engine: Engine,
    flags: Optional[Mapping[str, bool]],
    configs: Optional[Mapping[str, Any]],
    experiments: Optional[Mapping[str, Any]],
) -> None:
    for name, value in (flags or {}).items():
        engine.override_flag(name, value)
    for name, value in (configs or {}).items():
        engine.override_config(name, value)
    for name, spec in (experiments or {}).items():
        group, params = spec  # (group, params)
        engine.override_experiment(name, group, params)


def configure_for_testing(
    *,
    modules: Optional[Iterable[Any]] = None,
    attributes: Optional[AttributesFn] = None,
    flags: Optional[Mapping[str, bool]] = None,
    configs: Optional[Mapping[str, Any]] = None,
    experiments: Optional[Mapping[str, Any]] = None,
    log_level: str = "warn",
    **engine_opts: Any,
) -> Engine:
    """Configure Shipeasy in **test mode** — no network, ever (no api key).

    Seed what the code under test should see, then read through the ordinary
    ``shipeasy.Client(user)``:

    >>> shipeasy.configure_for_testing(flags={"new_checkout": True})
    >>> shipeasy.Client({"user_id": "u_1"}).get_flag("new_checkout")
    True

    ``modules`` defaults to every module whose entry is imported (all of them
    under ``import shipeasy``). ``flags`` / ``configs`` / ``experiments`` are
    ``{name: bool}`` / ``{name: value}`` / ``{name: (group, params)}``; seeding
    one whose module is not started raises. Replaces any previous engine.
    """
    set_log_level(log_level)
    engine = Engine.for_testing(modules=_resolve_modules(modules, "loaded"), **engine_opts)
    _apply_overrides(engine, flags, configs, experiments)
    return _install_global(engine, attributes)


def configure_for_offline(
    snapshot: Optional[Mapping[str, Any]] = None,
    path: Optional[str] = None,
    *,
    modules: Optional[Iterable[Any]] = None,
    attributes: Optional[AttributesFn] = None,
    flags: Optional[Mapping[str, bool]] = None,
    configs: Optional[Mapping[str, Any]] = None,
    experiments: Optional[Mapping[str, Any]] = None,
    log_level: str = "warn",
) -> Engine:
    """Configure Shipeasy **offline** — the *real* rules from an in-memory
    ``snapshot={"flags": …, "experiments": …}`` or a JSON file ``path``, no
    network. Overrides layer on top (same shapes as
    :func:`configure_for_testing`); ``modules`` defaults the same way.
    Replaces any previous engine."""
    set_log_level(log_level)
    names = _resolve_modules(modules, "loaded")
    if path is not None:
        engine = Engine.from_file(path, modules=names)
    elif snapshot is not None:
        engine = Engine.from_snapshot(snapshot.get("flags"), snapshot.get("experiments"), modules=names)
    else:
        raise ValueError("configure_for_offline requires either snapshot= or path=")
    _apply_overrides(engine, flags, configs, experiments)
    return _install_global(engine, attributes)


def _require_global(fn_name: str) -> Engine:
    engine = _global_engine
    if engine is None:
        raise RuntimeError(f"shipeasy.{fn_name}(...) called before shipeasy.configure(api_key=...)")
    return engine


def on_change(fn: Callable[[], None]) -> Callable[[], None]:
    """Register a listener fired after a background poll fetches NEW data.
    Returns an unsubscribe callable. Requires ``configure(poll=True)``."""
    return _require_global("on_change").on_change(fn)


def clear_overrides() -> None:
    """Drop every on-the-spot flag/config/experiment override."""
    _require_global("clear_overrides").clear_overrides()


def bootstrap_script_tag(
    user: Optional[Mapping[str, Any]] = None,
    *,
    anon_id: Optional[str] = None,
    i18n_profile: Optional[str] = None,
    base_url: Optional[str] = None,
) -> str:
    """The SSR bootstrap ``<script>`` tag for a request (no key embedded). Every
    argument is optional; carries the started modules' evaluated state."""
    return _require_global("bootstrap_script_tag").bootstrap_script_tag(
        user, anon_id=anon_id, i18n_profile=i18n_profile, base_url=base_url
    )


def devtools_script_tag(
    project_id: Optional[str] = None,
    *,
    client_key: Optional[str] = None,
    base_url: Optional[str] = None,
    defer: bool = True,
) -> str:
    """The devtools overlay ``<script>`` tag (hosted ``se-devtools.js``; opens
    with Shift+Alt+S or ``?se=1``). Every argument falls back to configure()."""
    return _require_global("devtools_script_tag").devtools_script_tag(
        project_id, client_key=client_key, base_url=base_url, defer=defer
    )


def get_global_engine() -> Optional[Engine]:
    """Return the engine built by ``configure()`` (or ``None`` if not yet set)."""
    return _global_engine


def reset_global() -> None:
    """Drop the package-global engine + transform. Tests only."""
    global _global_engine, _global_attributes
    with _configure_lock:
        _global_engine = None
        _global_attributes = _identity_attributes
    _modules.reset_warnings()


class _UniverseHandle:
    """``engine.universe(name)``; ``assign(user)`` picks the ≤1 experiment."""

    __slots__ = ("_engine", "_name")

    def __init__(self, engine: Engine, name: str) -> None:
        self._engine = engine
        self._name = name

    def assign(self, user: Mapping[str, Any]) -> Assignment:
        return self._engine.assign_universe(self._name, user)


class _BoundUniverseHandle:
    """``Client.universe(name)``; ``assign()`` uses the client's bound user."""

    __slots__ = ("_engine", "_name", "_attributes")

    def __init__(self, engine: Engine, name: str, attributes: Mapping[str, Any]) -> None:
        self._engine = engine
        self._name = name
        self._attributes = attributes

    def assign(self) -> Assignment:
        try:
            if self._engine._feature("experiments", "Client.universe(...).assign") is None:
                return Assignment(None, None, {})
            return self._engine.assign_universe(self._name, self._attributes)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.universe(%s).assign() failed: %s", self._name, e)
            report_internal_error("Client.assign", e)
            return Assignment(None, None, {})


class Client:
    """A cheap, user-bound handle over the global engine built by ``configure()``.

    Construct one per user/request: ``shipeasy.Client(user)``. The configured
    ``attributes`` transform runs once here and the request-scoped anon-id is
    merged in, so no method takes a user argument. Each method delegates to its
    module by name (flags, experiments, events); a method whose module is not
    configured logs ONE warning and returns the not-ready default — it never
    raises.

    Raises ``RuntimeError`` if ``configure()`` has not been called.
    """

    __slots__ = ("_engine", "attributes")

    def __init__(self, user: Any) -> None:
        engine = _global_engine
        if engine is None:
            raise RuntimeError("shipeasy.Client(user) called before shipeasy.configure(api_key=...)")
        self._engine = engine
        self.attributes: Mapping[str, Any] = _anon_id.with_anon_id(_global_attributes(user))

    def get_flag(self, name: str, default: bool = False) -> bool:
        try:
            if not self._module("flags", "Client.get_flag"):
                return default
            return self._engine.get_flag(name, self.attributes, default)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_flag(%s) failed: %s", name, e)
            report_internal_error("Client.get_flag", e)
            return default

    def get_flag_detail(self, name: str) -> FlagDetail:
        try:
            if not self._module("flags", "Client.get_flag_detail"):
                return FlagDetail(value=False, reason=CLIENT_NOT_READY)
            return self._engine.get_flag_detail(name, self.attributes)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_flag_detail(%s) failed: %s", name, e)
            report_internal_error("Client.get_flag_detail", e)
            return FlagDetail(value=False, reason=CLIENT_NOT_READY)

    def get_config(
        self,
        name: str,
        decode: Optional[Callable[[Any], T]] = None,
        default: Optional[T] = None,
    ) -> Optional[T]:
        # Configs are not user-scoped.
        try:
            if not self._module("flags", "Client.get_config"):
                return default
            return self._engine.get_config(name, decode, default)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_config(%s) failed: %s", name, e)
            report_internal_error("Client.get_config", e)
            return default

    def universe(self, name: str) -> _BoundUniverseHandle:
        """A reusable handle bound to universe ``name`` AND this client's user:
        ``client.universe("checkout").assign()`` picks the ≤1 experiment the
        unit is pooled into, logs one exposure on the first param read, and
        returns an :class:`Assignment`. This is the sole experiment read path."""
        return _BoundUniverseHandle(self._engine, name, self.attributes)

    def get_killswitch(self, name: str, switch_key: Optional[str] = None) -> bool:
        try:
            if not self._module("flags", "Client.get_killswitch"):
                return False
            return self._engine.get_killswitch(name, switch_key)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_killswitch(%s) failed: %s", name, e)
            report_internal_error("Client.get_killswitch", e)
            return False

    def track(self, event_name: str, properties: Optional[Mapping[str, Any]] = None) -> None:
        """Record a conversion/metric event for the bound user (``user_id``
        else ``anonymous_id``). No-op in test/offline mode."""
        try:
            if not self._module("events", "Client.track"):
                return
            unit = self.attributes.get("user_id") or self.attributes.get("anonymous_id")
            if unit is None:
                return
            self._engine.track(unit, event_name, properties)
        except Exception as e:  # noqa: BLE001 — track must never raise into the caller
            _log.error("Client.track(%s) failed: %s", event_name, e)
            report_internal_error("Client.track", e)

    def _module(self, name: str, api: str) -> bool:
        """True when the engine started ``name``; otherwise warn once (per
        module + API) so the caller answers its documented default."""
        return self._engine._feature(name, api) is not None
