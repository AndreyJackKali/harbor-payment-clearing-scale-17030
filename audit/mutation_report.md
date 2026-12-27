# Mutation Testing Report

- **Generated (UTC):** `2026-12-27T14:10:30.163338+00:00`
- **Kill Rate:** `24/24` (`100.0%`, threshold `95%`)
- **Invalid Mutants:** `0` | **Overall:** `PASS`

| ID | Milestone | File | Description | Status | Trigger |
|---|---|---|---|---|---|
| `MUT-01` | `M1` | `clearingscale/db.py` | Keep rollback journal instead of migrating database to WAL mode | `KILLED` | `/tests/test_outputs.py:43: AssertionError: assert 'delete' == 'wal'` |
| `MUT-02` | `M1` | `clearingscale/db.py` | Omit composite FX covering index ix_fx_pair_eff_id so FX queries degrade to table scan | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m1_covering_indexes_eliminate_full_table_scans` |
| `MUT-03` | `M1` | `clearingscale/repository.py` | INNER JOIN silently drops trades whose merchant references an unmapped plan_id instead of falling back to DEFAULT_STD | `KILLED` | `/tests/test_legacy_correctness.py:88: AssertionError: assert 58 == 60` |
| `MUT-04` | `M1` | `clearingscale/repository.py` | Invert FX id tie-break order so duplicate effective_ts picks oldest revision id instead of newest | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m1_set_based_load_batch_context_uses_at_most_6` |
| `MUT-05` | `M2` | `clearingscale/pricing.py` | Use round-half-up instead of bankers ROUND_HALF_EVEN on exact midpoint ties | `KILLED` | `FAILED ../../../tests/test_legacy_correctness.py::test_round_half_even_bankers_ties` |
| `MUT-06` | `M2` | `clearingscale/pricing.py` | Miss FX quotes whose effective_ts equals trade_ts exactly | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m2_comparison_budget_speed_and_zero_minor_unit` |
| `MUT-07` | `M2` | `clearingscale/pricing.py` | Omit min_fee_minor and max_fee_minor fee clamping | `KILLED` | `/tests/test_legacy_correctness.py:62: AssertionError: assert 10 == 25` |
| `MUT-08` | `M2` | `clearingscale/pricing.py` | Fail to advance intra-batch cumulative merchant volume across progressive fee brackets | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m2_comparison_budget_speed_and_zero_minor_unit` |
| `MUT-09` | `M3` | `clearingscale/netting.py` | Skip pre_commit_hook execution outside transaction (or fail hook contract) | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m3_pre_commit_hook_runs_outside_write_transact` |
| `MUT-10` | `M3` | `clearingscale/netting.py` | Remove atomic SQL non-negative balance guard on PLAT_CLEARING debit so concurrent batches overdraft below zero | `KILLED` | `/tests/test_legacy_correctness.py:115: AssertionError: assert 'SETTLED' == 'INSUFFICIENT_L` |
| `MUT-11` | `M3` | `clearingscale/netting.py` | Overwrite intra-batch account delta instead of summing multilateral net postings across trades | `KILLED` | `/tests/test_outputs.py:255: AssertionError: assert 8 == 5` |
| `MUT-12` | `M3` | `clearingscale/netting.py` | Do not re-check inside write transaction whether trades were concurrently settled by another worker | `KILLED` | `/tests/test_outputs.py:297: AssertionError: assert 4 == 1` |
| `MUT-13` | `M4` | `clearingscale/cache.py` | Serve stale cache entry when age equals ttl_sec exactly | `KILLED` | `/tests/test_outputs.py:347: AssertionError: assert {'rate': 1084500} is None` |
| `MUT-14` | `M4` | `clearingscale/cache.py` | Degrade cache eviction from true LRU to FIFO by not refreshing recency on get() hit | `KILLED` | `/tests/test_outputs.py:320: AssertionError: assert 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB` |
| `MUT-15` | `M4` | `clearingscale/cache.py` | Enforce only max_entries while ignoring max_bytes budget | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m4_true_lru_eviction_and_strict_byte_and_entry` |
| `MUT-16` | `M4` | `clearingscale/cache.py` | Disable Single-Flight coalescing so concurrent cache misses stampede the loader | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m4_single_flight_coalesces_16_concurrent_misse` |
| `MUT-17` | `M5` | `clearingscale/ingestor.py` | Overwrite already-SETTLED trades during manifest replay | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m5_bad_record_rolls_back_entire_chunk_and_prot` |
| `MUT-18` | `M5` | `clearingscale/ingestor.py` | Double-count merchant_daily_volume on PENDING trade upsert by forgetting to subtract old_amt | `KILLED` | `/tests/test_outputs.py:457: AssertionError: Expected idempotent (+2500 - 2000) -> 3500, go` |
| `MUT-19` | `M5` | `clearingscale/ingestor.py` | Commit valid prefix of a corrupted chunk instead of atomic chunk rollback | `KILLED` | `/tests/test_outputs.py:442: AssertionError: Valid prefix of failed chunk must be rolled ba` |
| `MUT-20` | `M5` | `clearingscale/ingestor.py` | Eagerly materialize entire JSONL file string in memory instead of line streaming | `KILLED` | `/tests/test_outputs.py:413: AssertionError: Peak memory 19429453 exceeded 6 MB streaming b` |
| `MUT-21` | `M6` | `clearingscale/admission.py` | Remove urgent reserve cap so T1_BATCH traffic consumes RTGS_URGENT and T0_INSTANT reserved capacity | `KILLED` | `/tests/test_outputs.py:516: AssertionError: assert ['S_ONLY_1', 'S_ONLY_2'] == ['S_ONLY_1'` |
| `MUT-22` | `M6` | `clearingscale/admission.py` | Admit and drain batches in FIFO timestamp order instead of priority SLA rank | `KILLED` | `/tests/test_outputs.py:506: AssertionError: assert ['B_STD_1', '...1', 'B_STD_3'] == ['B_R` |
| `MUT-23` | `M6` | `clearingscale/engine.py` | Bypass double-entry ledger zero-sum conservation verification | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m6_verify_ledger_detects_imbalance_and_cli_exi` |
| `MUT-24` | `M6` | `clearingscale/cli.py` | Break CLI capacity-report conservation status output | `KILLED` | `FAILED ../../../tests/test_outputs.py::test_m6_cli_end_to_end_migrate_ingest_settle_verify` |
