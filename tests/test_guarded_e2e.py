import hashlib
import json
import subprocess
import sys
from pathlib import Path

from smolagents.guarded_harness.state_store import StateStore


def test_complete_repair_trace(tmp_path):
    output = tmp_path / "demo"
    script = Path(__file__).resolve().parents[1] / "examples/guarded_repair.py"

    def run(action):
        subprocess.run([sys.executable, script, action, output, "--model", "scripted"], check=True, timeout=60)
        return json.loads((output / "run.json").read_text())

    output.mkdir()
    paused = run("start")
    assert run("start") == paused
    assert paused["status"] == "WAITING_APPROVAL"
    end = run("approve")
    assert run("start") == end
    assert end["status"] == "COMPLETED"
    assert end["results"]["fail"]["exit_code"] != 0
    assert end["results"]["verify"]["exit_code"] == 0
    assert end["results"]["repair"] == {"written": "arithmetic.py"}
    assert "return left + right" in (output / "repair.diff").read_text()
    audit = [json.loads(line) for line in (output / "audit.jsonl").read_text().splitlines()]
    assert {e["run_id"] for e in audit} == {end["runId"]}
    for identifier in ("fail", "verify"):
        records = [e for e in audit if e.get("tool_call_id") == identifier]
        assert [e["actor"] for e in records] == ["sandbox", "gate", "execution"]
        evidence = end["evidence"][-1] if identifier == "verify" else end["evidence"][0]
        assert (records[-1]["step"], records[-1]["index"], records[-1]["exit_code"]) == (
            evidence["step"],
            evidence["index"],
            end["results"][identifier]["exit_code"],
        )
    for path, (_, version) in end["evidence"][-1]["sources"].items():
        assert version.split(":")[-1] == hashlib.sha256((output / "work" / path).read_bytes()).hexdigest()
    assert any(e["actor"] == "manual" and e["decision"] == "approved" and e["tool_call_id"] == "repair" for e in audit)
    assert any(
        e["actor"] == "validation" and e["decision"] == "allow" and e["tool_call_id"] == "finish" for e in audit
    )
    recovery = json.loads((output / "recovery.json").read_text())
    store = StateStore(output / "state.db")
    assert store.load(end["runId"], recovery["source_checkpoint"]) == paused
    assert any(e.get("checkpoint") == paused["version"] for e in audit)
    for e in audit:
        if e["actor"] == "state":
            assert store.load(end["runId"], e["version"])["status"] == e["decision"]
