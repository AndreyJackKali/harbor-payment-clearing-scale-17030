# ClearingScale Milestone Decomposition & Acyclic Dependency Graph (`#17030` / `#08017`)

```mermaid
flowchart TD
  M1["M1: 原地WAL迁移+复合索引+集合化批量读"] --> M2["M2: 二分As-Of汇率匹配+预编译累进阶梯计费"]
  M1 --> M4["M4: 字节/条目双上限LRU+TTL单飞缓存"]
  M1 & M2 --> M3["M3: 锁外计费+热点清算户多边轧差原子防透支提交"]
  M1 & M3 --> M5["M5: 流式分块原子回滚+幂等日累计收单导入"]
  M1 & M2 & M3 & M4 & M5 --> M6["M6: 分级SLA紧急预留准入控制+复式零和审计+容量CLI"]
```

## Internal Coupling Rationale
- **`M1 -> M2`**: `CompiledPricingTable` consumes set-loaded FX rate series (`ORDER BY pair, effective_ts, id`) and fee brackets fetched in `<= 6` queries by `ClearingRepository.load_batch_context`.
- **`M1 + M2 -> M3`**: Multilateral hot-account netting requires both WAL concurrency (`M1`) and fast pre-transaction `SettlementBreakdown` evaluation outside the write lock (`M2`) so write locks hold for `< 1 ms`.
- **`M1 -> M4`**: `BoundedSnapshotCache` caches set-loaded merchant plan & FX snapshots keyed on schema v2 revision epochs.
- **`M1 + M3 -> M5`**: Streaming chunked ingestion shares WAL write concurrency (`M1`) and `SETTLED`-immutability / `merchant_daily_volume` invariants consumed by `M2`/`M3` settlement batches.
- **`M1..M5 -> M6`**: `ClearingEngine` and `clearingscale.cli` unify priority SLA admission (`RTGS_URGENT` / `T0_INSTANT` / `T1_BATCH`), cached snapshot pricing, multilateral netting, streaming ingestion, and global zero-sum double-entry ledger verification.
