import json

from smolagents.tools import validate_tool_arguments

from .sandbox import SandboxDenied


class Gate:
    """Authorize calls in model order for one run."""

    def __init__(self, run_id, audit, sandbox=None):
        self.sandbox = sandbox
        self.run_id = run_id
        self.audit = audit
        self.previous = None
        self.consecutive = 0

    def authorize(self, call, tool):
        signature = (call.name, json.dumps(call.arguments, sort_keys=True))
        self.consecutive = self.consecutive + 1 if signature == self.previous else 1
        self.previous = signature
        if tool is None:
            return self._deny(call, "unknown_tool", f"Unknown tool {call.name}")
        arguments = call.arguments
        if arguments is None:
            arguments = {}
        elif not isinstance(arguments, dict):
            if not isinstance(arguments, str) or len(tool.inputs) != 1:
                return self._deny(call, "invalid_arguments", "Expected named tool arguments")
            arguments = {next(iter(tool.inputs)): arguments}
        try:
            validate_tool_arguments(tool, arguments)
        except (TypeError, ValueError) as error:
            return self._deny(call, "invalid_arguments", str(error))
        if self.consecutive >= 3:
            return self._deny(call, "duplicate_action", "Repeated identical tool call")
        if self.sandbox and call.name in {"read_file", "run_test", "write_file"}:
            try:
                if call.name == "read_file":
                    self.sandbox.resolve_file(arguments["path"])
                elif call.name == "write_file":
                    self.sandbox.write_target(arguments["path"])
                else:
                    self.sandbox.command(arguments["command"])
            except (SandboxDenied, OSError, RuntimeError) as error:
                return self._deny(call, "sandbox_boundary", str(error), actor="sandbox")
            self.audit.record(self.run_id, call, "sandbox_boundary", "allow", actor="sandbox")
        if call.name == "write_file" and self.sandbox:
            self.audit.record(self.run_id, call, "write_approval", "require_approval")
        else:
            self.audit.record(self.run_id, call, "authorized", "allow")
        return None

    def _deny(self, call, rule, message, *, actor="gate"):
        self.audit.record(self.run_id, call, rule, "deny", actor=actor)
        return {"tool_call_id": call.id, "rule": rule, "error": message}
