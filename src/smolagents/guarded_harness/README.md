# Guarded coding harness

The harness wraps `ToolCallingAgent` for repository tasks such as explaining source code and repairing tests. The model proposes tool calls. The application checks their arguments and permissions, executes approved actions, and decides whether the evidence supports the final answer. Durable runs checkpoint progress in SQLite so an operator can review a write and continue in a fresh process.

## Setup and first run

From the repository root, use Python 3.10 or newer and a virtual environment. The scripted demo runs locally without credentials.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e . pytest
python examples/guarded_repair.py start ./repair-demo --model scripted
```

Inspect the proposed diff and the failed regression in `repair-demo/run.json`. To approve that write and continue in a new process, run:

```bash
python examples/guarded_repair.py approve ./repair-demo --model scripted
```

The demo saves the final workspace under `repair-demo/work/` alongside the run record, audit log, checkpoint database, recovery record, and diff. Repeating `start` reports the saved status. Use a fresh output directory for a second run. For the real-model example, install the OpenAI extra with `python -m pip install -e '.[openai]'`, configure `OPENAI_API_KEY`, and substitute `gpt-4o-mini` for `scripted` in both commands.

When constructing a durable harness in Python, pass a `Sandbox` and a `StateStore` to `GuardedHarness`. Place the database and audit log outside the managed workspace. The sandbox uses POSIX file and process APIs. Configure trusted test commands as fixed argument lists with absolute executables. Those commands run with the host user's filesystem permissions.

## Durable run flow

```mermaid
flowchart TD
    A[Start or resume] --> B[Load checkpoint and check workspace on resume]
    B -->|Changed inputs or uncertain write| R[Pause for reconciliation]
    R -->|Operator resolves| B
    B --> L[Check remaining budget and batch position]
    L -->|Limit reached| S[Stop with reason]
    L -->|Within budget| G[Gate checks next model call]
    G -->|Denied| O[Record observation and checkpoint]
    G -->|Read or test| X[Sandbox reads file or runs configured command]
    X --> O
    G -->|Write| P[Checkpoint pending write and wait for approval]
    P -->|Rejected| O
    P -->|Approved and inputs current| W[Persist claim then execute write]
    W -->|Result recorded| O
    W -->|Interrupted before result commit| R
    G -->|Final answer| V[Validate configured artifacts and current evidence]
    V -->|Missing or stale| O
    V -->|Accepted| F[Checkpoint completed run]
    O --> L
```

A write claim without a committed result becomes `UNKNOWN_RESULT` on recovery. The operator inspects the target before recording the outcome. For test repair, configure the source files and required test commands explicitly. Completion compares the latest qualifying test results with the current versions of those files.

## File structure

| Location | Responsibility |
|---|---|
| [harness.py](harness.py) | Public API for starting, resuming, approving, rejecting, and resolving writes. |
| [gate.py](gate.py) | Argument validation, duplicate detection, and pre-dispatch policy checks. |
| [sandbox.py](sandbox.py) | Workspace file boundaries, approved writes, command execution, output limits, and process cleanup. |
| [recovery.py](recovery.py) | Durable agent loop, approval lifecycle, budgets, batch position, and context restoration. |
| [state_store.py](state_store.py) | Versioned SQLite checkpoints and exclusive run ownership. |
| [checkpoint.py](checkpoint.py) | Workspace fingerprints and stale evidence detection. |
| [completion.py](completion.py) | Application-defined artifact, source-read, and test requirements. |
| [audit.py](audit.py) | Append-only JSONL events correlated by run and tool call. |
| [prd/](../../../prd/) | Assignment requirements, milestone plans, test guide, and recorded submission evidence. |
| [Example](../../../examples/guarded_repair.py) and [tests](../../../tests/) | Runnable repair demo and the `test_guarded_*.py` suites. |

## Test guide and recorded results

Run `python -m pytest -q tests/test_guarded_*.py` from the repository root. The [end-to-end test plan](../../../prd/m5_test_plan.md) maps scenarios to commands and pass criteria. The [requirements](../../../prd/guarded_harness_requirements.md) and [implementation plan](../../../prd/guarded_harness_implementation_plan.md) describe milestone scope.

At M5, all 26 guarded tests passed twice. The real-model repair resumed after manual approval, passed its regression, and reached `COMPLETED`. The full repository run recorded 945 passed, 73 failed, 74 skipped, and 3 errors. All failures and errors were outside the guarded suites. The [evidence index](../../../prd/evidence/README.md) links the two focused runs, [full pytest output](../../../prd/evidence/pytest-full.txt), and [real-model repair record](../../../prd/evidence/real/run.json).
