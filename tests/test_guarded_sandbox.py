import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from smolagents.guarded_harness.harness import GuardedHarness
from smolagents.guarded_harness.sandbox import Sandbox
from tests.test_guarded_harness import ScriptedModel


@pytest.mark.parametrize("kind", ["traversal", "escape", "sensitive", "alias", "command"])
def test_boundary_denial_before_handler(tmp_path, kind):
    root = tmp_path / "work"
    root.mkdir()
    secret = root / ".aws" / "credentials"
    secret.parent.mkdir()
    secret.touch()
    (root / "alias").symlink_to(secret)
    (root / "outside").symlink_to(tmp_path)
    path = {
        "traversal": "artifacts/../../.env",
        "escape": "outside/record",
        "sensitive": ".aws/credentials",
        "alias": "alias",
    }.get(kind)
    audit = tmp_path / "record"
    audit.touch()
    tool, arguments = ("read_file", {"path": path}) if path else ("run_test", {"command": "unconfigured"})
    sandbox = Sandbox(root, {})
    sandbox.read_file = Mock()
    sandbox.run_test = Mock()
    model = ScriptedModel([[("bad", tool, arguments)], [("end", "final_answer", {"answer": "done"})]])
    GuardedHarness(model, [], audit, sandbox=sandbox).run("Check boundaries")
    sandbox.read_file.assert_not_called()
    sandbox.run_test.assert_not_called()
    denial = json.loads(audit.read_text().splitlines()[0])
    assert (denial["actor"], denial["decision"], denial["tool_call_id"]) == ("sandbox", "deny", "bad")


def test_allowed_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIVATE_VALUE", "secret")
    (tmp_path / "sample").write_text("hello!")
    script = "import os; print(os.getenv('PRIVATE_VALUE', 'clean') + os.environ['VISIBLE'] * 100000)"
    sandbox = Sandbox(
        tmp_path, {"probe": [sys.executable, "-c", script]}, output_limit=5, environment={"VISIBLE": "x"}
    )
    model = ScriptedModel(
        [
            [("read", "read_file", {"path": "sample"})],
            [("test", "run_test", {"command": "probe"})],
            [("end", "final_answer", {"answer": "done"})],
        ]
    )
    result = GuardedHarness(model, [], tmp_path / "audit", sandbox=sandbox).run(
        "Read and test", return_full_result=True
    )
    assert "'text': 'hello'" in result.steps[1]["observations"]
    observation = result.steps[2]["observations"]
    assert (
        "'output': 'clean'" in observation and "'exit_code': 0" in observation and "'truncated': True" in observation
    )


@pytest.mark.parametrize("cancel", [False, True])
def test_process_group_termination(tmp_path, cancel):
    child = "import os,time,pathlib; pathlib.Path('ready').write_text(str(os.getpid())); time.sleep(60)"
    parent = f"import subprocess,sys,time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)"
    sandbox = Sandbox(tmp_path, {"wait": [sys.executable, "-c", parent]}, timeout=10 if cancel else 1)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(sandbox.run_test, "wait")
        ready = tmp_path / "ready"
        deadline = time.monotonic() + 4
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        pid = int(ready.read_text())
        if cancel:
            sandbox.cancellation.set()
        with pytest.raises(InterruptedError if cancel else TimeoutError):
            future.result(timeout=4)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    pytest.fail("child process survived")
