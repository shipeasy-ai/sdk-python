"""The events module's engine half: ``track()`` metric events.

Internal — loaded by ``shipeasy.events`` (never by core). Fetches nothing;
events go out on core's shared ``/collect`` transport.
"""

from __future__ import annotations

import json
import time
from typing import Any, Mapping, Optional

from . import _logging as _log
from ._internal_report import report_internal_error


class EventsFeature:
    name = "events"
    fetches = ()

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def clear_overrides(self) -> None:
        pass

    def track(
        self, user_id: str, event_name: str, properties: Optional[Mapping[str, Any]] = None
    ) -> None:
        """Fire-and-forget a metric event. No-op in test/offline mode. Never raises."""
        e = self._engine
        try:
            if e._test_mode:
                return
            safe_props = e._strip_private(properties)
            body = {
                "events": [
                    {
                        "type": "metric",
                        "event_name": event_name,
                        "user_id": str(user_id),
                        "ts": int(time.time() * 1000),
                        **({"properties": safe_props} if safe_props is not None else {}),
                    }
                ]
            }
            e._send_collect(json.dumps(body).encode("utf-8"))
        except Exception as err:  # noqa: BLE001 — track must never raise into the caller
            _log.error("track(%s) failed: %s", event_name, err)
            report_internal_error("track", err)
