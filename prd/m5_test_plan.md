# M5 end-to-end acceptance plan

Run commands from the fork root on dev. Activate the fork environment with `source .venv/bin/activate`. The scenario commands below run the real harness with deterministic model responses. Pytest creates an isolated workspace for each case. Add `--basetemp="$(mktemp -d)"` to retain checkpoints, audit logs, and workspace files for inspection.

| Criteria | Run with `pytest -q` followed by these arguments | Passing observation |
|---|---|---|
| G1, A1 | `tests/test_guarded_harness.py -k invalid_arguments` | Missing and mistyped inputs return the original call ID, produce an attributable denial, and invoke no handler. |
| G2 | `tests/test_guarded_harness.py -k consecutive_calls` | The third identical call is blocked across batch boundaries. A different call resets the count. |
| S1–S3 | `tests/test_guarded_sandbox.py -k 'boundary_denial or allowed_tools'` | Traversal, direct and aliased sensitive files, escaping links, and unconfigured commands never reach handlers. Valid calls respect environment and output limits. |
| S4 | `tests/test_guarded_sandbox.py -k process_group` | Both timeout and cancellation terminate the spawned child. |
| G3, G4, C1, C3 | `tests/test_guarded_recovery.py -k 'approve_in_fresh_process or committed_write'` | Pause before mutation, inspect the pending checkpoint, race approvals, and resume in a new process. One write succeeds, counters persist, and the remaining batch continues. |
| C2 | `tests/test_guarded_recovery.py -k uncommitted_claim` | Crashes on either side of the file change produce UNKNOWN_RESULT. Recording the observed outcome never replays the write. |
| C4 | `tests/test_guarded_recovery.py -k drift_and_context` | Workspace drift pauses the run, invalidates affected evidence and approval, and retains independent evidence in the restored context. |
| H1 | `tests/test_guarded_completion.py -k understanding` | Premature completion lists missing evidence and artifact. Resubmission succeeds after both exist. |
| H2 | `tests/test_guarded_completion.py -k 'fresh_test or unqualified or external_edit'` | Only the configured passing command on current sources qualifies. Failure, timeout, unrelated commands, and source changes invalidate acceptance. |
| H3 | `tests/test_guarded_completion.py -k 'budget or final_slot or unqualified'` | Exhaustion records a stop reason. Batch dispatch stops at the limit and approval after restart retains its charged slot. |
| A2 | `tests/test_guarded_e2e.py` | Follow the failed test, approval checkpoint, resumed write, passing test, and completion through correlated events, checkpoints, and workspace diff. |
| T1 | `tests/test_guarded_*.py` twice, then `pytest -q` with no selector | All P0 cases pass repeatedly and the complete repository suite passes. Retain the full output and process exit status even when blocked. |
| T2 | Run the real-model procedure below | A model-driven repair reaches validated completion using current test evidence. Its diff, audit, checkpoint history, and test outputs agree. |

## Repair demonstration

1. From the root run `python examples/guarded_repair.py start OUTPUT --model gpt-4o-mini` with a fresh output directory and OPENAI_API_KEY configured. The example uses a disposable arithmetic module, a fixed regression test and a configured local test command.
2. Inspect the proposed diff and the failing test in the run record. If the proposed edit repairs the module, run `python examples/guarded_repair.py approve OUTPUT --model gpt-4o-mini` in a new process. Review any subsequent proposal before approving it.
3. Inspect OUTPUT/run.json, audit.jsonl, recovery.json, repair.diff and the fixture in work/. Verify that the final test exited zero, its recorded hashes match the delivered source and test, and the completed state has the same run ID as the approval. The deterministic scenario uses the same procedure with `--model scripted`.

## Local setup and evidence inspection

Use the editable checkout and its virtual environment. The real-model example needs the OpenAI extra (`python -m pip install -e '.[openai]'`). The full upstream suite has additional dependencies listed under the test extra in pyproject.toml. Install those on a supported platform with `python -m pip install -e '.[test]'`. The guarded scenarios use pytest and the editable core library. Set OPENAI_API_KEY in the invoking shell for a real-model run.

For the checkpoint cases, inspect a specific version with `sqlite3 OUTPUT/state.db 'select version, json_extract(body, "$.status") from checkpoints order by version;'`. In the successful repair, the waiting checkpoint precedes the resumed RUNNING transition and the final COMPLETED checkpoint. In the interruption tests, inspect the pending approval phase for UNKNOWN_RESULT. Use the original tool call ID to match a decision to its execution and the run ID to join the state transitions.

The [evidence index](evidence/README.md) links the recorded executions.
