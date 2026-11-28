"""SQLite checkpoints and process-scoped ownership of a run."""

import fcntl
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID


class StateStore:
    def __init__(self, path, *, clock_ns=time.time_ns):
        self.path = Path(path).resolve()
        self.clock_ns = clock_ns
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS checkpoints (run TEXT, version INTEGER, body TEXT, PRIMARY KEY(run,version))"
            )

    def now(self):
        return self.clock_ns() // 1_000_000

    @contextmanager
    def own(self, run_id):
        UUID(run_id)
        with self.path.with_name(f"{self.path.name}.{run_id}.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Run is already active") from exc
            yield

    def load(self, run_id, version=None):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT body FROM checkpoints WHERE run=? AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1",
                (run_id, version, version),
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return json.loads(row[0])

    def save(self, state):
        state["remainingSteps"] = state["budget"] - state["counters"]["steps"]
        if state.get("maxToolCalls") is not None:
            state["remainingToolCalls"] = state["maxToolCalls"] - state["counters"]["toolCalls"]
        state["decisionsBy"] = {
            source: sum(d["source"] == source for d in state["decisions"]) for source in ("manual", "auto")
        }
        state["version"] += 1
        state["updatedAt"] = self.now()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO checkpoints VALUES (?,?,?)", (state["runId"], state["version"], json.dumps(state)))
