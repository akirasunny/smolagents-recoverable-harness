# Guarded Harness Implementation Plan

Build a recoverable harness around the existing `ToolCallingAgent` for code understanding and test repair. The model proposes actions. The harness owns authorization, execution boundaries, persistence, recovery, and acceptance. Criterion IDs and priorities follow the [assignment PRD](guarded_harness_requirements.md).

## Milestone dependencies

Implement in order M1 → M2 → M3 → M4 → M5. Add tests and audit events as each behavior lands.

| Milestone | Requires | Dependency |
|---|---|---|
| M1. Gate | Existing local agent smoke test | The fake-model run provides the entry point for testing dispatch. |
| M2. Sandbox | M1 | Sandbox checks run through the Gate before dispatch. |
| M3. Approval and recovery | M1 and M2 | Approved operations still pass Gate and Sandbox checks. Within M3, implement C2 before enabling G4 so execution starts are durable before any approved write can occur. |
| M4. Completion and limits | M2 and M3 | Completion depends on recorded test outcomes, workspace identity, and persisted counters. |
| M5. End-to-end verification | M1–M4 | Full-run audit correlation and the real-model demonstration depend on the assembled harness. |

File names below refer to the planned harness modules and test suite.

## M1. Gate and rejection audit

- **Acceptance criteria** — G1, G2, A1 (P0).
- **What we can verify** — Invalid arguments return a structured error with the original tool call ID and leave the handler invocation count at zero. The third consecutive identical call is blocked. Rejection records include `rule`, `decision`, `actor`, and `tool_call_id`.
- **Audit timestamps** — Each allowed or denied event carries an integer `recordedAt` in UTC Unix epoch milliseconds, sampled immediately before append. Use append order to reconstruct the decision sequence, including when timestamps coincide. Test both decisions with a fixed clock.
- **Affected files** — `gate.py`, `audit.py`, `harness.py`, `tests/`.
- **Test plan** — Start with G1 through the real agent loop using a fake model and a handler spy. Parameterize missing and incorrectly typed arguments. Send three identical calls with distinct IDs and assert two executions, then inspect the third response and its audit record.

## M2. Sandbox boundaries

- **Acceptance criteria** — S1 and S3 (P0), S2 and S4 (P1).
- **What we can verify** — Traversal, sensitive paths, symlink escapes, and unconfigured commands are rejected before execution. Permitted execution obeys environment and output limits. Timeout or cancellation terminates the child process group.
- **Affected files** — `sandbox.py`, `gate.py`, `audit.py`, `harness.py`, `tests/`.
- **Test plan** — Use temporary workspaces to exercise ordinary paths, traversal, sensitive paths, and symlinks pointing outside the workspace. Assert the handler or subprocess launcher remains untouched for denials and inspect the audit record. Use a configured fixture command to check environment and output restrictions, then use a fixture process with a child to verify termination for both timeout and cancellation.

## M3. Approval, checkpoints, and recovery

- **Acceptance criteria** — G3–G4 and C1–C4 (P0).
- **What we can verify** — A write pauses in `WAITING_APPROVAL` with the target unchanged. An approved call executes once. Safe checkpoints contain run progress, steps, plans, evidence, budgets, and pending approvals. A fresh process restores progress and counters. A write with no durable result becomes `UNKNOWN_RESULT` and is held for reconciliation. Workspace changes invalidate stale evidence or approvals and pause resumption.
- **Durable run record** — Persist the run ID, original task input, status, stop reason when present, steps, counters, plan, evidence, remaining budget, pending approvals, and write outcomes. Store `startedAt` and `updatedAt` in UTC Unix epoch milliseconds. Set both at creation, preserve `startedAt` across resume, and commit `updatedAt` with each state change.
- **Lifecycle history** — Record approval and rejection decisions with their source and derive manual and automatic decision counts from that history. Persist numbered, timestamped state transitions across processes. On resume, record the source checkpoint and continue the transition sequence. Automatic approval and a limit of one pending action remain optional design choices.
- **Affected files** — `state_store.py`, `checkpoint.py`, `gate.py`, `sandbox.py`, `audit.py`, `harness.py`, `tests/`.
- **Test plan** — Inspect persisted state after safe steps and while approval is pending. Approve a call and retry the same ID, checking bytes and invocation count. Inject an interruption after the file changes and before the result is committed, then resume in a separate process and assert zero replay. Also resume from a clean checkpoint and verify restored counters and completed actions. Change the workspace between processes and assert stale evidence and approval cannot authorize further execution. Use a controlled clock across save and resume to check the original task, run ID, stable start time, committed update time, transition numbering, and source checkpoint. Verify decision counts against the persisted history after restart.

### Resume from a safe boundary (C2–C4)

Use SQLite for durable state and checkpoints. Expose approval and resume through the Python harness API. For M3, the approved operation is a workspace-relative text write.

1. **Inspect the current workspace and outstanding actions.** Before invoking the model or dispatching a tool, compare the relevant files with their checkpointed fingerprints. For each pending call, inspect its durable approval, execution claim, and result. Compare the observed workspace with the inputs recorded for each test result and approval.
2. **Reconcile run state.** Skip writes with committed results. A claimed write with no durable result becomes `UNKNOWN_RESULT`, even when the current file has the intended content. Record the ambiguity and hold the call for reconciliation without replaying it.
3. **Invalidate stale evidence and approvals.** Record which inputs changed and which conclusions depend on them. Preserve evidence whose inputs are verified unchanged. Require revalidation of affected conclusions and fresh approval for affected writes. If the dependency scope is uncertain, mark that evidence stale. Persist these findings before pausing for workspace reconciliation.
4. **Rebuild the model context.** After reconciliation clears the run to resume, restore the original task, plan, prior calls and results, remaining budget, duplicate-call counters, and position within any interrupted batch. Keep stale observations in the history with their invalidation reason so the model can distinguish them from current evidence.
5. **Continue the loop.** Resume at the first unfinished action in model order. A pending approval keeps the run paused. Record the source checkpoint and continue the transition sequence across processes.

**Recovery test** — In a fresh process, resume a checkpoint containing two pieces of evidence with independent file dependencies and a pending approval. Change one dependency before resume. Assert that recovery retains the unaffected evidence, invalidates the affected evidence and approval, records the reason, and makes zero model or handler calls while paused. After reconciliation, inspect the first model input and the next dispatched call to verify that the corrected context and batch position survived. Exercise the ambiguous-write case separately and assert zero replay even when the target already contains the proposed text.

## M4. Completion evidence and limits

- **Acceptance criteria** — H1–H3 (P0).
- **What we can verify** — The harness rejects completion when required deliverables are missing. Passing test evidence applies to the source version tested. A source change requires a fresh passing run. Exhausting the configured iteration count or budget yields an explicit `StopReason`.
- **Affected files** — `harness.py`, `state_store.py`, `checkpoint.py`, `gate.py`, `sandbox.py`, `audit.py`, `tests/`.
- **Test plan** — Script premature and valid completion attempts with the fake model. For code understanding, check the required artifact and its evidence. For test repair, record a passing test, mutate the source, and verify completion is rejected until tests pass again. Independently exhaust the iteration limit and a configured budget and assert the persisted stop reason and terminal status.

## M5. End-to-end verification

- **Acceptance criteria** — T1 (P0), A2 and T2 (P1).
- **What we can verify** — The deterministic suite covers every P0 case and passes on repeated runs. One complete task can be reconstructed from Gate, Sandbox, State, Approval, and execution records. One real-model run produces corroborating artifacts, diffs, test records, and audit logs.
- **Affected files** — `tests/` and the modules that emit or correlate run records, principally `audit.py` and `harness.py`.
- **Test plan** — Run `pytest -q` repeatedly and map each P0 criterion to a test. Use a deterministic full run with an approval and resume to trace events by `run_id` and `tool_call_id`. Run one real-model test-repair task in a disposable workspace and retain the artifact, diff, test outcome, and audit log for review.

- **Submission evidence** — Package the source code and tests with the actual `pytest -q` output, at least one complete run record, one audit log, and one checkpoint recovery record. Use the deterministic approval-and-resume run to capture the checkpoint, the resumed state, and evidence that completed writes were not replayed. Keep the real-model run as evidence for T2.
