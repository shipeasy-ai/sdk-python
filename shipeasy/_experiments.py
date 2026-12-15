"""The experiments module's engine half: universes, ``assign()``, exposures,
experiment overrides and sticky bucketing.

Internal — loaded by ``shipeasy.experiments`` (never by core). Reads the
``/sdk/experiments`` blob plus the ``/sdk/flags`` blob (targeting and holdout
gates are evaluated with the shared ``_rules`` evaluator — never the flags
module's public API).
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, Mapping, Tuple

from . import _logging as _log
from . import _request_overrides
from ._anon_id import with_anon_id
from ._assignment import Assignment
from ._exp_eval import (
    ExpStanding,
    classify_experiment,
    merge_params,
    param_defaults_from_schema,
)
from ._internal_report import report_internal_error
from ._rules import eval_gate


class ExperimentsFeature:
    name = "experiments"
    # Targeting / holdout gates live in the flags blob, so both are fetched.
    fetches = ("flags", "experiments")

    def __init__(self, engine: Any) -> None:
        self._engine = engine
        self._experiment_overrides: Dict[str, Tuple[str, Any]] = {}
        # Bounded per-process exposure dedup (``uid:exp:group``) so repeated
        # assign() reads don't spam /collect. Cleared past a soft cap.
        self._exposure_seen: set = set()

    def override_experiment(self, name: str, group: str, params: Any) -> None:
        self._experiment_overrides[name] = (group, params)

    def clear_overrides(self) -> None:
        self._experiment_overrides.clear()

    def eval_standing(self, name: str, exp: Mapping[str, Any], user: Mapping[str, Any]) -> ExpStanding:
        """One experiment for ``user`` — override → full classify pipeline
        (targeting → universe holdout → holdout gate → sticky → allocation →
        group), universe defaults merged under the variant (§B2)."""
        e = self._engine
        with e._lock:
            flags_blob = e._flags_blob
            exps_blob = e._exps_blob
        universe_name = exp.get("universe")
        universe = (
            (exps_blob or {}).get("universes", {}).get(universe_name) if universe_name else None
        )
        param_defaults = param_defaults_from_schema(
            universe.get("param_schema") if universe else None
        )
        if name in self._experiment_overrides:
            group, params = self._experiment_overrides[name]
            return ExpStanding(state="group", group=group, params=merge_params(param_defaults, params))
        ov_exps = (_request_overrides.current() or {}).get("exps") or {}
        if isinstance(ov_exps.get(name), str):
            group = ov_exps[name]
            gparams = next(
                (g.get("params") for g in (exp.get("groups") or []) if g.get("name") == group),
                None,
            )
            return ExpStanding(state="group", group=group, params=merge_params(param_defaults, gparams))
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
            sticky_store=e._sticky_store,
        )

    def assign_universe(self, universe_name: str, user: Mapping[str, Any]) -> Assignment:
        """Assign ``user`` within ``universe_name`` (≤1 experiment). Never raises."""
        try:
            return self._assign_universe(universe_name, with_anon_id(user))
        except Exception as err:  # noqa: BLE001 — runtime reads must never raise
            _log.error("assign(%s) failed: %s", universe_name, err)
            report_internal_error("experiments.assign", err)
            return Assignment(None, None, {})

    def _assign_universe(self, universe_name: str, user: Mapping[str, Any]) -> Assignment:
        e = self._engine
        e._telemetry.emit("experiment", universe_name)
        with e._lock:
            exps_blob = e._exps_blob
        universe = (
            (exps_blob or {}).get("universes", {}).get(universe_name) if universe_name else None
        )
        param_defaults = param_defaults_from_schema(
            universe.get("param_schema") if universe else None
        )

        def _not_enrolled() -> Assignment:
            return Assignment(None, None, param_defaults or {})

        if exps_blob is None:
            return _not_enrolled()

        # Candidate running experiments in this universe. Deterministic order:
        # pool-slice offset asc (slices are disjoint so ≤1 matches under
        # pooling), then name.
        candidates = [
            (n, x)
            for n, x in (exps_blob.get("experiments") or {}).items()
            if x.get("universe") == universe_name and x.get("status") == "running"
        ]
        candidates.sort(key=lambda item: (item[1].get("poolOffsetBp") or 0, item[0]))

        for name, exp in candidates:
            standing = self.eval_standing(name, exp, user)
            if standing.state == "group":
                group = standing.group or "control"
                # On-read exposure (spec step 7): the single exposure fires on
                # the first param read, not here.
                return Assignment(
                    name,
                    standing.group,
                    standing.params or {},
                    lambda n=name, g=group: self.post_exposure(user, n, g),
                )
        return _not_enrolled()

    def post_exposure(self, user: Mapping[str, Any], experiment: str, group: str) -> None:
        """POST one exposure for an enrolled ``(user, experiment, group)``.
        Deduped per process; fire-and-forget on the shared /collect transport;
        no-op in test mode. Never raises."""
        e = self._engine
        try:
            if e._test_mode:
                return
            uid = user.get("user_id") or user.get("anonymous_id")
            dedup_key = f"{uid or ''}:{experiment}:{group}"
            with e._lock:
                if dedup_key in self._exposure_seen:
                    return
                if len(self._exposure_seen) > 5000:
                    self._exposure_seen.clear()
                self._exposure_seen.add(dedup_key)
            event: Dict[str, Any] = {
                "type": "exposure",
                "experiment": experiment,
                "group": group,
                "ts": int(time.time() * 1000),
            }
            if user.get("user_id") is not None:
                event["user_id"] = user["user_id"]
            if user.get("anonymous_id") is not None:
                event["anonymous_id"] = user["anonymous_id"]
            e._send_collect(json.dumps({"events": [event]}).encode("utf-8"))
        except Exception as err:  # noqa: BLE001 — exposure must never raise
            _log.error("exposure(%s) failed: %s", experiment, err)
            report_internal_error("exposure", err)

    def contribute_bootstrap(self, user: Mapping[str, Any], out: Dict[str, Any]) -> None:
        """Fill the bootstrap payload's ``experiments`` + per-universe defaults."""
        e = self._engine
        with e._lock:
            exps_blob = e._exps_blob or {}
        universes: Dict[str, Any] = {}
        experiments: Dict[str, Any] = {}
        for name, exp in (exps_blob.get("experiments") or {}).items():
            uni_name = exp.get("universe")
            if uni_name is not None and uni_name not in universes:
                uni = (exps_blob.get("universes") or {}).get(uni_name)
                universes[uni_name] = {
                    "defaults": param_defaults_from_schema(uni.get("param_schema") if uni else None)
                    or {}
                }
            standing = self.eval_standing(name, exp, user)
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
        out["experiments"] = experiments
        out["universes"] = universes
