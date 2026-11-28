import json
import time
from collections.abc import Callable
from pathlib import Path


class AuditLog:
    """Append one JSON record per authorization decision."""

    def __init__(self, path: Path, *, clock_ns: Callable[[], int] = time.time_ns):
        self.path = path
        self.clock_ns = clock_ns

    def record(self, run_id, call, rule, decision, *, actor="gate"):
        event = {
            "run_id": run_id,
            "tool_call_id": call.id,
            "tool": call.name,
            "actor": actor,
            "rule": rule,
            "decision": decision,
        }
        with self.path.open("a", encoding="utf-8") as stream:
            event["recordedAt"] = self.clock_ns() // 1_000_000
            stream.write(json.dumps(event) + "\n")
