import json
import subprocess
import sys

import pytest

from smolagents.guarded_harness.harness import GuardedHarness
from smolagents.guarded_harness.sandbox import Sandbox
from smolagents.guarded_harness.state_store import StateStore
from tests.test_guarded_harness import ScriptedModel


WRITE = ("w", "write_file", {"path": "note", "text": "updated"})
DONE = ("done", "final_answer", {"answer": "finished"})


def harness(root, batches, model=None):
    return GuardedHarness(
        model or ScriptedModel(batches),
        [],
        root / "audit",
        sandbox=Sandbox(root / "work", {}),
        state_store=StateStore(root / "state.db", clock_ns=lambda: 5000000),
    )


@pytest.fixture
def root(tmp_path):
    (tmp_path / "work").mkdir()
    return tmp_path


def child(root, code):
    script = (
        "import os, sys\nfrom pathlib import Path\nfrom tests.test_guarded_recovery import harness, DONE\nroot = Path(sys.argv[1])\n"
        + code
    )
    return subprocess.Popen(
        [sys.executable, "-c", script, str(root)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )


def test_approve_in_fresh_process(root):
    h = harness(root, [[WRITE, ("r", "read_file", {"path": "note"})]])
    state = h.run("repair", plan="write then verify", max_steps=3)
    run = state["runId"]
    assert state["status"] == "WAITING_APPROVAL" and not (root / "work/note").exists()
    code = f"h=harness(root,[[DONE]])\ns=h.approve({run!r},'w')\nassert s['status']=='COMPLETED'"
    workers = [child(root, code) for _ in range(2)]
    messages = [worker.communicate(timeout=30) for worker in workers]
    assert sorted(w.returncode for w in workers) == [0, 1], messages
    end = h.recovery.store.load(run)
    assert end["steps"][0]["observations"] == [{"written": "note"}, {"text": "updated", "truncated": False}]
    assert end["startedAt"] == end["updatedAt"] == 5
    assert end["remainingSteps"] == 1 and end["plan"] == "write then verify"
    assert end["decisionsBy"] == {"manual": 1, "auto": 0}
    assert [t["sequence"] for t in end["transitions"]] == list(range(1, len(end["transitions"]) + 1))
    assert any(t.get("checkpoint") == state["version"] for t in end["transitions"])
    assert sum(json.loads(line)["decision"] == "executed" for line in (root / "audit").read_text().splitlines()) == 1
    with pytest.raises(ValueError):
        h.approve(run, "w")


@pytest.mark.parametrize("after", [False, True])
def test_uncommitted_claim(root, after):
    h = harness(root, [[WRITE]])
    run = h.run("repair")["runId"]
    proc = child(
        root,
        f"""h=harness(root,[])
write=h.sandbox.write_file
def interrupt(**args):
    if {after!r}: write(**args)
    os._exit(17)
h.sandbox.write_file=interrupt
h.approve({run!r},'w')
""",
    )
    proc.communicate(timeout=30)
    assert proc.returncode == 17
    state = h.resume(run)
    assert state["status"] == "RECONCILIATION"
    assert state["pendingApproval"]["phase"] == "UNKNOWN_RESULT"
    assert (root / "work/note").exists() == after
    assert h.resume(run, reconcile=True)["status"] == "RECONCILIATION"
    reviewed = harness(root, [[DONE]]).resolve_write(run, "w", "Operator inspected target")
    assert reviewed["results"]["w"] == {"reconciled": "Operator inspected target"}
    assert (root / "work/note").exists() == after


def test_drift_and_context(root):
    for name in ("a", "b"):
        (root / "work" / name).write_text(name)
    h = harness(root, [[("a", "read_file", {"path": "a"}), ("b", "read_file", {"path": "b"}), WRITE]])
    first = h.run("repair")
    run = first["runId"]
    (root / "work/a").write_text("changed")
    proc = child(root, f"s=harness(root,[]).resume({run!r}); assert s['status']=='RECONCILIATION'")
    stdout, stderr = proc.communicate(timeout=30)
    assert proc.returncode == 0, stderr
    state = h.recovery.store.load(run)
    assert [e["valid"] for e in state["evidence"]] == [False, True]
    assert not (root / "work/note").exists()
    assert h.resume(run, reconcile=True)["status"] == "WAITING_APPROVAL"

    class InspectModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            assert "Stale evidence" in str(messages)
            assert '"text": "b"' in str(messages)
            return super().generate(messages, **kwargs)

    end = harness(root, [], InspectModel([[DONE]])).reject(run, "w")
    assert end["status"] == "COMPLETED" and not (root / "work/note").exists()
    assert end["decisions"][0]["decision"] == "rejected"


def test_resume_after_committed_write(root):
    h = harness(root, [[WRITE]])
    run = h.run("repair", max_steps=2)["runId"]
    worker = child(
        root,
        f"""h=harness(root,[])
save=h.recovery.store.save
def interrupt(state):
    save(state)
    if 'w' in state['results']: os._exit(17)
h.recovery.store.save=interrupt
h.approve({run!r}, 'w')
""",
    )
    worker.communicate(timeout=30)
    assert worker.returncode == 17
    resumed = harness(root, [[DONE]])

    def unexpected_write(**kwargs):
        pytest.fail("Replayed a completed write")

    resumed.sandbox.write_file = unexpected_write
    end = resumed.resume(run)
    assert (end["status"], end["remainingSteps"]) == ("COMPLETED", 0)
    assert end["results"]["w"] == {"written": "note"}
