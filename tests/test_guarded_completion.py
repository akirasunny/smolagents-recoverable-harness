import sys

import pytest

from smolagents.guarded_harness.completion import CompletionRequirements
from smolagents.guarded_harness.harness import GuardedHarness
from smolagents.guarded_harness.sandbox import Sandbox
from smolagents.guarded_harness.state_store import StateStore
from tests.test_guarded_harness import ScriptedModel
from tests.test_guarded_recovery import DONE, child


def make(root, batches, commands=None, timeout=5):
    work = root / "work"
    work.mkdir(exist_ok=True)
    return GuardedHarness(
        ScriptedModel(batches),
        [],
        root / "audit",
        sandbox=Sandbox(work, commands or {}, timeout=timeout),
        state_store=StateStore(root / "db"),
    )


def answer(call_id):
    return (call_id, "final_answer", {"answer": "finished"})


READ = ("read", "read_file", {"path": "code.py"})
PASS = ("test", "run_test", {"command": "suite"})


def test_understanding_requires_artifact_and_read(tmp_path):
    batches = [[answer("early")], [READ], [("write", "write_file", {"path": "report", "text": "analysis"})], [DONE]]
    h = make(tmp_path, batches)
    (tmp_path / "work/code.py").write_text("pass")
    (tmp_path / "work/report").touch()
    rules = CompletionRequirements("code_understanding", ("report",), ("code.py",))
    state = h.run("explain", requirements=rules, max_tool_calls=4)
    assert state["results"]["early"] == {
        "error": "Completion requirements unmet",
        "tool_call_id": "early",
        "missing": ["Provide a nonempty artifact: report", "Read current source: code.py"],
    }
    end = h.approve(state["runId"], "write")
    assert end["status"] == "COMPLETED" and end["counters"]["toolCalls"] == 4


def test_repair_requires_fresh_test_after_approved_write(tmp_path):
    commands = {"suite": [sys.executable, "-c", "open('cache','w').close()"]}
    h = make(tmp_path, [[PASS], [("w", "write_file", {"path": "code.py", "text": "v2"})]], commands)
    (tmp_path / "work/code.py").write_text("v1")
    rules = CompletionRequirements("test_repair", (), ("code.py",), ("suite",))
    paused = h.run("repair", requirements=rules)
    resumed = make(tmp_path, [[answer("stale")], [("again", *PASS[1:])], [DONE]], commands)
    end = resumed.approve(paused["runId"], "w")
    assert end["status"] == "COMPLETED" and "missing" in end["results"]["stale"]
    assert end["evidence"][0]["changed"] == ["code.py"]
    assert end["evidence"][-1]["valid"]


@pytest.mark.parametrize(
    "script,selected",
    [
        ("raise SystemExit(1)", "suite"),
        ("import time; time.sleep(5)", "suite"),
        ("open('code.py','w').write('v2')", "suite"),
        ("pass", "other"),
    ],
)
def test_unqualified_test_evidence(tmp_path, script, selected):
    h = make(
        tmp_path,
        [[("t", "run_test", {"command": selected})], [DONE]],
        {"suite": [sys.executable, "-c", script], "other": [sys.executable, "-c", "pass"]},
        timeout=0.2 if "sleep" in script else 5,
    )
    (tmp_path / "work/code.py").write_text("v1")
    end = h.run(
        "repair", requirements=CompletionRequirements("test_repair", (), ("code.py",), ("suite",)), max_steps=2
    )
    assert end["status"] == "STOPPED" and end["stopReason"] == "MAX_STEPS"
    assert end["results"]["done"]["missing"] == ["Pass test on current sources: suite"]


def test_call_budget_mid_batch(tmp_path):
    h = make(tmp_path, [[READ, ("w", "write_file", {"path": "x", "text": "x"})]])
    (tmp_path / "work/code.py").write_text("v1")
    end = h.run("read", max_tool_calls=1)
    assert end["stopReason"] == "MAX_TOOL_CALLS" and end["cursor"] == 1
    assert end["pendingApproval"] is None


def test_restart_with_final_slot_reserved_for_write(tmp_path):
    h = make(tmp_path, [[("w", "write_file", {"path": "x", "text": "x"})]])
    paused = h.run("write", max_tool_calls=1)
    proc = child(
        tmp_path,
        f"""from tests.test_guarded_completion import make
h=make(root,[])
end=h.approve({paused["runId"]!r},'w')
assert end['stopReason']=='MAX_TOOL_CALLS' and end['counters']['toolCalls']==1
""",
    )
    _, stderr = proc.communicate(timeout=30)
    assert proc.returncode == 0, stderr
    assert (tmp_path / "work/x").read_text() == "x"
    assert h.resume(paused["runId"])["status"] == "STOPPED"


def test_final_answer_rechecks_external_edit(tmp_path):
    h = make(tmp_path, [[PASS], [DONE]], {"suite": [sys.executable, "-c", "pass"]})
    source = tmp_path / "work/code.py"
    source.write_text("v1")

    class EditingModel(ScriptedModel):
        def generate(self, messages, **kwargs):
            reply = super().generate(messages, **kwargs)
            if reply.tool_calls[0].id == "done":
                source.write_text("v2")
            return reply

    h.model = EditingModel([[PASS], [DONE]])
    end = h.run(
        "repair", requirements=CompletionRequirements("test_repair", (), ("code.py",), ("suite",)), max_tool_calls=2
    )
    assert end["stopReason"] == "MAX_TOOL_CALLS" and end["remainingToolCalls"] == 0
    assert end["results"]["done"]["missing"] == ["Pass test on current sources: suite"]
    assert end["evidence"][0]["changed"] == ["code.py"]
