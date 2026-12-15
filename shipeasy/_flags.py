"""The flags module's engine half: feature flags (gates), dynamic configs,
kill switches and their local overrides.

Internal — loaded by ``shipeasy.flags`` (never by core). One instance per
engine that started the module; the core :class:`~shipeasy._client.Engine`
delegates ``get_flag`` / ``get_flag_detail`` / ``get_config`` /
``get_killswitch`` / ``override_flag`` / ``override_config`` here. Reads the
``/sdk/flags`` blob core fetched for it, evaluated with the shared ``_rules``.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional, TypeVar

from . import _logging as _log
from . import _request_overrides
from ._anon_id import with_anon_id
from ._detail import (
    CLIENT_NOT_READY,
    DEFAULT,
    FLAG_NOT_FOUND,
    OFF,
    OVERRIDE,
    RULE_MATCH,
    FlagDetail,
)
from ._internal_report import report_internal_error
from ._rules import _enabled, eval_gate

T = TypeVar("T")


class FlagsFeature:
    name = "flags"
    # Blobs core fetches (and polls) for this module.
    fetches = ("flags",)

    def __init__(self, engine: Any) -> None:
        self._engine = engine
        self._flag_overrides: Dict[str, bool] = {}
        self._config_overrides: Dict[str, Any] = {}

    # ---- local overrides ----

    def override_flag(self, name: str, value: bool) -> None:
        self._flag_overrides[name] = value

    def override_config(self, name: str, value: Any) -> None:
        self._config_overrides[name] = value

    def clear_overrides(self) -> None:
        self._flag_overrides.clear()
        self._config_overrides.clear()

    # ---- flags ----

    def get_flag_detail(self, name: str, user: Mapping[str, Any]) -> FlagDetail:
        """Evaluate ``name`` and report both the value and *why*. The "gate"
        telemetry beacon is emitted exactly once here (steps 2-5) and never on
        an override. Never raises."""
        try:
            return self._get_flag_detail(name, user)
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_flag_detail(%s) failed: %s", name, e)
            report_internal_error("flags.get_detail", e)
            return FlagDetail(value=False, reason=CLIENT_NOT_READY)

    def _get_flag_detail(self, name: str, user: Mapping[str, Any]) -> FlagDetail:
        e = self._engine
        # 1. Override wins — short-circuit before telemetry (like the override path).
        if name in self._flag_overrides:
            return FlagDetail(value=self._flag_overrides[name], reason=OVERRIDE)
        # 1b. Signed DevTools cookie override (request-scoped), then normal eval.
        ov_gates = (_request_overrides.current() or {}).get("gates") or {}
        if isinstance(ov_gates.get(name), bool):
            return FlagDetail(value=ov_gates[name], reason=OVERRIDE)

        e._telemetry.emit("gate", name)

        # 2. Not initialized — no blob to evaluate against.
        if not e._initialized:
            return FlagDetail(value=False, reason=CLIENT_NOT_READY)

        with e._lock:
            gate = (e._flags_blob or {}).get("gates", {}).get(name)

        # 3. Gate absent from the blob.
        if not gate:
            return FlagDetail(value=False, reason=FLAG_NOT_FOUND)

        # 4. Gate present but disabled (same predicate eval_gate uses).
        if not _enabled(gate.get("enabled")):
            return FlagDetail(value=False, reason=OFF)

        # 5. Evaluate (targeting + rollout).
        result = eval_gate(gate, with_anon_id(user))
        return FlagDetail(value=result, reason=RULE_MATCH if result else DEFAULT)

    def get_flag(self, name: str, user: Mapping[str, Any], default: bool = False) -> bool:
        """The flag's boolean value; ``default`` only when it CANNOT be
        evaluated (not initialized / not in the blob). Never raises."""
        try:
            detail = self.get_flag_detail(name, user)
            if detail.reason in (CLIENT_NOT_READY, FLAG_NOT_FOUND):
                return default
            return detail.value
        except Exception as e:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_flag(%s) failed: %s", name, e)
            report_internal_error("flags.get", e)
            return default

    # ---- configs ----

    def get_config(
        self,
        name: str,
        decode: Optional[Callable[[Any], T]] = None,
        default: Optional[T] = None,
    ) -> Optional[T]:
        """Config ``name`` (optionally ``decode``-d), or ``default``. Never raises."""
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
        e = self._engine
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
            except Exception as err:  # noqa: BLE001
                _log.warn("get_config(%s) decode failed: %s", name, err)
                return default
        e._telemetry.emit("config", name)
        with e._lock:
            entry = (e._flags_blob or {}).get("configs", {}).get(name)
        if not entry:
            return default
        value = entry.get("value")
        if decode is None:
            return value
        try:
            return decode(value)
        except Exception as err:  # noqa: BLE001
            _log.warn("get_config(%s) decode failed: %s", name, err)
            return default

    # ---- kill switches ----

    def get_killswitch(self, name: str, switch_key: Optional[str] = None) -> bool:
        """Whether kill switch ``name`` is engaged. With ``switch_key`` reports a
        named per-key override when present, else the top-level value. ``False``
        when not initialized / absent. Never raises."""
        e = self._engine
        try:
            if switch_key is None:
                ov_gates = (_request_overrides.current() or {}).get("gates") or {}
                if isinstance(ov_gates.get(name), bool):
                    return ov_gates[name]
            with e._lock:
                entry = (e._flags_blob or {}).get("killswitches", {}).get(name)
            if not entry:
                return False
            if switch_key is not None:
                switches = entry.get("switches") or {}
                if switch_key in switches:
                    return bool(_enabled(switches[switch_key]))
            return bool(_enabled(entry.get("value", entry.get("enabled"))))
        except Exception as err:  # noqa: BLE001 — runtime reads must never raise
            _log.error("get_killswitch(%s) failed: %s", name, err)
            report_internal_error("killswitch.get", err)
            return False

    # ---- SSR bootstrap ----

    def contribute_bootstrap(self, user: Mapping[str, Any], out: Dict[str, Any]) -> None:
        """Fill the bootstrap payload's ``flags`` + ``configs`` (overrides win)."""
        e = self._engine
        req_ov = _request_overrides.current() or {}
        with e._lock:
            flags_blob = e._flags_blob or {}
            flag_ov = {
                **{k: v for k, v in (req_ov.get("gates") or {}).items() if isinstance(v, bool)},
                **self._flag_overrides,
            }
            config_ov = {**(req_ov.get("configs") or {}), **self._config_overrides}

        flags: Dict[str, Any] = {}
        for name, gate in (flags_blob.get("gates") or {}).items():
            flags[name] = flag_ov[name] if name in flag_ov else eval_gate(gate, user)
        configs: Dict[str, Any] = {}
        for name, entry in (flags_blob.get("configs") or {}).items():
            configs[name] = config_ov[name] if name in config_ov else (entry or {}).get("value")
        out["flags"] = flags
        out["configs"] = configs
