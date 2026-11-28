import json

from smolagents.tools import validate_tool_arguments


class Gate:
    """Authorize calls in model order for one run."""

    def __init__(self, run_id, audit):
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
        self.audit.record(self.run_id, call, "authorized", "allow")
        return None

    def _deny(self, call, rule, message):
        self.audit.record(self.run_id, call, rule, "deny")
        return {"tool_call_id": call.id, "rule": rule, "error": message}
