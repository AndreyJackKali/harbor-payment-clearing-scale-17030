# Isolated Blind Model Trial Report (`ClearingScale-08017` / Problem `#17030`)

## 1. Sandbox Isolation Protocol
- **Mounted to solver:** ONLY `instruction.md` (`8,660` chars, `14,811` bytes UTF-8) and baseline `environment/app/` (`15` files) inside `/tmp/run818_sonnet/blind_trial_17030/`.
- **Strictly hidden:** `solution/`, `tests/`, `milestones/`, `audit/`, `task.toml`.
- **Grading:** Offline Docker `clearingscale-17030:v1` with `--network none`.

## 2. Timestamp, Wait-Time & Token Telemetry
| Trial ID | Model | UTC Window | Wall Time | Model Wait | Tool Active | Tool Calls | Prompt Tokens (`in` + `cache`) | Output Tokens | Total Observed Tokens | Offline Docker Grade |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `trial-01-isolated-blind-469s` | `gemini-4-carbon-high` | `2026-12-27T14:06:06Z` -> `2026-12-27T14:13:55Z` | `469.0s` | `446.0s` | `23.0s` | `20` | `70,271` (`37,936` + `32,335`) | `1,325` | `71,596` | `reward=0` (`9 passed, 16 failed`) |

## 3. Calibration & Spec Audit Takeaways
1. **Ultra-Long-Horizon Difficulty:** Within a `469.0s` (`~7.8 min`) blind time-box, the isolated solver completed full codebase reconnaissance (`20` tool calls across `instruction.md` and all `15` baseline files in `23.0s`) and spent `446.0s` planning the coupled 6-milestone refactor before hitting the cutoff (`reward = 0`), confirming non-trivial multi-module engineering depth.
2. **Contract & Baseline Alignment:** Verified `0` NUL bytes in `instruction.md`, explicit `pre_commit_hook` signature parity between `instruction.md` and baseline `clearingscale/engine.py` + `clearingscale/netting.py`, and index-name-agnostic `EXPLAIN QUERY PLAN` assertions in `tests/test_outputs.py`.
