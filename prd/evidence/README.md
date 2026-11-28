# M5 verification evidence

The [test plan](../m5_test_plan.md) gives the commands and acceptance criteria for each scenario.

The deterministic repair completed in run `690139ce-1410-4c08-ba91-e0a8b68270d9`. A fresh process approved the write from checkpoint 10. The regression failed before the write and passed on the repaired workspace. Inspect the [run record](scripted/run.json), [audit decisions](scripted/audit.jsonl), [recovery record](scripted/recovery.json), and [source diff](scripted/repair.diff) together.

The two guarded-suite executions are recorded in [first run](harness-first.txt) and [second run](harness-second.txt). The [full-suite output](pytest-full.txt) and [exit status](pytest-full.exit) cover the entire checkout.

The gpt-4o-mini repair completed in run `cf4bef8c-e6db-4219-b4a7-c9dab08c37ea`. The operator approved the proposed one-line fix at checkpoint 10. The regression exited 1 before the change and 0 afterward. The final evidence hashes matched the [submitted workspace](real/work). See the [run](real/run.json), [diff](real/repair.diff), [audit log](real/audit.jsonl), and [checkpoint recovery record](real/recovery.json).

The two focused runs each passed all 26 guarded tests. The full checkout run used the activated environment with `PYTEST_TIMEOUT=45 pytest -q` and localhost test-server access. Exit code 1. Pytest reported `73 failed, 945 passed, 74 skipped, 58 warnings, 3 errors in 122.67s (0:02:02)`. Failures and errors occurred outside the guarded tests. Optional provider and ML dependencies are incomplete on this Intel macOS Python 3.13 installation. A clean full-suite run remains outstanding.
