"""The shared rules evaluator: gate targeting, rollout and gatekeeper stacks.

Internal. Used by the ``flags`` module (``get_flag``) AND the ``experiments``
module (targeting gates, holdout gates, cohort overrides) — the one piece of
evaluation code the two share (sdk-design rule 7: experiments reuses the rules
evaluator, never the flags public API). Core never imports it.
"""
from typing import Any, Mapping, Optional
import re
import time

from ._hash import murmur3


def _enabled(v: Any) -> bool:
    return v == 1 or v is True


def _to_num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _user_id(user: Mapping[str, Any]) -> Optional[str]:
    uid = user.get("user_id") or user.get("anonymous_id")
    return str(uid) if uid else None


def pick_identifier(user: Mapping[str, Any], bucket_by: Optional[str]) -> Optional[str]:
    """Resolve the bucketing unit for a caller. With ``bucket_by`` set (e.g.
    ``company_id``), hash on that attribute so a whole org buckets together;
    otherwise fall back to ``user_id`` then ``anonymous_id``. When ``bucket_by``
    is named but absent (or not a usable value) on the user, also falls back —
    and if nothing resolves, returns ``None`` (the caller then applies the
    missing-unit rule). Mirrors the canonical ``pickIdentifier`` in
    ``packages/core/src/eval/gate.ts`` so gate rollout and experiment
    holdout/allocation/group stay in sync.
    """
    if bucket_by:
        v = user.get(bucket_by)
        if isinstance(v, str) and len(v) > 0:
            return v
        # bool is a subclass of int; match JS where only number → String(n).
        if isinstance(v, bool):
            pass
        elif isinstance(v, int):
            return str(v)
        elif isinstance(v, float):
            # JS String(number): integral floats render without a fraction.
            return str(int(v)) if v.is_integer() else repr(v)
    return _user_id(user)


def match_rule(rule: Mapping[str, Any], user: Mapping[str, Any]) -> bool:
    attr = rule.get("attr")
    op = rule.get("op")
    value = rule.get("value")
    actual = user.get(attr) if attr else None

    if op == "eq":
        return actual == value
    if op == "neq":
        return actual != value
    if op == "in":
        return actual in (value or [])
    if op == "not_in":
        return actual not in (value or [])
    if op == "contains":
        if isinstance(actual, str) and isinstance(value, str):
            return value in actual
        if isinstance(actual, list):
            return value in actual
        return False
    if op == "regex":
        if isinstance(actual, str) and isinstance(value, str):
            try:
                return re.search(value, actual) is not None
            except re.error:
                return False
        return False
    if op in ("gt", "gte", "lt", "lte"):
        a = _to_num(actual)
        b = _to_num(value)
        if a is None or b is None:
            return False
        if op == "gt":
            return a > b
        if op == "gte":
            return a >= b
        if op == "lt":
            return a < b
        return a <= b
    return False


# ---- Gatekeeper (stacked) evaluation ----
#
# A modern gate ships an ordered ``stack`` of sub-gates. Each entry is a rule set
# plus its own rollout %: when the rules match AND the caller falls in that
# entry's bucket, the stack short-circuits and the gate passes; otherwise it
# falls through to the next entry. When ``stack`` is absent, behaviour falls back
# to the legacy flat ``rules`` + ``rolloutPct`` evaluation. The flat columns are a
# lossy approximation of a stack (a whitelist condition at 100% followed by a 0%
# public rollout flattens to ``rules:[…], rolloutPct:0``, which the flat path
# would wrongly read as "matches whitelist AND in the 0% bucket" = never). Mirrors
# ``@shipeasy/core`` ``evalGatekeeper`` — keep the two in sync.


def _clamp_pct(n: int) -> int:
    if n < 0:
        return 0
    if n > 10000:
        return 10000
    return n


def _effective_pct(entry: Mapping[str, Any], now: int) -> int:
    """Effective rollout % (basis points) for a stack entry at time ``now``. A
    condition with no explicit ``rolloutPct`` defaults to 10000 (100%: every match
    passes); a rollout to 0. A ``ramp`` overrides the static % via
    truncating-toward-zero integer division — the cross-SDK contract (see
    experiment-platform/04-evaluation.md)."""
    base = entry.get("rolloutPct")
    if base is None:
        base = 10000 if entry.get("type") == "condition" else 0
    ramp = entry.get("ramp")
    if not ramp:
        return base
    start_at = ramp["startAt"]
    duration = ramp["durationMs"]
    if now <= start_at:
        return ramp["from"]
    if now >= start_at + duration:
        return ramp["to"]
    delta = ramp["to"] - ramp["from"]  # signed
    elapsed = now - start_at
    # int() truncates toward zero, matching JS Math.trunc for both signs.
    pct = ramp["from"] + int((delta * elapsed) / duration)
    return _clamp_pct(pct)


def _bucket_hit(pct: int, uid: Optional[str], salt: str) -> bool:
    """Hash the caller into ``[0, 10000)`` and test against ``pct``. No-unit
    contract (experiment-platform/18): a fully-rolled bucket is on for everyone
    without a unit id; a fractional one needs a stable unit, so it is off."""
    if pct <= 0:
        return False
    if not uid:
        return pct >= 10000
    if pct >= 10000:
        return True
    return murmur3(f"{salt}:{uid}") % 10000 < pct


def _eval_stack_entry(
    entry: Mapping[str, Any], user: Mapping[str, Any], fallback_salt: str, now: int
) -> bool:
    if entry.get("type") == "condition":
        rules = entry.get("rules") or []
        if not rules:
            return False
        mode = entry.get("pass") or "all"
        if mode == "any":
            matched = any(match_rule(r, user) for r in rules)
        else:
            matched = all(match_rule(r, user) for r in rules)
        if not matched:
            return False
        # Rules matched — bucket at the per-condition rollout. A distinct default
        # salt (the entry id) keeps each step's bucket independent yet stable.
        salt = entry.get("salt") or entry.get("id") or fallback_salt
        return _bucket_hit(
            _effective_pct(entry, now), pick_identifier(user, entry.get("bucketBy")), salt
        )
    # rollout — salt fallback is the gate salt so existing entries don't re-bucket.
    salt = entry.get("salt") or fallback_salt
    return _bucket_hit(
        _effective_pct(entry, now), pick_identifier(user, entry.get("bucketBy")), salt
    )


def eval_gate(gate: Mapping[str, Any], user: Mapping[str, Any]) -> bool:
    if _enabled(gate.get("killswitch")):
        return False
    if not _enabled(gate.get("enabled")):
        return False
    # Modern gatekeepers ship an ordered ``stack``; evaluate it top-to-bottom and
    # pass on the first entry whose rules match AND whose bucket hits. This is the
    # canonical model — the flat ``rules``/``rolloutPct`` below are a lossy
    # approximation. Mirrors ``@shipeasy/core`` ``evalGatekeeper``.
    stack = gate.get("stack")
    if isinstance(stack, list) and len(stack) > 0:
        now = int(time.time() * 1000)
        fallback_salt = gate.get("salt") or ""
        for entry in stack:
            if _eval_stack_entry(entry, user, fallback_salt, now):
                return True
        return False
    for rule in gate.get("rules") or []:
        if not match_rule(rule, user):
            return False
    uid = _user_id(user)
    if not uid:
        # No unit id (an unidentified request before any anon id is minted): a
        # fully-rolled gate is on for everyone, so it can be answered without
        # bucketing; a fractional rollout genuinely needs a stable unit, so deny
        # until one exists. Rules above are still checked, so targeting wins.
        # See experiment-platform/18-identity-bucketing.md.
        return (gate.get("rolloutPct") or 0) >= 10000
    salt = gate.get("salt") or ""
    return murmur3(f"{salt}:{uid}") % 10000 < (gate.get("rolloutPct") or 0)


# ---- Universe assignment (mutual-exclusion pool eval) ----
