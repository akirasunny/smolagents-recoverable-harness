"""Drive a ToolCallingAgent one checkpointed batch at a time."""

import json
import time
from uuid import uuid4

from smolagents.agents import ToolCallingAgent
from smolagents.memory import ActionStep, SystemPromptStep, TaskStep, ToolCall
from smolagents.monitoring import Timing

from .checkpoint import fingerprint, invalidate
from .completion import missing_requirements, source_versions
from .gate import Gate
from .sandbox import WriteFile


class BatchAgent(ToolCallingAgent):
    """Use the framework's model invocation and parsing, deferring dispatch until saved."""

    def process_tool_calls(self, chat_message, memory_step):
        for request in chat_message.tool_calls:
            yield ToolCall(name=request.function.name, arguments=request.function.arguments, id=request.id)


class Recovery:
    def __init__(self, harness, store):
        self.harness = harness
        self.store = store
        self.sandbox = harness.sandbox

    def start(self, task, max_steps=20, plan=None, run_id=None, *, requirements=None, max_tool_calls=None):
        if max_steps is None:
            raise ValueError("A step budget is required")
        for limit in (max_steps, max_tool_calls):
            if limit is not None and (type(limit) is not int or limit < 0):
                raise ValueError("Budgets must be nonnegative integers")
        run_id = run_id or str(uuid4())
        with self.store.own(run_id):
            state = dict(
                runId=run_id,
                taskInput=task,
                startedAt=self.store.now(),
                status=None,
                version=0,
                workspace=str(self.sandbox.workspace),
                files=fingerprint(self.sandbox.workspace),
                requirements=requirements.configure(self.sandbox) if requirements is not None else None,
                maxToolCalls=max_tool_calls,
                budget=max_steps,
                counters={"toolCalls": 0, "steps": 0, "previous": None, "consecutive": 0},
                steps=[],
                evidence=[],
                pendingApproval=None,
                decisions=[],
                transitions=[],
                plan=plan,
                batch=[],
                cursor=0,
                results={},
                stopReason=None,
            )
            self.transition(state, "RUNNING")
            return self.drive(state)

    def transition(self, state, status, **details):
        state["status"] = status
        state["transitions"].append(
            dict(sequence=len(state["transitions"]) + 1, status=status, at=self.store.now(), **details)
        )
        self.store.save(state)
        pending = state["pendingApproval"]
        call = ToolCall(**pending["call"]) if pending else None
        self.harness.audit.record(
            state["runId"], call, "state_transition", status, actor="state", version=state["version"], **details
        )

    def resume(self, run_id, *, decision=None, call_id=None, source="manual", reconcile=False, resolution=None):
        if source not in {"manual", "auto"}:
            raise ValueError("Invalid decision source")
        with self.store.own(run_id):
            state = self.store.load(run_id)
            pending = state["pendingApproval"]
            if state["workspace"] != str(self.sandbox.workspace):
                raise ValueError("Checkpoint belongs to another workspace")
            if decision and (state["status"] != "WAITING_APPROVAL" or not pending or pending["id"] != call_id):
                raise ValueError("No matching pending approval")
            if state["status"] in {"COMPLETED", "STOPPED"}:
                return state
            checkpoint = state["version"]
            changed = invalidate(state, fingerprint(self.sandbox.workspace))
            if resolution is not None:
                if not pending or pending["phase"] != "UNKNOWN_RESULT" or pending["id"] != call_id:
                    raise ValueError("No matching unknown write to resolve")
                if not isinstance(resolution, str) or not resolution.strip():
                    raise ValueError("Record the observed outcome before continuing")
                if not changed:
                    pending.update(phase="resolved", resolution=resolution)
                    state["decisions"].append(
                        dict(
                            callId=call_id,
                            decision="reconciled",
                            source=source,
                            at=self.store.now(),
                            outcome=resolution,
                        )
                    )
                    self.harness.audit.record(
                        run_id, ToolCall(**pending["call"]), "write_reconciliation", "resolved", actor=source
                    )
                    self.transition(state, "RUNNING", checkpoint=checkpoint)
                    return self.drive(state)
            if pending and pending["phase"] in {"CLAIMED", "UNKNOWN_RESULT"}:
                pending["phase"] = "UNKNOWN_RESULT"
                self.transition(
                    state, "RECONCILIATION", reason="UNKNOWN_RESULT", changed=changed, checkpoint=checkpoint
                )
                return state
            if changed:
                if pending:
                    pending["phase"] = "STALE"
                self.transition(
                    state, "RECONCILIATION", reason="workspace_changed", changed=changed, checkpoint=checkpoint
                )
                return state
            if state["status"] == "RECONCILIATION" and not reconcile:
                return state
            if pending:
                if reconcile and pending["phase"] == "STALE":
                    pending["phase"] = "WAITING_APPROVAL"
                    self.transition(state, "WAITING_APPROVAL", checkpoint=checkpoint)
                if decision is None and pending["phase"] not in {"approved", "rejected", "resolved"}:
                    return state
            if decision:
                state["decisions"].append(dict(callId=call_id, decision=decision, source=source, at=self.store.now()))
                pending["phase"] = decision
                self.harness.audit.record(
                    run_id, ToolCall(**pending["call"]), "write_approval", decision, actor=source
                )
            self.transition(state, "RUNNING", checkpoint=checkpoint)
            return self.drive(state)

    def agent(self, state):
        agent = BatchAgent(model=self.harness.model, tools=[*self.harness.tools, WriteFile()])
        agent.memory.system_prompt = SystemPromptStep(agent.system_prompt)
        task = state["taskInput"]
        if state.get("requirements"):
            task += "\nCompletion requirements: " + json.dumps(state["requirements"])
        if state["plan"]:
            task += "\nPlan: " + str(state["plan"])
        agent.memory.steps.append(TaskStep(task))
        for record in state["steps"]:
            step = ActionStep(record["number"], Timing(start_time=0), model_output=record["message"])
            step.tool_calls = [ToolCall(**item) for item in record["calls"]]
            observations = []
            for observation in record["observations"]:
                evidence = next(
                    (
                        e
                        for e in state["evidence"]
                        if e["step"] == record["number"] and e["index"] == len(observations)
                    ),
                    None,
                )
                if evidence and not evidence["valid"]:
                    observations.append("Stale evidence; revalidate changed inputs: " + str(evidence["changed"]))
                else:
                    observations.append(json.dumps(observation))
            step.observations = "\n".join(observations)
            agent.memory.steps.append(step)
        return agent

    def drive(self, state):
        gate = Gate(state["runId"], self.harness.audit, self.sandbox)
        counters = state["counters"]
        gate.previous = tuple(counters["previous"]) if counters["previous"] else None
        gate.consecutive = counters["consecutive"]
        agent = BatchAgent(model=self.harness.model, tools=[*self.harness.tools, WriteFile()])
        while state["status"] == "RUNNING":
            if (
                not state["pendingApproval"]
                and state.get("maxToolCalls") is not None
                and counters["toolCalls"] >= state["maxToolCalls"]
            ):
                state["stopReason"] = "MAX_TOOL_CALLS"
                self.transition(state, "STOPPED")
                break
            if state["cursor"] == len(state["batch"]):
                if counters["steps"] >= state["budget"]:
                    state["stopReason"] = "MAX_STEPS"
                    self.transition(state, "STOPPED")
                    break
                self.next_batch(state, self.agent(state))
                continue
            call = ToolCall(**state["batch"][state["cursor"]])
            pending = state["pendingApproval"]
            if pending:
                if pending["phase"] == "resolved":
                    result = {"reconciled": pending["resolution"]}
                elif pending["phase"] == "approved":
                    pending["phase"] = "CLAIMED"
                    self.store.save(state)
                    result = self.sandbox.write_file(**call.arguments)
                    self.harness.audit.record(state["runId"], call, "write_result", "executed", actor="execution")
                    invalidate(state, fingerprint(self.sandbox.workspace))
                else:
                    result = {"error": "Write rejected"}
                state["pendingApproval"] = None
            else:
                counters["toolCalls"] = counters.get("toolCalls", 0) + 1
                # Charge the attempt before dispatch so an interruption cannot restore its budget.
                self.store.save(state)
                result = gate.authorize(call, agent.tools.get(call.name))
                counters.update(previous=gate.previous, consecutive=gate.consecutive)
                if call.id in state["results"]:
                    self.harness.audit.record(state["runId"], call, "consumed_call_id", "deny")
                    result = {"error": "Call ID already consumed", "tool_call_id": call.id}
                if result is None and call.name == "write_file":
                    state["pendingApproval"] = dict(id=call.id, call=vars(call), phase="WAITING_APPROVAL")
                    self.transition(state, "WAITING_APPROVAL")
                    break
                if result is None:
                    if call.name == "final_answer" and len(state["batch"]) != 1:
                        result = {"error": "final_answer requires a separate step"}
                    else:
                        result = self.execute(state, agent, call)
            state["results"].setdefault(call.id, result)
            state["steps"][-1]["observations"].append(result)
            state["cursor"] += 1
            if state["status"] == "COMPLETED":
                self.transition(state, "COMPLETED")
            else:
                self.store.save(state)
        return state

    def next_batch(self, state, agent):
        number = state["counters"]["steps"] + 1
        step = ActionStep(number, Timing(start_time=time.time()))
        agent.task = state["taskInput"]
        agent.step_number = number
        calls = [vars(c) for c in agent._step_stream(step) if isinstance(c, ToolCall)]
        state["batch"], state["cursor"] = calls, 0
        state["steps"].append(dict(number=number, message=step.model_output, calls=calls, observations=[]))
        state["counters"]["steps"] = number
        self.store.save(state)

    def execute(self, state, agent, call):
        config = state.get("requirements") or {}
        argument = call.arguments
        if call.name == "final_answer":
            invalidate(state, fingerprint(self.sandbox.workspace))
            missing = missing_requirements(state, self.sandbox)
            self.harness.audit.record(
                state["runId"], call, "completion_requirements", "deny" if missing else "allow", actor="validation"
            )
            if missing:
                return {"error": "Completion requirements unmet", "tool_call_id": call.id, "missing": missing}
        tracked = call.name in {"read_file", "run_test"}
        if tracked:
            before = fingerprint(self.sandbox.workspace)
            invalidate(state, before)
            if call.name == "read_file":
                path = argument["path"] if isinstance(argument, dict) else argument
                paths = [path]
            else:
                paths = config.get("sources", [])
            initial = source_versions(paths, self.sandbox, before)
        try:
            result = agent.execute_tool_call(call.name, argument)
        except Exception as exc:
            result = {"error": str(exc)}
        else:
            if call.name == "final_answer":
                state["output"] = result
                state["status"] = "COMPLETED"
        if tracked:
            after = fingerprint(self.sandbox.workspace)
            invalidate(state, after)
            final = source_versions(paths, self.sandbox, after)
            changed = [path for path in paths if initial[path] != final[path] or final[path] is None]
            dependencies = list(dict.fromkeys([*paths, *(v[0] for v in final.values() if v)]))
            evidence = dict(
                step=state["counters"]["steps"],
                index=state["cursor"],
                dependencies=dependencies or None,
                valid=not changed,
                changed=changed,
            )
            if call.name == "read_file":
                if "error" not in result:
                    evidence["read_version"] = final[path]
            else:
                name = argument["command"] if isinstance(argument, dict) else argument
                evidence.update(
                    command=name,
                    argv=list(self.sandbox.command(name)),
                    sources=initial,
                    exit_code=result.get("exit_code"),
                )
            state["evidence"].append(evidence)
            self.harness.audit.record(
                state["runId"],
                call,
                "tool_result",
                "error" if "error" in result else "returned",
                actor="execution",
                step=evidence["step"],
                index=evidence["index"],
                **({"command": name, "exit_code": evidence["exit_code"]} if call.name == "run_test" else {}),
            )
        return result
