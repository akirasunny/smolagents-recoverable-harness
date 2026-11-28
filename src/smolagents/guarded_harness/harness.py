import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from smolagents.agents import ToolCallingAgent, ToolOutput
from smolagents.memory import ToolCall

from .audit import AuditLog
from .gate import Gate
from .recovery import Recovery
from .sandbox import ReadFile, RunTest


class _GuardedAgent(ToolCallingAgent):
    def __init__(self, gate, **kwargs):
        super().__init__(**kwargs)
        self.gate = gate

    def process_tool_calls(self, chat_message, memory_step):
        calls = []
        observations = []
        for request in chat_message.tool_calls:
            call = ToolCall(name=request.function.name, arguments=request.function.arguments, id=request.id)
            calls.append(call)
            rejection = self.gate.authorize(call, self.tools.get(call.name))
            if rejection is None:
                # Dispatch accepted calls individually to preserve model order within a batch.
                step = replace(memory_step, observations=None)
                yield from super().process_tool_calls(replace(chat_message, tool_calls=[request]), step)
                observations.append(step.observations)
            else:
                observation = json.dumps(rejection)
                yield call
                yield ToolOutput(
                    id=call.id, output=rejection, is_final_answer=False, observation=observation, tool_call=call
                )
                observations.append(observation)
        memory_step.tool_calls = calls
        memory_step.observations = "\n".join(observations)


class GuardedHarness:
    def __init__(self, model, tools, audit_path, *, sandbox=None, state_store=None):
        self.sandbox = sandbox
        if sandbox is not None:
            if tools:
                raise ValueError("Sandbox runs support only the workspace and test tools")
            tools = [ReadFile(sandbox), RunTest(sandbox)]
        self.model = model
        self.tools = tools
        self.audit = AuditLog(audit_path)
        self.recovery = None
        if state_store is not None:
            if sandbox is None or any(
                path.is_relative_to(sandbox.workspace) for path in (state_store.path, Path(audit_path).resolve())
            ):
                raise ValueError("Durable runs require a sandbox with state and audit storage outside the workspace")
            self.recovery = Recovery(self, state_store)

    def resume(self, run_id, *, reconcile=False):
        return self.recovery.resume(run_id, reconcile=reconcile)

    def approve(self, run_id, call_id):
        return self.recovery.resume(run_id, decision="approved", call_id=call_id)

    def reject(self, run_id, call_id):
        return self.recovery.resume(run_id, decision="rejected", call_id=call_id)

    def resolve_write(self, run_id, call_id, observed_outcome):
        """Record a reviewed UNKNOWN_RESULT and continue without dispatching the write."""
        return self.recovery.resume(run_id, call_id=call_id, resolution=observed_outcome)

    def run(self, task, **kwargs):
        """Run a task. Durable runs accept requirements=CompletionRequirements(...) and max_tool_calls.

        Requirements and budgets are captured in the initial checkpoint and restored by resume().
        Omit requirements for a generic run without repository-specific acceptance checks.
        """
        if self.recovery:
            return self.recovery.start(task, **kwargs)
        gate = Gate(str(uuid4()), self.audit, self.sandbox)
        agent = _GuardedAgent(gate, model=self.model, tools=self.tools)
        return agent.run(task, **kwargs)
