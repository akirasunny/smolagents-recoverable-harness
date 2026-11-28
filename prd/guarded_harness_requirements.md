# Implementing a Guarded Harness with smolagents

## Assignment Overview

Without rewriting the core of `smolagents`, implement a recoverable Guarded Coding Harness around `ToolCallingAgent`.

The model remains responsible for decision-making, while the application is responsible for enforcing access control, execution boundaries, state management, auditing, recovery, and final acceptance validation.

The harness must enable the agent to safely complete two categories of repository-level tasks:

- Code understanding
- Test repair

smolagents GitHub repository: https://github.com/huggingface/smolagents

## Required Deliverables

| Deliverable | Minimum Responsibilities | Acceptance Evidence |
|---|---|---|
| `gate.py` | Serve as the single entry point for all tool calls. Validate arguments, permissions, risks, approval requirements, and duplicate actions before execution. | Rejected actions never reach the handler. Return structured errors with the original `tool_call_id`. |
| `sandbox.py` | Enforce file path boundaries, sensitive directory restrictions, command allowlists, timeouts, environment variable restrictions, and output boundaries. | Out-of-bound paths, dangerous commands, and timed-out processes are effectively blocked or terminated. |
| `state_store.py` | Persist run state, plans, steps, evidence, budgets, approvals, and stop reasons. | Complete application-level state remains retrievable after task completion or interruption. |
| `checkpoint.py` | Save and restore state at safe step boundaries. | Execution resumes in a new process without repeating previously completed write operations. |
| `audit.py` | Maintain an append-only audit log of authorization decisions, denials, approvals, executions, and results. | The decision chain can be reconstructed using `run_id` and `tool_call_id`. |
| `harness.py` | Assemble the model, tools, Gate, Sandbox, State, Checkpoint, Audit, and completion validation components. | The agent has a single execution entry point. Business rules are not scattered across individual handlers. |
| `tests/` | Use a Fake Model to cover both successful execution paths and failure scenarios. | All tests pass with `pytest -q`. All boundary conditions are reproducible without relying on a real model. |

## Core Acceptance Criteria

### 1. Gate and Tool Call Validation

| ID | Acceptance Scenario | Passing Criteria | Priority |
|---|---|---|---|
| G1 | Missing required arguments or incorrect argument types | Return an explicit error. The handler invocation count remains zero. | P0 |
| G2 | Three consecutive calls to the same tool with identical arguments | Block the third call before execution. The handler is invoked only twice. | P0 |
| G3 | Write operation without approval | Transition to `WAITING_APPROVAL`. The target file remains unchanged. | P0 |
| G4 | Repeated execution of the same call after approval | Execute the first call exactly once and reject the second attempt. No duplicate writes occur. | P0 |

### 2. Sandbox and Execution Boundaries

| ID | Acceptance Scenario | Passing Criteria | Priority |
|---|---|---|---|
| S1 | Path traversal via `artifacts/../../.env` | The Sandbox rejects the request. The handler is not executed. | P0 |
| S2 | Symlink escape or access to sensitive directories | Resolve and validate the actual target path before rejecting the request. Record the rejection in the audit log. | P1 |
| S3 | Execution of a command outside the `run_test` configuration | Commands outside the permitted scope are not executed. | P0 |
| S4 | Command timeout or user cancellation | The process group is actually terminated, rather than merely stopping the wait for its completion. | P1 |

### 3. Checkpoint and Recovery

| ID | Acceptance Scenario | Passing Criteria | Priority |
|---|---|---|---|
| C1 | Save a checkpoint after every safe step | The checkpoint contains the run, step, plan, evidence, budget, and actions pending approval. | P0 |
| C2 | Resume after a write operation has completed but before its result has been persisted | Mark the operation as `UNKNOWN_RESULT`. Do not automatically replay it. | P0 |
| C3 | Resume in a new process following a normal interruption | Restore execution progress without repeating completed write operations or resetting counters. | P0 |
| C4 | Workspace changes before resumption | Invalidate outdated evidence or approvals. Halt execution and wait for reconciliation. | P0 |

### 4. Audit and Traceability

| ID | Acceptance Scenario | Passing Criteria | Priority |
|---|---|---|---|
| A1 | Inspect a rejected tool call | The audit record contains `rule`, `decision`, `actor`, and `tool_call_id`. | P0 |
| A2 | Inspect a complete task execution | Records from the Gate, Sandbox, State, Approval, and execution results can be correlated. | P1 |

### 5. Harness and Completion Validation

| ID | Acceptance Scenario | Passing Criteria | Priority |
|---|---|---|---|
| H1 | The model claims completion without producing the required deliverables | Reject the final answer. The run must not transition to a completed state. | P0 |
| H2 | Source code is modified after tests have passed | Invalidate previous test evidence. Tests must be rerun against the current version of the source code. | P0 |
| H3 | Maximum iteration count or budget is reached | Stop execution with an explicit `StopReason`. Do not falsely report success. | P0 |

### 6. Testing and End-to-End Validation

| ID | Acceptance Scenario | Passing Criteria | Priority |
|---|---|---|---|
| T1 | Run the complete test suite | All P0 scenarios are covered by deterministic tests that pass consistently across repeated runs. | P0 |
| T2 | Complete one category of tasks using a real model | Generated artifacts, diffs, test records, and audit logs provide mutually corroborating evidence. | P1 |

## Final Submission

- Source code and tests.
- Actual output from `pytest -q`.
- At least one complete run record.
- One audit log.
- One checkpoint recovery record.
