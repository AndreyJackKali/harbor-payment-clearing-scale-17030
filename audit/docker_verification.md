# Offline Docker Verification Report (`--network none`)

- **Image:** `clearingscale-17030:v1`
- **Started (UTC):** `2026-12-27T14:05:28Z` | **Finished (UTC):** `2026-12-27T14:05:53Z`
- **Overall Result:** `PASS`

| Baseline | Expected Reward | Actual Reward | Docker Exit | Result |
|---|---:|---:|---:|---|
| NOP (empty submission) | `0` | `0` | `1` | `PASS` |
| Oracle Run #1 (`solve.sh` + `test.sh`) | `1` | `1` | `0` | `PASS` |
| Oracle Run #2 (Determinism) | `1` | `1` | `0` | `PASS` |

## NOP Log Tail
```text
_database is not implemented in baseline v1
/tests/test_outputs.py:506: AssertionError: assert ['B_STD_1', '..._2', 'B_T0_1'] == ['B_RTGS_1', ...1', 'B_STD_3']
/tests/test_outputs.py:537: AssertionError: CLI ('migrate', '--db', '/tmp/pytest-of-root/pytest-0/test_m6_cli_end_to_end_migrate0/m6_cli.db') failed rc=1: Traceback (most recent call last):
/app/clearingscale/db.py:136: NotImplementedError: M1 migrate_database is not implemented in baseline v1
=========================== short test summary info ============================
FAILED test_outputs.py::test_m1_migrate_upgrades_v1_to_wal_and_is_idempotent
FAILED test_outputs.py::test_m1_covering_indexes_eliminate_full_table_scans_on_hot_queries
FAILED test_outputs.py::test_m1_set_based_load_batch_context_uses_at_most_6_selects[500]
FAILED test_outputs.py::test_m1_set_based_load_batch_context_uses_at_most_6_selects[2000]
FAILED test_outputs.py::test_m2_comparison_budget_speed_and_zero_minor_unit_drift
FAILED test_outputs.py::test_m3_pre_commit_hook_runs_outside_write_transaction
FAILED test_outputs.py::test_m3_eight_thread_hot_clearing_pool_storm_never_overdrafts_or_double_settles
FAILED test_outputs.py::test_m3_concurrent_duplicate_settlement_of_same_batch_settles_exactly_once
FAILED test_outputs.py::test_m4_true_lru_eviction_and_strict_byte_and_entry_bounds
FAILED test_outputs.py::test_m4_strict_ttl_boundary_expires_at_exact_ttl_equality
FAILED test_outputs.py::test_m4_single_flight_coalesces_16_concurrent_misses_into_1_loader_call
FAILED test_outputs.py::test_m5_streaming_memory_and_commit_count_are_bounded
FAILED test_outputs.py::test_m5_bad_record_rolls_back_entire_chunk_and_protects_settled_trades_and_volume
FAILED test_outputs.py::test_m6_urgent_reserve_protects_rtgs_and_t0_and_drains_in_priority_order
FAILED test_outputs.py::test_m6_cli_end_to_end_migrate_ingest_settle_verify_and_capacity_report
FAILED test_outputs.py::test_m6_verify_ledger_detects_imbalance_and_cli_exits_nonzero
16 failed, 9 passed in 2.87s
```

## Oracle Run #1 Log Tail
```text
ClearingScale M1-M6 optimization applied.
.........................                                                [100%]
25 passed in 7.90s
```
