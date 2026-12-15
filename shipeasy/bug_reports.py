"""The bug_reports module — public bug and feature-request intake onto your
project's ops queue, with the CLIENT key.

    from shipeasy.core import configure
    from shipeasy import bug_reports

    configure(
        api_key=os.environ["SHIPEASY_SERVER_KEY"],
        client_key=os.environ["SHIPEASY_CLIENT_KEY"],  # sdk_client_… with tickets:public_create
        modules=[bug_reports],
    )
    bug_reports.create_bug(title="Checkout 500s on Safari", priority="high")
    bug_reports.create_feature_request(title="Dark mode")

A thin door to the public intake already in the optional Admin API client
(``shipeasy.admin``) — no second implementation. That client needs the
``admin`` extra (``pip install "shipeasy[admin]"``, also spelled
``shipeasy[bug-reports]``). Importing this module does not load it; the first
intake call does, and raises a clear ``ModuleNotFoundError`` if it is missing.
Fetches nothing.
"""

from __future__ import annotations

from typing import Any, Optional

from . import _client, _modules

#: The name ``configure(modules=[...])`` knows this entry by.
SHIPEASY_MODULE = "bug_reports"


class BugReportsFeature:
    """Engine half: no per-engine state; its presence is the switch."""

    name = "bug_reports"
    fetches = ()

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def clear_overrides(self) -> None:
        pass


_modules.register(BugReportsFeature)


def _enabled(api: str) -> bool:
    engine = _client.get_global_engine()
    if engine is not None and engine.module_enabled("bug_reports"):
        return True
    _modules.warn_missing("bug_reports", api)
    return False


def intake(client_key: Optional[str] = None) -> Any:
    """The underlying ``shipeasy.admin.AdminClient``, carrying only the client
    key — for the raw intake calls (``.ops.create_public_bug(...)``).
    ``client_key`` defaults to the one passed to ``configure()``."""
    from .admin import AdminClient  # needs the `admin` extra; clear error if missing

    engine = _client.get_global_engine()
    key = client_key or (engine._client_key if engine is not None else None)
    return AdminClient(api_key="", client_key=key)


def create_bug(*, client_key: Optional[str] = None, **fields: Any) -> Any:
    """File a bug (fields of ``CreatePublicBugRequest``: ``title`` (required),
    ``steps_to_reproduce``, ``actual_result``, ``expected_result``,
    ``priority``, ``tags``, ``user``, ``dedup_key`` …). Returns the
    ``CreatePublicTicketResponse``, or ``None`` (with one warning) when
    bug_reports is not in ``configure(modules=[...])``."""
    if not _enabled("bug_reports.create_bug"):
        return None
    client = intake(client_key)
    from .admin.generated.models import CreatePublicBugRequest

    return client.ops.create_public_bug(CreatePublicBugRequest(**fields))


def create_feature_request(*, client_key: Optional[str] = None, **fields: Any) -> Any:
    """File a feature request (fields of ``CreatePublicFeatureRequestRequest``:
    ``title`` (required), ``use_case`` …). Same return / gating as
    :func:`create_bug`."""
    if not _enabled("bug_reports.create_feature_request"):
        return None
    client = intake(client_key)
    from .admin.generated.models import CreatePublicFeatureRequestRequest

    return client.ops.create_public_feature_request(CreatePublicFeatureRequestRequest(**fields))


__all__ = ["SHIPEASY_MODULE", "create_bug", "create_feature_request", "intake"]
