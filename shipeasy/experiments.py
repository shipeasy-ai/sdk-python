"""The experiments module — universes, ``assign()``, exposures, sticky bucketing.

    from shipeasy.core import configure, Client
    from shipeasy import experiments

    configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[experiments])
    a = Client(current_user).universe("checkout").assign()
    color = a.get("button_color", "blue")   # first read logs one exposure

Covers ``Client.universe(name).assign()``, the on-read exposure, the
``override_experiment`` test helper and pluggable sticky bucketing
(``configure(sticky_store=InMemoryStickyStore())``). Fetches
``/sdk/experiments`` and ``/sdk/flags`` (targeting and holdout gates, evaluated
with the shared rules evaluator — this module never loads ``shipeasy.flags``,
so ``Client.get_flag`` still needs it).
"""

from __future__ import annotations

from typing import Any

from . import _client, _modules
from ._assignment import Assignment
from ._exp_eval import ExperimentResult
from ._experiments import ExperimentsFeature
from ._sticky import InMemoryStickyStore, StickyBucketStore, StickyEntry

#: The name ``configure(modules=[...])`` knows this entry by.
SHIPEASY_MODULE = "experiments"

_modules.register(ExperimentsFeature)


def override_experiment(name: str, group: str, params: Any) -> None:
    """Force experiment ``name`` to report enrolment in ``group`` with
    ``params``; surfaces through ``universe(...).assign()`` for an experiment
    already running in the loaded blob. A test helper: raises if the
    experiments module is not configured."""
    _client._require_global("override_experiment").override_experiment(name, group, params)


__all__ = [
    "SHIPEASY_MODULE",
    "override_experiment",
    "Assignment",
    "ExperimentResult",
    "StickyBucketStore",
    "InMemoryStickyStore",
    "StickyEntry",
]
