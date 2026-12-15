"""Back-compat shim: the pre-modular evaluator module.

The evaluator is split by module (0.33.0): the shared gate evaluator lives in
``_rules`` (flags + experiments), experiment classification in ``_exp_eval``
(experiments) and the ``Assignment`` result type in ``_assignment`` (core).
Nothing inside the SDK imports this file — importing it loads both halves.
"""
from ._rules import *  # noqa: F401,F403
from ._rules import (  # noqa: F401 — private names the star import skips
    _enabled,
    _to_num,
    _user_id,
    _clamp_pct,
    _effective_pct,
    _bucket_hit,
    _eval_stack_entry,
)
from ._exp_eval import *  # noqa: F401,F403
from ._exp_eval import _OUT, _HOLDOUT, _resolve_forced_group  # noqa: F401
from ._assignment import Assignment  # noqa: F401
