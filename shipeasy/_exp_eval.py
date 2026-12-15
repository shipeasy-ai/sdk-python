"""Experiment classification for the ``experiments`` module.

Internal: targeting → universe holdout → holdout gate → sticky → allocation →
group, plus universe param defaults. Gate checks go through the shared
``_rules`` evaluator (never the flags module). Core never imports this file.
"""
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from ._rules import eval_gate, pick_identifier
from ._hash import murmur3
from ._sticky import StickyBucketStore


@dataclass
class ExperimentResult:
    in_experiment: bool
    group: str
    params: Optional[Any]


def param_defaults_from_schema(
    schema: Optional[Any],
) -> Optional[Dict[str, Any]]:
    """Flatten a universe param schema to a plain ``name → default`` map — the
    defaults ``assign()`` layers under a variant's override map (§B2). Returns
    ``None`` for a null/empty schema so the merge short-circuits. Mirrors
    ``@shipeasy/core``.
    """
    if not schema:
        return None
    out: Dict[str, Any] = {}
    for p in schema:
        out[p.get("name")] = p.get("default")
    return out


def merge_params(
    param_defaults: Optional[Mapping[str, Any]],
    group_params: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    """``universeDefaults ⊕ variantOverride`` — a variant inherits every universe
    default it doesn't explicitly override (§B2)."""
    merged: Dict[str, Any] = dict(param_defaults) if param_defaults else {}
    if group_params:
        merged.update(group_params)
    return merged


@dataclass
class ExpStanding:
    """A unit's standing in one experiment: an assigned ``group`` (with merged
    params), ``holdout`` (universe carve-out or holdout gate — never assigned),
    or ``out``."""

    state: str  # "group" | "holdout" | "out"
    group: Optional[str] = None
    params: Optional[Dict[str, Any]] = None


_OUT = ExpStanding(state="out")
_HOLDOUT = ExpStanding(state="holdout")


def _resolve_forced_group(
    exp: Mapping[str, Any], uid: str, eval_gate_fn
) -> Optional[str]:
    """Resolve a forced override group for ``uid`` (spec step 1): ID overrides
    (tier 1) beat cohort/GK overrides (tier 2); within cohort overrides the first
    (pre-sorted by priority) gate that passes wins. Returns the forced group name
    or None. The caller applies eligibility + group-existence (forced-but-gated).
    Mirrors ``@shipeasy/core`` ``resolveForcedGroup``.
    """
    id_overrides = exp.get("idOverrides")
    if id_overrides:
        by_id = id_overrides.get(uid)
        if by_id:
            return by_id
    cohort_overrides = exp.get("cohortOverrides")
    if cohort_overrides:
        for co in cohort_overrides:
            if eval_gate_fn(co.get("gate")):
                return co.get("group")
    return None


def classify_experiment(
    exp: Mapping[str, Any],
    user: Mapping[str, Any],
    holdout_range: Optional[Any],
    param_defaults: Optional[Mapping[str, Any]],
    eval_gate_fn,
    *,
    exp_name: Optional[str] = None,
    sticky_store: Optional[StickyBucketStore] = None,
) -> ExpStanding:
    """Targeting → universe holdout → holdout gate → sticky → allocation (pooled
    or legacy) → weighted group split. The single local mirror of
    ``@shipeasy/core``'s ``classifyExperiment`` — keep the two in sync (see
    experiment-platform/04). ``eval_gate_fn`` is a gate-name → bool lookup over
    the flags blob so the two gate checks reuse the SDK's real gate evaluation.
    """
    groups = exp.get("groups") or []

    def _as_group(g: Mapping[str, Any]) -> ExpStanding:
        return ExpStanding(
            state="group",
            group=g.get("name", "control"),
            params=merge_params(param_defaults, g.get("params")),
        )

    targeting_gate = exp.get("targetingGate")
    if targeting_gate and not eval_gate_fn(targeting_gate):
        return _OUT

    uid = pick_identifier(user, exp.get("bucketBy"))
    if not uid:
        return _OUT

    # One segment in the universe's shared ``[0, 10000)`` hash space. The holdout
    # carve-out AND every experiment's pool slice are disjoint ranges of THIS
    # segment — that's what makes "held out / taken / free" a real partition.
    universe_seg = murmur3(f"{exp.get('universe')}:{uid}") % 10000

    if holdout_range:
        lo, hi = holdout_range[0], holdout_range[1]
        if lo <= universe_seg <= hi:
            return _HOLDOUT

    holdout_gate = exp.get("holdoutGate")
    if holdout_gate and eval_gate_fn(holdout_gate):
        return _HOLDOUT

    salt = exp.get("salt") or ""
    salt8 = salt[:8]

    # Durable overrides (spec step 1, forced-but-gated). Reached only after the
    # unit passes targeting and is not held out, so an override may now pin the
    # group — bypassing allocation + the weighted pick but NOT the gates above. ID
    # overrides (tier 1) beat cohort/GK overrides (tier 2); a forced group that no
    # longer exists falls through to normal allocation. No-op when unconfigured, so
    # v1/v2 stay byte-identical. Mirrors @shipeasy/core ``classifyExperiment``.
    forced = _resolve_forced_group(exp, uid, eval_gate_fn)
    if forced:
        for g in groups:
            if g.get("name") == forced:
                if sticky_store is not None and exp_name is not None:
                    sticky_store.set(uid, exp_name, {"g": forced, "s": salt8})
                return _as_group(g)

    # Sticky short-circuit (doc 20 §2): an enrolled unit whose stored salt prefix
    # still matches skips the allocation gate (so a shrinking allocation keeps it
    # in) and returns the stored group without re-running the pick. A salt change
    # (prefix mismatch) or a stored group that no longer exists falls through to
    # re-bucket + overwrite.
    if sticky_store is not None and exp_name is not None:
        unit_entries = sticky_store.get(uid)
        entry = unit_entries.get(exp_name) if unit_entries else None
        if entry and entry.get("s") == salt8:
            for g in groups:
                if g.get("name") == entry.get("g"):
                    return _as_group(g)
            # Stored group gone — fall through to re-bucket + overwrite.

    # Allocation. Pooled (hashVersion ≥ 2 with a slice) gives real mutual
    # exclusion: the unit's universe segment must fall in the claimed range.
    # Legacy falls back to an independent per-experiment salt so siblings overlap.
    pool_offset = exp.get("poolOffsetBp")
    pool_size = exp.get("poolSizeBp")
    pooled = (
        (exp.get("hashVersion") or 1) >= 2
        and pool_offset is not None
        and pool_size is not None
        and pool_size > 0
    )
    if pooled:
        lo = pool_offset
        hi = lo + pool_size
        if universe_seg < lo or universe_seg >= hi:
            return _OUT
    else:
        alloc_pct = exp.get("allocationPct") or 0
        if murmur3(f"{salt}:alloc:{uid}") % 10000 >= alloc_pct:
            return _OUT

    # Group split over ``[0, usable)`` where ``usable = 10000 − reserved``; a unit
    # in the reserved tail is left unassigned so an appended variant can absorb it
    # (§B5).
    reserved = max(0, min(10000, exp.get("reservedHeadroomBp") or 0))
    usable = 10000 - reserved
    group_hash = murmur3(f"{salt}:group:{uid}") % 10000
    if group_hash >= usable:
        return _OUT
    cumulative = 0
    for i, g in enumerate(groups):
        cumulative += g.get("weight", 0)
        if group_hash < cumulative or i == len(groups) - 1:
            if sticky_store is not None and exp_name is not None:
                sticky_store.set(uid, exp_name, {"g": g.get("name", "control"), "s": salt8})
            return _as_group(g)

    return _OUT


def eval_experiment(
    exp: Optional[Mapping[str, Any]],
    flags_blob: Optional[Mapping[str, Any]],
    exps_blob: Optional[Mapping[str, Any]],
    user: Mapping[str, Any],
    *,
    exp_name: Optional[str] = None,
    sticky_store: Optional[StickyBucketStore] = None,
) -> ExperimentResult:
    """Evaluate a single running experiment to an :class:`ExperimentResult`
    (in-experiment + group + merged params). Internal seam: the public read path
    is ``universe(name).assign(user)``. A ``holdout``/``out`` standing collapses
    to the not-enrolled control result. Reused by the sticky-bucketing tests.
    """
    if not exp or exp.get("status") != "running":
        return ExperimentResult(in_experiment=False, group="control", params=None)

    universe_name = exp.get("universe")
    universe = (
        (exps_blob or {}).get("universes", {}).get(universe_name) if universe_name else None
    )
    holdout_range = universe.get("holdout_range") if universe else None
    param_defaults = param_defaults_from_schema(universe.get("param_schema") if universe else None)

    def _eval_gate_fn(gname: str) -> bool:
        gate = (flags_blob or {}).get("gates", {}).get(gname)
        return bool(gate and eval_gate(gate, user))

    standing = classify_experiment(
        exp,
        user,
        holdout_range,
        param_defaults,
        _eval_gate_fn,
        exp_name=exp_name,
        sticky_store=sticky_store,
    )
    if standing.state == "group":
        return ExperimentResult(
            in_experiment=True, group=standing.group or "control", params=standing.params
        )
    return ExperimentResult(in_experiment=False, group="control", params=None)
