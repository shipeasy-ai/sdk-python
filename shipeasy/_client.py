from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from typing import Any, Callable, Mapping, Optional, Sequence, TypeVar

from ._eval import (
    ExperimentResult,
    Assignment,
    eval_gate,
    classify_experiment,
    merge_params,
    param_defaults_from_schema,
    _enabled,
)
from ._bootstrap import (
    _cdn_base,
    render_bootstrap_tag,
    render_devtools_tag,
    render_i18n_inline_data,
    render_i18n_tag,
)
from ._i18n_format import I18nFormat, locale_from_profile
from . import _i18n_message, _i18n_plurals
from ._sticky import StickyBucketStore, InMemoryStickyStore, StickyEntry
from ._detail import (
    FlagDetail,
    CLIENT_NOT_READY,
    FLAG_NOT_FOUND,
    OFF,
    OVERRIDE,
    RULE_MATCH,
    DEFAULT,
)
from ._telemetry import Telemetry, DEFAULT_TELEMETRY_URL
from ._env import is_production_env
from ._version import SDK_VERSION
from . import _anon_id
from . import _request_overrides
from . import _see
from . import _logging as _log
from ._logging import set_log_level
from ._see import Violation, build_see_event, SeeLimiter
from ._internal_report import report_internal_error, set_internal_report_context

T = TypeVar("T")
log = logging.getLogger("shipeasy")


def _with_anon_id(user: Mapping[str, Any]) -> Mapping[str, Any]:
    """Default ``anonymous_id`` to the request's ``__se_anon_id`` (set by the
    middleware) when the caller passed no explicit unit. A caller-supplied
    ``user_id``/``anonymous_id`` always wins; with no middleware this is a no-op.
    """
    if user.get("user_id") or user.get("anonymous_id"):
        return user
    anon = _anon_id.current()
    if not anon:
        return user
    merged = dict(user)
    merged["anonymous_id"] = anon
    return merged

_DEFAULT_BASE_URL = "https://api.shipeasy.ai"
_DEFAULT_POLL_INTERVAL = 30
# i18n strings-blob cache. The TTL is how stale a published edit may be on a
# server-rendered page; the timeout bounds how long a render can block on the
# CDN (same 2s budget as sdk-ts's fetchLabelsForSSR). A failed fetch is not
# retried for _I18N_FAILURE_BACKOFF seconds, so a CDN outage costs one slow
# render per profile per backoff window instead of one per request.
_DEFAULT_I18N_CACHE_TTL = 60.0
_I18N_FETCH_TIMEOUT = 2.0
_I18N_FAILURE_BACKOFF = 5.0


class Engine:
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
        sticky_store: Optional[StickyBucketStore] = None,
        log_level: str = "warn",
        disable_internal_error_reporting: bool = False,
        client_key: Optional[str] = None,
        profile: Optional[str] = None,
        project_id: Optional[str] = None,
        cdn_base_url: Optional[str] = None,
        dev_overrides: bool = False,
        i18n_cache_ttl: float = _DEFAULT_I18N_CACHE_TTL,
    ) -> None:
        # Set the SDK's internal log verbosity first, so any diagnostic emitted
        # during the rest of construction is already gated. An unknown value is
        # ignored (keeps the default "warn"); see _logging.py.
        set_log_level(log_level)
        self._api_key = api_key
        self._base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        # Deployment env, tagged onto see() error events (telemetry already
        # carries it separately).
        self._env = env
        # Environment-derived egress defaults (see _env.py). Both the master
        # network switch and usage telemetry default to ON in production and OFF
        # everywhere else, so a local/dev/CI run of an app embedding the SDK never
        # phones home unless it opts in. An explicit value always overrides.
        prod = is_production_env(env)
        # Master network gate. When off the SDK is fully OFFLINE: no fetch, no
        # track, no exposure, no see(), no telemetry — reads resolve against
        # overrides / in-code defaults. Reuses the test-mode machinery below.
        # Opt-in unsigned ``se_ov_dev`` URL-override cookie: honored only when the
        # option is on AND the process is non-production; in prod it is ignored
        # with ONE warning.
        self._dev_overrides = bool(dev_overrides) and not prod
        if dev_overrides and prod:
            _log.warn(
                "dev_overrides=True ignored: this process looks like production "
                "(the unsigned se_ov_dev cookie is never honored in production)"
            )
        self._network_enabled = is_network_enabled if is_network_enabled is not None else prod
        offline = not self._network_enabled
        # Per-evaluation usage telemetry: honour an explicit disable_telemetry,
        # else default to prod-on (off outside production). Forced off offline.
        telemetry_disabled = (disable_telemetry if disable_telemetry is not None else not prod) or offline
        # Attribute keys to strip from every outbound event ``properties`` bag
        # before POSTing to /collect (LD/Statsig ``privateAttributes``). The
        # server evaluates locally, so private attrs still drive targeting —
        # they just never leave the process on the telemetry path.
        self._private_attributes = list(private_attributes or [])
        # Pluggable sticky-bucketing store (doc 20 §2). Absent ⇒ deterministic.
        self._sticky_store = sticky_store
        # Per-evaluation usage telemetry. ON by default; pass
        # disable_telemetry=True to opt out. See _telemetry.py.
        self._telemetry = Telemetry(
            endpoint=telemetry_url or DEFAULT_TELEMETRY_URL,
            sdk_key=api_key,
            side="server",
            env=env,
            disabled=telemetry_disabled,
        )
        # SSR tag defaults. The tag helpers (i18n / bootstrap / devtools) take
        # every argument from here unless the callsite passes one, so a template
        # says ``shipeasy.i18n_script_tag()`` instead of repeating configuration
        # at each callsite. ``client_key`` is the PUBLIC client key — never the
        # server key, which must not reach a browser.
        self._client_key = client_key
        self._profile = profile
        self._project_id = project_id
        self._cdn_base_url = cdn_base_url
        # Missing-setting warnings, deduped per (helper, setting): a tag helper
        # runs on every render and one misconfiguration must not log per request.
        self._warned_tag_settings: set = set()
        # i18n strings blobs, per profile: profile -> (blob or None, expires_at
        # monotonic). In-process on purpose — every render of a page reads the
        # same blob, and a shared cache would add a dependency for no gain.
        self._i18n_cache_ttl = float(i18n_cache_ttl)
        self._i18n_cache: dict = {}
        self._i18n_lock = threading.Lock()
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
        # Local-override / test-mode state. ``_test_mode`` makes init()/track()
        # no-ops so the client never touches the network; the override maps win
        # over the fetched blob in the getters (Statsig-style local overrides).
        # A disabled master network switch reuses this exact machinery to enforce
        # "fully offline" — init()/track()/exposure/see() become no-ops and the
        # getters read from an empty seeded blob plus any overrides.
        self._test_mode = offline
        self._flag_overrides: dict[str, bool] = {}
        self._config_overrides: dict[str, Any] = {}
        self._experiment_overrides: dict[str, tuple[str, Any]] = {}
        # Change listeners: fired (in the poll thread) after a background fetch
        # returns NEW data (a 200, not a 304). Guarded by _lock. Never fired in
        # test/offline mode (no poll thread runs there).
        self._change_listeners: list[Callable[[], None]] = []
        # Bounded per-process exposure dedup (``uid:exp:group``) so auto-exposure
        # from repeated assign() calls doesn't spam /collect. Cleared past a soft
        # cap. Guarded by _lock.
        self._exposure_seen: set = set()
        # see() structured error reporting. Per-process spam guard; bound here so
        # repeated reports of the same issue collapse to one send.
        self._see_limiter = SeeLimiter()
        # Register as the default engine backing the package-level see() funcs
        # (last constructed wins — the server-SDK analog of TS's shipeasy({key})).
        _see.set_default_client(self)
        # Wire the internal self-monitoring channel: when a last-resort guard
        # swallows one of the SDK's OWN internal errors, it also ships a see
        # event to Shipeasy's own project (baked-in destination, distinct from
        # this consumer's see() path). ON by default; opt out with
        # disable_internal_error_reporting; forced off in test/offline mode.
        set_internal_report_context(
            side="server",
            sdk_version=SDK_VERSION,
            enabled=(not disable_internal_error_reporting) and not offline,
        )
        # When the master network switch is off, seed empty blobs and mark the
        # client initialized so getters resolve immediately against overrides /
        # in-code defaults — no fetch will ever run (init()/init_once() are gated
        # by _test_mode above).
        if offline:
            self._flags_blob = {}
            self._exps_blob = {}
            self._initialized = True

    @classmethod
    def for_testing(cls, **engine_opts: Any) -> "Engine":
        """Build a no-network client for tests. Telemetry is disabled,
        ``init()``/``init_once()`` are no-ops (never fetch), ``track()`` is a
        no-op, and no api_key is required. The client is immediately usable:
        getters resolve against an empty blob plus whatever you seed via the
        ``override_*`` setters. Extra keyword options (``client_key``,
        ``profile``, ``project_id``, ``cdn_base_url`` …) are passed through.
        """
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
        """Build an offline client from in-memory blobs (no network, ever).

        ``flags`` is the body of ``/sdk/flags`` (``{"gates": ..., "configs":
        ...}``) and ``experiments`` is the body of ``/sdk/experiments``
        (``{"experiments": ..., "universes": ...}``). Reuses the test-mode
        plumbing: telemetry is off, ``init()``/``init_once()``/``track()`` are
        no-ops, and the client is already initialized — but evaluations run the
        *real* eval logic against the snapshot. ``override_*`` setters still
        apply on top.
        """
        dev = engine_opts.pop("dev_overrides", False)
        client = cls(
            api_key="",
            disable_telemetry=True,
            disable_internal_error_reporting=True,
            **engine_opts,
        )
        client._dev_overrides = bool(dev)  # offline counts as non-production
        client._test_mode = True
        client._flags_blob = dict(flags) if flags else {}
        client._exps_blob = dict(experiments) if experiments else {}
        client._initialized = True
        return client

    @classmethod
    def from_file(cls, path: str) -> "Engine":
        """Build an offline client from a JSON file (no network, ever).

        The file is ``{"flags": <body of /sdk/flags>, "experiments": <body of
        /sdk/experiments>}``. Both blobs are optional. See ``from_snapshot``.
        """
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls.from_snapshot(data.get("flags"), data.get("experiments"))

    def override_flag(self, name: str, value: bool) -> None:
        """Force ``get_flag(name)`` to return ``value`` regardless of the blob."""
        self._flag_overrides[name] = value

    def override_config(self, name: str, value: Any) -> None:
        """Force ``get_config(name)`` to return ``value`` regardless of the blob."""
        self._config_overrides[name] = value

    def override_experiment(self, name: str, group: str, params: Any) -> None:
        """Force the experiment ``name`` to report the unit as enrolled in
        ``group`` with ``params``. A pure override seam (mirrors ts-sdk and the
        other SDKs): it wins over blob evaluation in the override→classify path,
        so it surfaces through ``universe(name).assign()`` **only for an
        experiment that already exists and is running in the loaded blob** — the
        universe's candidate list drives assignment. It does not synthesize an
        experiment or universe into the blob."""
        self._experiment_overrides[name] = (group, params)

    def clear_overrides(self) -> None:
        """Drop every flag/config/experiment override."""
        self._flag_overrides.clear()
        self._config_overrides.clear()
        self._experiment_overrides.clear()

    def on_change(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Register a listener fired after a background poll fetches NEW data
        (a 200, not a 304). Returns an unsubscribe callable. Listeners never
        fire in test/offline mode (no poll thread runs). Each listener is
        called in a try/except so one failing listener can't break the others.
        """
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
        if self._test_mode:
            return
        self._fetch_all()
        self._initialized = True
        self._start_poll()

    def init_once(self) -> None:
        if self._test_mode or self._initialized:
            return
        self._fetch_all()
        self._initialized = True

    def destroy(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
            self._thread = None

    def get_flag_detail(self, name: str, user: Mapping[str, Any]) -> FlagDetail:
        """Evaluate ``name`` and report both the value and *why* it resolved
        that way. The reason is computed at the boundary without touching
        ``eval_gate``. The "gate" telemetry beacon is emitted exactly once here
        (steps 2-5) and never on an override.

        Fail-safe: any unexpected internal error is logged and reported as a
        not-ready detail (``value=False``) — this runtime read never raises.
        """
        try:
            return self._get_flag_detail(name, user)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_flag_detail(%s) failed: %s", name, e)
            report_internal_error("flags.get_detail", e)
            return FlagDetail(value=False, reason=CLIENT_NOT_READY)

    def _get_flag_detail(self, name: str, user: Mapping[str, Any]) -> FlagDetail:
        # 1. Override wins — short-circuit before telemetry (like the override path).
        if name in self._flag_overrides:
            return FlagDetail(value=self._flag_overrides[name], reason=OVERRIDE)
        # 1b. Signed DevTools cookie override (request-scoped), then normal eval.
        ov_gates = (_request_overrides.current() or {}).get("gates") or {}
        if isinstance(ov_gates.get(name), bool):
            return FlagDetail(value=ov_gates[name], reason=OVERRIDE)

        self._telemetry.emit("gate", name)

        # 2. Not initialized — no blob to evaluate against.
        if not self._initialized:
            return FlagDetail(value=False, reason=CLIENT_NOT_READY)

        with self._lock:
            gate = (self._flags_blob or {}).get("gates", {}).get(name)

        # 3. Gate absent from the blob.
        if not gate:
            return FlagDetail(value=False, reason=FLAG_NOT_FOUND)

        # 4. Gate present but disabled (same predicate eval_gate uses).
        if not _enabled(gate.get("enabled")):
            return FlagDetail(value=False, reason=OFF)

        # 5. Evaluate (targeting + rollout).
        result = eval_gate(gate, _with_anon_id(user))
        return FlagDetail(value=result, reason=RULE_MATCH if result else DEFAULT)

    def get_flag(
        self, name: str, user: Mapping[str, Any], default: bool = False
    ) -> bool:
        """Return the flag's boolean value. ``default`` is returned only when
        the flag CANNOT be evaluated — the client isn't initialized or the gate
        isn't in the blob — never when it simply evaluates to False.

        Fail-safe: any unexpected internal error is logged and ``default`` is
        returned — this runtime read never raises.
        """
        try:
            detail = self.get_flag_detail(name, user)
            if detail.reason in (CLIENT_NOT_READY, FLAG_NOT_FOUND):
                return default
            return detail.value
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_flag(%s) failed: %s", name, e)
            report_internal_error("flags.get", e)
            return default

    def get_config(
        self,
        name: str,
        decode: Optional[Callable[[Any], T]] = None,
        default: Optional[T] = None,
    ) -> Optional[T]:
        """Return config ``name`` (optionally ``decode``-d), or ``default``.

        Fail-safe: a ``decode`` failure logs at warn and returns ``default``;
        any other unexpected internal error logs at error and returns
        ``default`` — this runtime read never raises.
        """
        try:
            return self._get_config(name, decode, default)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_config(%s) failed: %s", name, e)
            report_internal_error("configs.get", e)
            return default

    def _get_config(
        self,
        name: str,
        decode: Optional[Callable[[Any], T]] = None,
        default: Optional[T] = None,
    ) -> Optional[T]:
        ov_configs = (_request_overrides.current() or {}).get("configs") or {}
        if name in self._config_overrides or name in ov_configs:
            value = (
                self._config_overrides[name]
                if name in self._config_overrides
                else ov_configs[name]
            )
            if decode is None:
                return value
            try:
                return decode(value)
            except Exception as e:  # noqa: BLE001
                _log.warn("get_config(%s) decode failed: %s", name, e)
                return default
        self._telemetry.emit("config", name)
        with self._lock:
            entry = (self._flags_blob or {}).get("configs", {}).get(name)
        if not entry:
            return default
        value = entry.get("value")
        if decode is None:
            return value
        try:
            return decode(value)
        except Exception as e:  # noqa: BLE001
            _log.warn("get_config(%s) decode failed: %s", name, e)
            return default

    def _eval_experiment_standing(
        self, name: str, exp: Mapping[str, Any], user: Mapping[str, Any]
    ):
        """Evaluate one experiment by name for ``user`` — override → full classify
        pipeline (targeting → universe holdout → holdout gate → sticky →
        allocation → group), merging the universe defaults under the assigned
        variant (§B2). Internal: the public surface is
        ``universe(name).assign(user)``. Reused by the SSR ``evaluate()`` bootstrap
        (keyed by experiment name) and by ``assign_universe``. Returns an
        ``ExpStanding``.
        """
        from ._eval import ExpStanding

        with self._lock:
            flags_blob = self._flags_blob
            exps_blob = self._exps_blob
        universe_name = exp.get("universe")
        universe = (
            (exps_blob or {}).get("universes", {}).get(universe_name)
            if universe_name
            else None
        )
        param_defaults = param_defaults_from_schema(
            universe.get("param_schema") if universe else None
        )
        if name in self._experiment_overrides:
            group, params = self._experiment_overrides[name]
            return ExpStanding(
                state="group", group=group, params=merge_params(param_defaults, params)
            )
        ov_exps = (_request_overrides.current() or {}).get("exps") or {}
        if isinstance(ov_exps.get(name), str):
            group = ov_exps[name]
            gparams = next(
                (g.get("params") for g in (exp.get("groups") or []) if g.get("name") == group),
                None,
            )
            return ExpStanding(
                state="group", group=group, params=merge_params(param_defaults, gparams)
            )
        if flags_blob is None or exps_blob is None:
            return ExpStanding(state="out")
        if exp.get("status") != "running":
            return ExpStanding(state="out")

        holdout_range = universe.get("holdout_range") if universe else None

        def _eval_gate_fn(gname: str) -> bool:
            gate = (flags_blob or {}).get("gates", {}).get(gname)
            return bool(gate and eval_gate(gate, user))

        return classify_experiment(
            exp,
            user,
            holdout_range,
            param_defaults,
            _eval_gate_fn,
            exp_name=name,
            sticky_store=self._sticky_store,
        )

    def assign_universe(self, universe_name: str, user: Mapping[str, Any]) -> Assignment:
        """Assign ``user`` within ``universe_name``. A universe is a
        mutual-exclusion pool, so a unit lands in **at most one** experiment; the
        returned :class:`Assignment` exposes the variant + resolved params and
        auto-logs a single exposure when enrolled. An un-enrolled unit still
        resolves ``get()`` to the universe defaults. Never throws. This is the
        sole experiment read path (there is no ``get_experiment`` — a caller asks
        a universe, not an experiment).
        """
        try:
            return self._assign_universe(universe_name, _with_anon_id(user))
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("assign(%s) failed: %s", universe_name, e)
            report_internal_error("experiments.assign", e)
            return Assignment(None, None, {})

    def _assign_universe(self, universe_name: str, user: Mapping[str, Any]) -> Assignment:
        self._telemetry.emit("experiment", universe_name)
        with self._lock:
            exps_blob = self._exps_blob
        universe = (
            (exps_blob or {}).get("universes", {}).get(universe_name)
            if universe_name
            else None
        )
        param_defaults = param_defaults_from_schema(
            universe.get("param_schema") if universe else None
        )

        def _not_enrolled() -> Assignment:
            return Assignment(None, None, param_defaults or {})

        if exps_blob is None:
            return _not_enrolled()

        # Candidate running experiments in this universe. Deterministic order:
        # pool-slice offset asc (slices are disjoint so ≤1 matches under pooling),
        # then name. A universe-held-out or unallocated unit falls through to the
        # defaults-only handle.
        candidates = [
            (n, e)
            for n, e in (exps_blob.get("experiments") or {}).items()
            if e.get("universe") == universe_name and e.get("status") == "running"
        ]
        candidates.sort(key=lambda item: (item[1].get("poolOffsetBp") or 0, item[0]))

        for name, exp in candidates:
            standing = self._eval_experiment_standing(name, exp, user)
            if standing.state == "group":
                group = standing.group or "control"
                # On-read exposure (spec step 7): defer the single exposure to
                # the first param read via the callback, instead of firing it
                # here at assign time.
                return Assignment(
                    name,
                    standing.group,
                    standing.params or {},
                    lambda n=name, g=group: self._post_exposure(user, n, g),
                )
            # "holdout"/"out": try the next candidate — under pooling only one
            # slice can match, so the loop naturally lands on the winner.
        return _not_enrolled()

    def universe(self, name: str) -> "_UniverseHandle":
        """The universe-first experiment read entry point:
        ``engine.universe("checkout").assign(user)``. Returns a reusable handle
        bound to one universe; ``assign(user)`` picks the ≤1 experiment the unit
        is pooled into and auto-logs a single exposure. See ``assign_universe``.
        """
        return _UniverseHandle(self, name)

    def get_killswitch(self, name: str, switch_key: Optional[str] = None) -> bool:
        """Return whether kill switch ``name`` is engaged (the feature is
        killed). In this SDK kill switches ride the flags blob alongside gates
        and are folded into gate evaluation; ``get_killswitch`` reads that same
        signal at the boundary. With ``switch_key`` it reports a named per-key
        override (the dashboard "switches" feature) when present, falling back to
        the kill switch's top-level value otherwise. Returns ``False`` (not
        killed) when the client isn't initialized or the switch is absent.

        Fail-safe: any unexpected internal error is logged and ``False`` is
        returned — this runtime read never raises.
        """
        try:
            if switch_key is None:
                ov_gates = (_request_overrides.current() or {}).get("gates") or {}
                if isinstance(ov_gates.get(name), bool):
                    return ov_gates[name]
            with self._lock:
                entry = (self._flags_blob or {}).get("killswitches", {}).get(name)
            if not entry:
                return False
            if switch_key is not None:
                switches = entry.get("switches") or {}
                if switch_key in switches:
                    return bool(_enabled(switches[switch_key]))
            return bool(_enabled(entry.get("value", entry.get("enabled"))))
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_killswitch(%s) failed: %s", name, e)
            report_internal_error("killswitch.get", e)
            return False

    def _strip_private(
        self, properties: Optional[Mapping[str, Any]]
    ) -> Optional[dict]:
        """Drop caller-marked private attributes from an outbound props bag."""
        if not properties:
            return None
        if not self._private_attributes:
            return dict(properties)
        return {
            k: v for k, v in properties.items() if k not in self._private_attributes
        }

    def evaluate(self, user: Mapping[str, Any]) -> dict:
        """Batch-evaluate every loaded gate, config and experiment for ``user``
        into a bootstrap payload (``{flags, configs, experiments, killswitches}``)
        keyed to match the browser SDK's ``window.__SE_BOOTSTRAP`` shape. Local
        overrides win. Killswitches are folded into per-gate evaluation, so the
        standalone ``killswitches`` map is empty for this SDK. No telemetry.
        """
        user = _with_anon_id(user)
        req_ov = _request_overrides.current() or {}
        with self._lock:
            flags_blob = self._flags_blob or {}
            exps_blob = self._exps_blob or {}
            flag_ov = {
                **{k: v for k, v in (req_ov.get("gates") or {}).items() if isinstance(v, bool)},
                **self._flag_overrides,
            }
            config_ov = {**(req_ov.get("configs") or {}), **self._config_overrides}

        flags: dict = {}
        for name, gate in (flags_blob.get("gates") or {}).items():
            flags[name] = flag_ov[name] if name in flag_ov else eval_gate(gate, user)

        configs: dict = {}
        for name, entry in (flags_blob.get("configs") or {}).items():
            configs[name] = (
                config_ov[name] if name in config_ov else (entry or {}).get("value")
            )

        # Per-universe param defaults so the client can resolve
        # ``universe(name).get()`` to a default even when the unit is not enrolled
        # anywhere in the universe. Only universes with running experiments listed.
        universes: dict = {}
        experiments: dict = {}
        for name, exp in (exps_blob.get("experiments") or {}).items():
            uni_name = exp.get("universe")
            if uni_name is not None and uni_name not in universes:
                uni = (exps_blob.get("universes") or {}).get(uni_name)
                universes[uni_name] = {
                    "defaults": param_defaults_from_schema(
                        uni.get("param_schema") if uni else None
                    )
                    or {}
                }
            standing = self._eval_experiment_standing(name, exp, user)
            if standing.state == "group":
                experiments[name] = {
                    "inExperiment": True,
                    "group": standing.group,
                    "params": standing.params or {},
                    "universe": uni_name,
                }
            else:
                experiments[name] = {
                    "inExperiment": False,
                    "group": "control",
                    "params": {},
                    "universe": uni_name,
                }

        return {
            "flags": flags,
            "configs": configs,
            "experiments": experiments,
            "killswitches": {},
            "universes": universes,
        }

    def _warn_missing_tag_setting(self, fn_name: str, setting: str, value: Optional[str]) -> None:
        """A tag built with no key / project id is not an error — it renders, and
        the browser bundle reports what it needs — but it is never what the
        caller wanted. Logged once per (helper, setting)."""
        if value:
            return
        seen = f"{fn_name}.{setting}"
        if seen in self._warned_tag_settings:
            return
        self._warned_tag_settings.add(seen)
        _log.warn(
            "%s: no %s — pass it, or set %s=... in configure(); "
            "the tag will render without it",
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
        """Return the cross-platform SSR bootstrap ``<script>`` tag for a request.
        ``/sdk/runtime.js`` reads its ``data-*`` attributes, installs
        ``window.shipeasy``, republishes ``window.__SE_BOOTSTRAP`` and writes the
        anon cookie. No key embedded.

        Every argument is optional: ``user`` defaults to an anonymous request,
        ``i18n_profile`` to the configured ``profile``, ``base_url`` to the
        configured ``cdn_base_url``.
        """
        user = user or {}
        return render_bootstrap_tag(
            self.evaluate(user),
            anon_id=anon_id,
            identity=user,
            i18n_profile=i18n_profile or self._profile or "en:prod",
            base_url=base_url or self._cdn_base_url,
        )

    def i18n_script_tag(
        self,
        client_key: Optional[str] = None,
        profile: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        hide_until_ready: bool = False,
    ) -> str:
        """Return the i18n loader ``<script>`` tag (uses the PUBLIC client key).

        Every argument is optional and falls back to ``configure()``:
        ``client_key`` to the configured ``client_key``, ``profile`` to
        ``profile``, ``base_url`` to ``cdn_base_url``. ``hide_until_ready``
        keeps the page hidden until the loader has applied strings.
        """
        key = client_key or self._client_key
        self._warn_missing_tag_setting("i18n_script_tag", "client_key", key)
        return render_i18n_tag(
            key or "",
            profile or self._profile or "en:prod",
            base_url=base_url or self._cdn_base_url,
            hide_until_ready=hide_until_ready,
        )

    # ------------------------------------------------------------------
    # Server-side i18n: t(), locale, formatters, inline data + head tags.
    # Same surface as sdk-ruby's view helpers and sdk-ts's i18n facade
    # (shipeasy ops #743 / #744 / #740).
    # ------------------------------------------------------------------

    def _i18n_profile(self, profile: Optional[str]) -> str:
        return profile or self._profile or "en:prod"

    def i18n_labels(self, profile: Optional[str] = None) -> Optional[dict]:
        """Return the profile's published strings blob
        (``{"locale": ..., "strings": {key: value}}``), or ``None`` when it
        cannot be fetched. Never raises.

        Publishing is PROFILE-WIDE: the whole profile is one blob served from
        ``/sdk/i18n/strings`` (the endpoint the browser loader uses), so there is
        no sub-profile unit to select. Cached in-process per profile for
        ``i18n_cache_ttl`` seconds; a failed re-fetch keeps serving the stale
        copy rather than regressing every string to its key. Offline / test
        mode never fetches.
        """
        try:
            if self._test_mode:
                return None
            prof = self._i18n_profile(profile)
            now = time.monotonic()
            with self._i18n_lock:
                hit = self._i18n_cache.get(prof)  # (blob or None, expires_at)
            if hit is not None and now < hit[1]:
                return hit[0]
            fresh = self._fetch_i18n_labels(prof)
            backoff = min(self._i18n_cache_ttl, _I18N_FAILURE_BACKOFF)
            # A failed re-fetch keeps the stale blob (retried after the backoff)
            # rather than regressing every string to its key.
            blob = fresh if fresh is not None else (hit[0] if hit is not None else None)
            expires = now + (self._i18n_cache_ttl if fresh is not None else backoff)
            with self._i18n_lock:
                self._i18n_cache[prof] = (blob, expires)
            return blob
        except Exception as e:  # noqa: BLE001 — a render must never fail on i18n
            _log.warn("i18n: label lookup failed: %s", e)
            return None

    def _fetch_i18n_labels(self, profile: str) -> Optional[dict]:
        """One GET of the strings blob. Failure → None, logged at warn."""
        # The public client key is what the endpoint is built for; the server key
        # also works (the route accepts it for server-side use), so an app that
        # configured only api_key still gets SSR strings.
        key = self._client_key or self._api_key
        if not key:
            self._warn_missing_tag_setting("t", "client_key", key)
            return None
        url = (
            f"{_cdn_base(self._cdn_base_url)}/sdk/i18n/strings?profile="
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
        except Exception as e:  # noqa: BLE001
            _log.warn("i18n: failed to fetch labels for profile %r: %s", profile, e)
            return None

    def i18n_locale(self, profile: Optional[str] = None) -> str:
        """BCP 47 locale for ``profile`` (default: the configured profile): the
        fetched blob's ``locale``, else the profile's language (``"ru"`` for
        ``"ru:prod"``), else ``"en"``. Never raises."""
        try:
            blob = self.i18n_labels(profile)
            loc = blob.get("locale") if blob else None
            if isinstance(loc, str) and loc:
                return loc
            return locale_from_profile(self._i18n_profile(profile)) or "en"
        except Exception:  # noqa: BLE001
            return "en"

    def i18n_format(self, profile: Optional[str] = None) -> I18nFormat:
        """Formatters (``date`` / ``time`` / ``number`` / ``currency`` / ``list``
        / ``relative``) bound to :meth:`i18n_locale` for ``profile``."""
        return I18nFormat(self.i18n_locale(profile))

    def t(
        self,
        key: str,
        fallback: Any = None,
        variables: Optional[Mapping[str, Any]] = None,
        *,
        profile: Optional[str] = None,
        **kw: Any,
    ) -> str:
        """Translate ``key`` server-side for ``profile`` (default: configured).

        Same contract as sdk-ts's ``i18n.t(key, fallback, vars)`` and
        sdk-ruby's ``Shipeasy::I18n.t``: a missing key — or a profile whose
        strings can't be fetched — renders ``fallback`` (with the same
        variables and plural rules); with no fallback, the key.

        Variables come as a mapping, keywords, or both (``t("q.count",
        count=5)``). A mapping in the ``fallback`` position is taken as the
        variables, so ``t("k", {"count": 2})`` keeps working. Values and
        fallbacks are ICU messages (the subset every Shipeasy renderer shares):
        ``{{var}}`` / ``{var}``, ``{n, number[, integer|percent]}``,
        ``{d, date|time[, short|medium|long|full]}``, ``{n, plural, …}`` (with
        ``offset:k`` / ``=N``), ``{n, selectordinal, …}`` and
        ``{g, select, …}``; a missing variable leaves its argument verbatim.
        A numeric ``count`` picks ``key.<category>`` (CLDR:
        zero/one/two/few/many/other), then ``key.other``, then ``key``.
        Test/offline mode returns the key verbatim so assertions see stable
        data. Never raises.
        """
        try:
            if isinstance(fallback, Mapping):
                merged = dict(fallback)
                merged.update(variables or {})
                variables, fallback = merged, None
            vars_: dict = dict(variables or {})
            if kw:
                vars_.update(kw)
            if self._test_mode:
                return key
            blob = self.i18n_labels(profile)
            strings = blob.get("strings") if blob else None
            if not isinstance(strings, Mapping):
                strings = None
            locale = (blob.get("locale") if blob else None) or self._i18n_profile(profile).split(":")[0]
            value: Any = None
            if strings is not None:
                for k in _i18n_plurals.candidate_keys(key, vars_, locale):
                    if strings.get(k) is not None:
                        value = strings[k]
                        break
            if value is None:
                value = fallback if fallback is not None else key
            return _i18n_message.format_message(value, vars_, locale)
        except Exception as e:  # noqa: BLE001
            _log.warn("i18n: t(%r) failed: %s", key, e)
            return fallback if isinstance(fallback, str) else key

    def i18n_inline_data(self, profile: Optional[str] = None) -> str:
        """Return ``<script id="i18n-data" type="application/json">`` carrying the
        profile's strings blob, so the browser loader applies translations on
        first paint without a round-trip. Empty string when no blob is
        available. JSON is escaped so a value cannot close the element."""
        try:
            blob = self.i18n_labels(profile)
            return render_i18n_inline_data(blob) if blob else ""
        except Exception as e:  # noqa: BLE001
            _log.warn("i18n: inline data failed: %s", e)
            return ""

    def i18n_head_tags(
        self,
        profile: Optional[str] = None,
        *,
        hide_until_ready: bool = False,
    ) -> str:
        """Inline data + loader tag for ``<head>``, both for the SAME profile."""
        # Same profile on both halves: the loader re-fetches whatever its
        # data-profile names, so a loader left on the configured profile would
        # replace the inlined per-user language with the default one
        # (sdk-ruby #740).
        prof = self._i18n_profile(profile)
        parts = [
            self.i18n_inline_data(prof),
            self.i18n_script_tag(profile=prof, hide_until_ready=hide_until_ready),
        ]
        return "\n".join(p for p in parts if p)

    def devtools_script_tag(
        self,
        project_id: Optional[str] = None,
        *,
        client_key: Optional[str] = None,
        base_url: Optional[str] = None,
        defer: bool = True,
    ) -> str:
        """Return the devtools overlay ``<script>`` tag — the hosted
        ``se-devtools.js`` bundle, which opens with Shift+Alt+S or on any page
        loaded with ``?se=1``.

        Every argument is optional and falls back to ``configure()``:
        ``project_id`` to the configured ``project_id``, ``client_key`` to
        ``client_key``, ``base_url`` to ``cdn_base_url``. ``defer`` (default
        ``True``) keeps the overlay off the critical rendering path.
        """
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

    def track(self, user_id: str, event_name: str, properties: Optional[Mapping[str, Any]] = None) -> None:
        """Fire-and-forget a metric event. Fail-safe: any unexpected internal
        error is logged and swallowed — this runtime method never raises."""
        try:
            if self._test_mode:
                return
            safe_props = self._strip_private(properties)
            body = {
                "events": [{
                    "type": "metric",
                    "event_name": event_name,
                    "user_id": str(user_id),
                    "ts": int(time.time() * 1000),
                    **({"properties": safe_props} if safe_props is not None else {}),
                }]
            }
            data = json.dumps(body).encode("utf-8")
            threading.Thread(
                target=self._post_silent,
                args=("/collect", data),
                daemon=True,
            ).start()
        except Exception as e:  # noqa: BLE001 — track must never raise into the caller
            _log.error("track(%s) failed: %s", event_name, e)
            report_internal_error("track", e)

    def _post_exposure(
        self, user: Mapping[str, Any], experiment: str, group: str
    ) -> None:
        """POST a single exposure for an enrolled ``(user, experiment, group)``.
        Deduped per process (bounded set) so repeated ``assign()`` calls in one
        server don't spam ``/collect``. Fire-and-forget; no-op in test mode. This
        is how ``assign_universe`` auto-logs — the browser's auto-exposure parity
        for SSR. Fail-safe: any unexpected internal error is logged and swallowed.
        """
        try:
            if self._test_mode:
                return
            uid = user.get("user_id") or user.get("anonymous_id")
            dedup_key = f"{uid or ''}:{experiment}:{group}"
            with self._lock:
                if dedup_key in self._exposure_seen:
                    return
                if len(self._exposure_seen) > 5000:
                    self._exposure_seen.clear()
                self._exposure_seen.add(dedup_key)
            event: dict = {
                "type": "exposure",
                "experiment": experiment,
                "group": group,
                "ts": int(time.time() * 1000),
            }
            if user.get("user_id") is not None:
                event["user_id"] = user["user_id"]
            if user.get("anonymous_id") is not None:
                event["anonymous_id"] = user["anonymous_id"]
            body = {"events": [event]}
            data = json.dumps(body).encode("utf-8")
            threading.Thread(
                target=self._post_silent,
                args=("/collect", data),
                daemon=True,
            ).start()
        except Exception as e:  # noqa: BLE001 — exposure must never raise
            _log.error("exposure(%s) failed: %s", experiment, e)
            report_internal_error("exposure", e)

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

    # ---- see() structured error reporting ----

    def see(self, problem: Any) -> "_see._SeeChain":
        """Report a caught exception (or thrown non-exception). Fire-and-forget;
        never blocks or throws into the request path. Terminate with
        ``.to(outcome)``::

            client.see(e).causes_the("checkout").to("use cached prices")
        """
        return _see._SeeChain(problem, self._dispatch_see)

    def see_violation(self, name: str) -> "_see._SeeChain":
        """Report a non-exception problem. The name is a stable fingerprint key —
        put variable data in ``.extras()``, never the name."""
        return _see._SeeChain(Violation(name), self._dispatch_see)

    # camelCase alias for cross-SDK muscle memory.
    seeViolation = see_violation

    def control_flow_exception(self, err: Any) -> "_see._ControlFlowChain":
        """Mark an exception as expected control flow — reports nothing."""
        return _see._ControlFlowChain(err)

    controlFlowException = control_flow_exception

    def _dispatch_see(self, built: "_see._BuiltChain") -> None:
        """Build the wire event and fire-and-forget POST it to /collect. No-op in
        test mode. Spam-guarded. Never raises into caller code."""
        if self._test_mode:
            return
        try:
            ev = build_see_event(
                built.problem,
                built.subject,
                built.outcome,
                self._strip_private(built.extras),
                side="server",
                sdk_version=SDK_VERSION,
                env=self._env,
                correlation_id=_see.current_correlation_id(),
            )
            if not self._see_limiter.should_send(ev):
                return
            data = json.dumps({"events": [ev]}).encode("utf-8")
            threading.Thread(
                target=self._post_silent,
                args=("/collect", data),
                daemon=True,
            ).start()
        except Exception as e:  # noqa: BLE001 — reporting must never raise
            _log.warn("see() send failed: %s", e)

    def _start_poll(self) -> None:
        def loop() -> None:
            while not self._stop.wait(self._poll_interval):
                try:
                    if self._fetch_all():
                        # New data (a 200, not a 304) arrived on this poll.
                        self._notify_change()
                except Exception as e:  # noqa: BLE001
                    _log.warn("background poll failed: %s", e)
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def _fetch_all(self) -> bool:
        """Fetch both blobs. Returns True if either returned NEW data (200)."""
        interval, flags_changed = self._fetch_flags()
        exps_changed = self._fetch_exps()
        if interval and interval != self._poll_interval:
            self._poll_interval = interval
        return flags_changed or exps_changed

    def _fetch_flags(self) -> tuple[Optional[int], bool]:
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

    def _http_get(self, path: str, etag: Optional[str]) -> tuple[int, Mapping[str, str], bytes]:
        headers = {"X-SDK-Key": self._api_key}
        if etag:
            headers["If-None-Match"] = etag
        req = urllib.request.Request(f"{self._base_url}{path}", headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read() if e.fp else b""


# ---------------------------------------------------------------------------
# Global configure() + the lightweight, user-bound Client.
#
# The two-part front door (mirrors the TS reference in
# packages/ts-sdk/src/server/index.ts):
#
#   import shipeasy
#   shipeasy.configure(api_key="srv_...", attributes=lambda u: {"user_id": u.id})
#   shipeasy.Client(user).get_flag("new_checkout")
#
# ``configure()`` builds ONE Engine (first-config-wins) and stores it as the
# package-global engine, plus the ``attributes`` transform. ``Client(user)`` is
# cheap: it reads that global engine, applies the transform + the existing
# anon-id merge once at construction, and forwards each call with the bound
# attribute map.
# ---------------------------------------------------------------------------

AttributesFn = Callable[[Any], Mapping[str, Any]]


def _identity_attributes(user: Any) -> Mapping[str, Any]:
    """Default transform: the user object IS already the attribute map."""
    return user


_global_engine: Optional[Engine] = None
_global_attributes: AttributesFn = _identity_attributes
_configure_lock = threading.Lock()


def configure(
    api_key: str,
    *,
    attributes: Optional[AttributesFn] = None,
    init: bool = True,
    poll: bool = False,
    **engine_opts: Any,
) -> Engine:
    """Configure Shipeasy: store the api key + the ``attributes`` transform once
    at process start, then read per request with ``shipeasy.Client(user)``.

    First-config-wins: the first call wires everything up; later calls are a
    no-op and return the same handle. Pass any advanced option as a keyword
    (``base_url``, ``env``, ``is_network_enabled``, ``disable_telemetry``,
    ``private_attributes``, ``sticky_store``, ``log_level`` …) — see the
    configuration docs.

    Environment-derived egress defaults: the master network switch
    (``is_network_enabled``) and usage telemetry (``disable_telemetry``) both
    default to ON in production and OFF in every other environment, so the SDK is
    QUIET BY DEFAULT on a dev machine or in CI — it makes no outbound request
    unless it opts in. "Production" is decided by ``SHIPEASY_ENV`` /
    ``APP_ENV`` / ``ENV`` / ``PYTHON_ENV`` (``production``/``prod`` ⇒ prod),
    falling back to the ``env`` option (default ``"prod"``). Pass
    ``is_network_enabled=True`` (or set ``SHIPEASY_ENV=production``) to restore
    outbound requests outside production; ``is_network_enabled=False`` forces the
    SDK fully offline (reads resolve against overrides / in-code defaults).

    ``log_level`` (default ``"warn"``) tunes the SDK's own internal diagnostics —
    one of ``"silent" | "error" | "warn" | "info" | "debug"``. It only gates the
    SDK's log output; the runtime read/track/see methods stay fail-safe and never
    raise regardless of the level.

    ``attributes`` is a function from *your* user object to the Shipeasy
    attribute map (``{"user_id": ..., "anonymous_id": ..., <targeting attrs>}``)
    that every bound ``Client`` evaluation uses. Default = identity (the user
    object is assumed to already be the attribute map).

    Fetch behaviour:

    - default (``init=True``) — a one-shot fetch is kicked off fire-and-forget so
      the first ``Client(user).get_flag(...)`` resolves against real rules. Ideal
      for serverless / short-lived processes.
    - ``poll=True`` — start the **background poll** (initial fetch + periodic
      refresh) for a long-running server, so flags stay fresh without a redeploy.
      No need to touch any lower-level object — configuration owns the lifecycle.

    (For tests use :func:`configure_for_testing`; for an offline snapshot use
    :func:`configure_for_offline` — both are drop-in siblings of this function.)
    """
    global _global_engine, _global_attributes
    with _configure_lock:
        if _global_engine is not None:
            return _global_engine
        engine = Engine(api_key, **engine_opts)
        _global_engine = engine
        _global_attributes = attributes or _identity_attributes
    if poll:
        # Background poll: initial fetch + periodic refresh (daemon thread).
        threading.Thread(target=engine.init, daemon=True).start()
    elif init:
        # Fire-and-forget one-shot fetch — never block configure().
        threading.Thread(target=engine.init_once, daemon=True).start()
    return engine


def _install_global(engine: Engine, attributes: Optional[AttributesFn]) -> Engine:
    """Replace the package-global engine + transform (used by the
    ``configure_for_*`` siblings, which — unlike ``configure`` — replace so a
    test suite can reconfigure between cases)."""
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
        # spec is (group, params)
        group, params = spec
        engine.override_experiment(name, group, params)


def configure_for_testing(
    *,
    attributes: Optional[AttributesFn] = None,
    flags: Optional[Mapping[str, bool]] = None,
    configs: Optional[Mapping[str, Any]] = None,
    experiments: Optional[Mapping[str, Any]] = None,
    log_level: str = "warn",
    **engine_opts: Any,
) -> Engine:
    """Configure Shipeasy in **test mode** — a drop-in sibling of
    :func:`configure` with no network, ever (no api key needed).

    Seed the values your code under test should see via the override args, then
    read them through the ordinary ``shipeasy.Client(user)`` — the same call your
    production code uses:

    >>> shipeasy.configure_for_testing(flags={"new_checkout": True})
    >>> client = shipeasy.Client({"user_id": "u_1"})
    >>> client.get_flag("new_checkout")
    True

    Args:
        attributes: same transform as ``configure`` (default identity).
        flags: ``{name: bool}`` forced ``get_flag`` results.
        configs: ``{name: value}`` forced ``get_config`` results.
        experiments: ``{name: (group, params)}`` forced enrolments.
        log_level: SDK internal-diagnostics verbosity (default ``"warn"``); one of
            ``"silent" | "error" | "warn" | "info" | "debug"``.

    Replaces any previously-configured engine, so tests can reconfigure freely.
    """
    set_log_level(log_level)
    engine = Engine.for_testing(**engine_opts)
    _apply_overrides(engine, flags, configs, experiments)
    return _install_global(engine, attributes)


def configure_for_offline(
    snapshot: Optional[Mapping[str, Any]] = None,
    path: Optional[str] = None,
    *,
    attributes: Optional[AttributesFn] = None,
    flags: Optional[Mapping[str, bool]] = None,
    configs: Optional[Mapping[str, Any]] = None,
    experiments: Optional[Mapping[str, Any]] = None,
    log_level: str = "warn",
) -> Engine:
    """Configure Shipeasy **offline** — evaluate the *real* rules from an
    in-memory snapshot or a JSON file, with no network. A drop-in sibling of
    :func:`configure` (no api key needed).

    Provide exactly one source:

    - ``snapshot={"flags": <body of /sdk/flags>, "experiments": <body of /sdk/experiments>}``
    - ``path="snapshot.json"`` — a JSON file ``{"flags": ..., "experiments": ...}``

    Optional ``flags`` / ``configs`` / ``experiments`` overrides are layered on
    top (same shapes as :func:`configure_for_testing`). Then read with
    ``shipeasy.Client(user)``. Replaces any previously-configured engine.

    ``log_level`` (default ``"warn"``) tunes the SDK's internal diagnostics.
    """
    set_log_level(log_level)
    if path is not None:
        engine = Engine.from_file(path)
    elif snapshot is not None:
        engine = Engine.from_snapshot(
            snapshot.get("flags"), snapshot.get("experiments")
        )
    else:
        raise ValueError("configure_for_offline requires either snapshot= or path=")
    _apply_overrides(engine, flags, configs, experiments)
    return _install_global(engine, attributes)


def _require_global(fn_name: str) -> Engine:
    engine = _global_engine
    if engine is None:
        raise RuntimeError(
            f"shipeasy.{fn_name}(...) called before shipeasy.configure(api_key=...)"
        )
    return engine


def on_change(fn: Callable[[], None]) -> Callable[[], None]:
    """Register a listener fired after a background poll fetches NEW data.

    Returns an unsubscribe callable. Requires ``configure(poll=True)`` (no poll
    thread runs otherwise). Configuration owns the engine; you never touch it.
    """
    return _require_global("on_change").on_change(fn)


def override_flag(name: str, value: bool) -> None:
    """Force ``get_flag(name)`` → ``value`` on the spot, for the current config.

    A quick, in-test override layered on top of whatever
    :func:`configure_for_testing` / :func:`configure_for_offline` (or
    :func:`configure`) set up — wins over the blob until :func:`clear_overrides`.
    """
    _require_global("override_flag").override_flag(name, value)


def override_config(name: str, value: Any) -> None:
    """Force ``get_config(name)`` → ``value`` on the spot (see :func:`override_flag`)."""
    _require_global("override_config").override_config(name, value)


def override_experiment(name: str, group: str, params: Any) -> None:
    """Force the experiment ``name`` to report enrolment in ``group`` with
    ``params`` on the spot; it surfaces through ``universe(name).assign()`` (see
    :func:`override_flag` and :meth:`Engine.override_experiment`)."""
    _require_global("override_experiment").override_experiment(name, group, params)


def clear_overrides() -> None:
    """Drop every on-the-spot flag/config/experiment override."""
    _require_global("clear_overrides").clear_overrides()


def i18n_script_tag(
    client_key: Optional[str] = None,
    profile: Optional[str] = None,
    *,
    base_url: Optional[str] = None,
    hide_until_ready: bool = False,
) -> str:
    """Return the i18n loader ``<script>`` tag (public client key) for SSR.

    Every argument is optional — each falls back to what ``configure()`` set
    (``client_key`` / ``profile`` / ``cdn_base_url``), so the normal call is
    ``shipeasy.i18n_script_tag()``. Delegates to the configured global engine —
    call ``configure(...)`` first.
    """
    return _require_global("i18n_script_tag").i18n_script_tag(
        client_key, profile, base_url=base_url, hide_until_ready=hide_until_ready
    )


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

        shipeasy.t("email.welcome.subject", "Welcome, {{name}}", name=user.name)
        shipeasy.t("cart.count", count=3)

    A missing key (or an unfetchable profile) renders ``fallback`` with the same
    variables and plural rules; with no fallback, the key. Variables as a
    mapping and/or keywords; a mapping in the ``fallback`` position is taken as
    the variables. ``profile`` defaults to what ``configure()`` set. Plurals via
    ``key.<category>`` suffix keys or ICU ``{count, plural, …}`` blocks; ICU
    ``select`` / ``selectordinal`` / ``number`` / ``date`` / ``time`` and
    ``{name}`` work in values and fallbacks alike. Returns
    the key verbatim under ``configure_for_testing``. Never raises once
    configured — delegates to the configured global engine.
    """
    return _require_global("t").t(key, fallback, variables, profile=profile, **kw)


def i18n_locale(profile: Optional[str] = None) -> str:
    """BCP 47 locale for ``profile`` (default: configured): the published
    blob's ``locale``, else the profile's language (``ru`` for ``ru:prod``),
    else ``en``."""
    return _require_global("i18n_locale").i18n_locale(profile)


def i18n_format(profile: Optional[str] = None) -> I18nFormat:
    """Formatters bound to :func:`i18n_locale` — ``.date`` / ``.time`` /
    ``.number`` / ``.currency`` / ``.list`` / ``.relative``. Never raise."""
    return _require_global("i18n_format").i18n_format(profile)


def i18n_inline_data(profile: Optional[str] = None) -> str:
    """``<script id="i18n-data" type="application/json">`` with the profile's
    strings, for first-paint translations without a round-trip ("" when
    unavailable)."""
    return _require_global("i18n_inline_data").i18n_inline_data(profile)


def i18n_head_tags(profile: Optional[str] = None, *, hide_until_ready: bool = False) -> str:
    """Inline data + loader tag for ``<head>``, both carrying the same profile."""
    return _require_global("i18n_head_tags").i18n_head_tags(
        profile, hide_until_ready=hide_until_ready
    )


def bootstrap_script_tag(
    user: Optional[Mapping[str, Any]] = None,
    *,
    anon_id: Optional[str] = None,
    i18n_profile: Optional[str] = None,
    base_url: Optional[str] = None,
) -> str:
    """Return the SSR bootstrap ``<script>`` tag for a request (no key embedded).

    Every argument is optional: no ``user`` renders an anonymous request, and
    ``i18n_profile`` / ``base_url`` fall back to what ``configure()`` set.
    Delegates to the configured global engine — call ``configure(...)`` first.
    """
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
    """Return the devtools overlay ``<script>`` tag (hosted ``se-devtools.js``;
    opens with Shift+Alt+S or ``?se=1``).

    Every argument is optional — ``project_id`` / ``client_key`` / ``base_url``
    fall back to what ``configure()`` set. Delegates to the configured global
    engine — call ``configure(...)`` first.
    """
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


class _UniverseHandle:
    """A reusable handle bound to one universe on an :class:`Engine`. Returned by
    ``engine.universe(name)``; ``assign(user)`` picks the ≤1 experiment the unit
    is pooled into and returns an :class:`Assignment`, auto-logging one exposure
    when enrolled. See ``Engine.assign_universe``.
    """

    __slots__ = ("_engine", "_name")

    def __init__(self, engine: "Engine", name: str) -> None:
        self._engine = engine
        self._name = name

    def assign(self, user: Mapping[str, Any]) -> Assignment:
        return self._engine.assign_universe(self._name, user)


class _BoundUniverseHandle:
    """A reusable handle bound to one universe AND the ``Client``'s pre-bound
    user. Returned by ``Client.universe(name)``; ``assign()`` takes no user arg —
    it forwards the bound attributes. See :class:`Client`.
    """

    __slots__ = ("_engine", "_name", "_attributes")

    def __init__(self, engine: "Engine", name: str, attributes: Mapping[str, Any]) -> None:
        self._engine = engine
        self._name = name
        self._attributes = attributes

    def assign(self) -> Assignment:
        try:
            return self._engine.assign_universe(self._name, self._attributes)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.universe(%s).assign() failed: %s", self._name, e)
            report_internal_error("Client.assign", e)
            return Assignment(None, None, {})


class Client:
    """A cheap, user-bound handle over the global engine built by ``configure()``.

    Construct one per user/request: ``shipeasy.Client(user)``. The configured
    ``attributes`` transform runs once here, and the request-scoped anon-id is
    merged in (same rule as the per-call path), so every method takes NO user
    argument — the user is bound. It owns no HTTP connection, cache, or poll
    timer: it delegates every evaluation to the single configured engine.

    Raises ``RuntimeError`` if ``configure()`` has not been called.
    """

    __slots__ = ("_engine", "attributes")

    def __init__(self, user: Any) -> None:
        engine = _global_engine
        if engine is None:
            raise RuntimeError(
                "shipeasy.Client(user) called before shipeasy.configure(api_key=...)"
            )
        self._engine = engine
        # Run the configured transform, then apply the existing anon-id merge
        # exactly as the per-call path does. Bound once at construction.
        self.attributes: Mapping[str, Any] = _with_anon_id(_global_attributes(user))

    def get_flag(self, name: str, default: bool = False) -> bool:
        try:
            return self._engine.get_flag(name, self.attributes, default)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_flag(%s) failed: %s", name, e)
            report_internal_error("Client.get_flag", e)
            return default

    def get_flag_detail(self, name: str) -> FlagDetail:
        try:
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
        # Configs are not user-scoped; forward straight to the engine.
        try:
            return self._engine.get_config(name, decode, default)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_config(%s) failed: %s", name, e)
            report_internal_error("Client.get_config", e)
            return default

    def universe(self, name: str) -> "_BoundUniverseHandle":
        """Return a reusable handle bound to universe ``name`` AND this client's
        user. ``universe(name).assign()`` takes no user arg — it picks the ≤1
        experiment the bound unit is pooled into within the universe, auto-logs a
        single exposure when enrolled, and returns an :class:`Assignment`::

            a = client.universe("checkout").assign()
            if a.get("button_color") == "green":
                ...

        A not-enrolled unit still resolves ``a.get(field, fallback)`` to the
        universe default. This is the sole experiment read path (there is no
        ``get_experiment`` — a caller asks a universe, not an experiment).
        """
        return _BoundUniverseHandle(self._engine, name, self.attributes)

    def get_killswitch(self, name: str, switch_key: Optional[str] = None) -> bool:
        try:
            return self._engine.get_killswitch(name, switch_key)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("Client.get_killswitch(%s) failed: %s", name, e)
            report_internal_error("Client.get_killswitch", e)
            return False

    def track(
        self, event_name: str, properties: Optional[Mapping[str, Any]] = None
    ) -> None:
        """Record a conversion/metric event for the bound user. The unit is
        derived from the bound attribute map (``user_id`` else ``anonymous_id``),
        so callers never pass a user — the same handle used for
        ``universe(name).assign()`` records the conversion. Delegates to
        ``Engine.track``; no-op in test/offline mode.
        """
        try:
            unit = self.attributes.get("user_id") or self.attributes.get("anonymous_id")
            if unit is None:
                return
            self._engine.track(unit, event_name, properties)
        except Exception as e:  # noqa: BLE001 — track must never raise into the caller
            _log.error("Client.track(%s) failed: %s", event_name, e)
            report_internal_error("Client.track", e)
