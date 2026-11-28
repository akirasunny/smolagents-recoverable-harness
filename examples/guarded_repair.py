"""Start a disposable repair, inspect the proposed edit, then approve in another process."""

import argparse
import difflib
import json
import sys
from pathlib import Path

from smolagents.guarded_harness.completion import CompletionRequirements
from smolagents.guarded_harness.harness import GuardedHarness
from smolagents.guarded_harness.sandbox import Sandbox
from smolagents.guarded_harness.state_store import StateStore
from smolagents.models import ChatMessage, ChatMessageToolCall, ChatMessageToolCallFunction, Model, OpenAIModel


ORIGINAL = "def add(left, right):\n    return left - right\n"
TEST = "from arithmetic import add\n\nassert add(2, 3) == 5, 'addition regression'\n"
TASK = (
    "First run the regression command to observe its failure. Inspect arithmetic.py, repair only that file "
    "using write_file, run regression again and report the result."
)


class FixtureModel(Model):
    def __init__(self, starting):
        super().__init__()
        self.calls = iter(
            [
                ("fail", "run_test", {"command": "regression"}),
                ("inspect", "read_file", {"path": "arithmetic.py"}),
                ("repair", "write_file", {"path": "arithmetic.py", "text": ORIGINAL.replace(" - ", " + ")}),
            ]
            if starting
            else [
                ("verify", "run_test", {"command": "regression"}),
                ("finish", "final_answer", {"answer": "Addition regression passes."}),
            ]
        )

    def generate(self, messages, **kwargs):
        identifier, name, arguments = next(self.calls)
        return ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[
                ChatMessageToolCall(
                    id=identifier,
                    type="function",
                    function=ChatMessageToolCallFunction(name=name, arguments=arguments),
                )
            ],
        )


def dump(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def diff(before, after):
    return "".join(
        difflib.unified_diff(
            before.splitlines(True),
            after.splitlines(True),
            fromfile="before/arithmetic.py",
            tofile="after/arithmetic.py",
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "approve"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    work = root / "work"
    starting = args.action == "start"
    if starting:
        try:
            root.mkdir(parents=True, exist_ok=True)
        except FileExistsError:
            parser.error(f"OUTPUT must be a directory: {root}")
        if any(root.iterdir()):
            try:
                saved = json.loads((root / "run.json").read_text())
                run_id, status = saved["runId"], saved["status"]
            except (OSError, ValueError, KeyError, TypeError):
                parser.error(f"OUTPUT contains other files or an incomplete run. Use a new directory: {root}")
            print(f"Existing run {run_id}: {status}. Use a new OUTPUT for another run.")
            if status == "WAITING_APPROVAL":
                print("Review the proposed edit and use the approve command to continue.")
            return
        try:
            work.mkdir()
        except FileExistsError:
            parser.error(f"Another start is initializing {root}")
        (work / "arithmetic.py").write_text(ORIGINAL)
        (work / "regression.py").write_text(TEST)
    model = (
        FixtureModel(starting)
        if args.model == "scripted"
        else OpenAIModel(model_id=args.model, client_kwargs={"max_retries": 0, "timeout": 45})
    )
    store = StateStore(root / "state.db")
    harness = GuardedHarness(
        model,
        [],
        root / "audit.jsonl",
        sandbox=Sandbox(work, {"regression": [sys.executable, "-B", "regression.py"]}),
        state_store=store,
    )
    if starting:
        state = harness.run(
            TASK,
            requirements=CompletionRequirements(
                "test_repair", ("arithmetic.py",), ("arithmetic.py", "regression.py"), ("regression",)
            ),
            max_steps=12,
            max_tool_calls=16,
        )
    else:
        saved = json.loads((root / "run.json").read_text())
        pending = saved["pendingApproval"]
        if not pending or pending["call"]["arguments"]["path"] != "arithmetic.py":
            raise ValueError("Expected a reviewed repair of arithmetic.py")
        state = harness.approve(saved["runId"], pending["id"])
        dump(
            root / "recovery.json",
            dict(
                run_id=state["runId"],
                source_checkpoint=saved["version"],
                restored_cursor=saved["cursor"],
                approved_call=pending["id"],
                transitions=state["transitions"],
            ),
        )
    dump(root / "run.json", state)
    (root / "repair.diff").write_text(diff(ORIGINAL, (work / "arithmetic.py").read_text()))
    print(state["runId"], state["status"])
    if state["pendingApproval"]:
        arguments = state["pendingApproval"]["call"]["arguments"]
        print("Proposed path:", arguments["path"])
        print(diff((work / "arithmetic.py").read_text(), arguments["text"]))


if __name__ == "__main__":
    main()
