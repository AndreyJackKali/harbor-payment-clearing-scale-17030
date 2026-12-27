# ClearingScale — Payment Clearing & Settlement Performance & Capacity Engineering (`#17030` / `#08017`)

Harbor v1.0 Ultra-Long-Horizon expert benchmark for multi-currency merchant clearing, progressive tiered fee settlement, and hot-account multilateral reserve netting (`Apache-2.0`).

- **Task Contract:** `instruction.md` & `task.toml` (`environment_mode = "separate"`, `network_mode = "no-network"`)
- **Baseline Environment:** `environment/` (`clearingscale` package + deterministic synthetic workload `data/seed_data.py` + `tests_legacy/test_legacy_correctness.py`)
- **Reference Optimization (M1–M6):** `solution/solve.sh`
- **Offline Verifier Suite:** `tests/test.sh`, `tests/test_legacy_correctness.py`, `tests/test_outputs.py`
- **Milestone DAG & Checkpoints:** `milestones/milestones.json`, `milestones/DEPENDENCY_GRAPH.md`, `milestones/run_checkpoints.py`
- **Mutation & Anti-Cheat Audits:** `audit/mutants.json`, `audit/run_mutation_tests.py`, `audit/anti_cheat_check.py`
- **Provenance & AI Training License:** `LICENSE` (`Apache-2.0`) & `PROVENANCE_AND_LICENSE.md`
