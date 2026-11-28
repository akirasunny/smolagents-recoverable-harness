import json
from dataclasses import replace
from uuid import uuid4

from smolagents.agents import ToolCallingAgent, ToolOutput
from smolagents.memory import ToolCall

from .audit import AuditLog
from .gate import Gate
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
    def __init__(self, model, tools, audit_path, *, sandbox=None):
        self.sandbox = sandbox
        if sandbox is not None:
            if tools:
                raise ValueError("Sandbox runs support only the workspace and test tools")
            tools = [ReadFile(sandbox), RunTest(sandbox)]
        self.model = model
        self.tools = tools
        self.audit = AuditLog(audit_path)

    def run(self, task, **kwargs):
        gate = Gate(str(uuid4()), self.audit, self.sandbox)
        agent = _GuardedAgent(gate, model=self.model, tools=self.tools)
        return agent.run(task, **kwargs)
