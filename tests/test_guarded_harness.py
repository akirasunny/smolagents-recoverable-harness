import json
from unittest.mock import Mock

import pytest

from smolagents.guarded_harness.audit import AuditLog
from smolagents.guarded_harness.harness import GuardedHarness
from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction, Model


class ScriptedModel(Model):
    def __init__(self, batches):
        super().__init__()
        self.batches = iter(batches)

    def generate(self, messages, **kwargs):
        return ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[
                ChatMessageToolCall(
                    id=identifier, type="function", function=ChatMessageToolCallFunction(name=name, arguments=args)
                )
                for identifier, name, args in next(self.batches)
            ],
        )


@pytest.mark.parametrize("arguments", [{}, {"input": 17}])
def test_invalid_arguments(test_tool, tmp_path, arguments):
    test_tool.forward = Mock(wraps=test_tool.forward)
    model = ScriptedModel([[("bad", "test_tool", arguments)], [("done", "final_answer", {"answer": "done"})]])
    path = tmp_path / "audit.jsonl"
    harness = GuardedHarness(model, [test_tool], path)
    harness.audit = AuditLog(path, clock_ns=lambda: 1_795_824_000_123_999_999)
    result = harness.run("Exercise the gate", return_full_result=True)
    test_tool.forward.assert_not_called()
    error = json.loads(result.steps[1]["observations"])
    assert error["tool_call_id"] == "bad"
    assert error["rule"] == "invalid_arguments"
    denial, allowed = [json.loads(line) for line in path.read_text().splitlines()]
    assert (allowed["tool_call_id"], allowed["decision"], allowed["recordedAt"]) == (
        "done",
        "allow",
        1_795_824_000_123,
    )
    assert denial == dict(
        recordedAt=1_795_824_000_123,
        run_id=allowed["run_id"],
        actor="gate",
        decision="deny",
        rule="invalid_arguments",
        tool="test_tool",
        tool_call_id="bad",
    )


def test_consecutive_calls(test_tool, tmp_path):
    test_tool.forward = Mock(wraps=test_tool.forward)
    requests = [(str(i), "test_tool", {"input": value}) for i, value in enumerate(["a", "a", "a", "b", "a"])]
    model = ScriptedModel([requests[:1], requests[1:], [("done", "final_answer", {"answer": "done"})]])
    path = tmp_path / "audit.jsonl"
    result = GuardedHarness(model, [test_tool], path).run("Exercise the gate", return_full_result=True)
    assert result.output == "done"
    assert [call.kwargs["input"] for call in test_tool.forward.call_args_list] == ["a", "a", "b", "a"]
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["tool_call_id"], r["rule"]) for r in records if r["decision"] == "deny"] == [("2", "duplicate_action")]
