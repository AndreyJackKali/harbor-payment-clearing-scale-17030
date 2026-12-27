# ClearingScale：多币种商户清分、阶梯计费与备付金轧差高性能清结算引擎（性能与容量工程）

## 1. 背景与工程问题

你在维护一套已上线运行的支付机构日终与准实时清结算核心服务 **`ClearingScale`**（位于 `/app/clearingscale`）。当前 v1 版本在小规模单线程商户清分下金额计算完全准确、借贷分录平衡，但在日终大促峰值（多币种收单批次对账、累进阶梯手续费重算、风险备付金留存与跨线程热点平台清算户轧差并发冲击）下出现严重的性能退化与容量雪崩：

1. **N+1 嵌套查询与回滚日志瓶颈（M1）**：SQLite 运行在默认回滚日志（Rollback Journal）模式，且缺少关键复合索引；结算单个批次时逐笔嵌套查询商户签约方案、历史生效汇率（As-Of FX Rate）与阶梯费率档位，1,000 笔交易即可触发超过 3,000 次 SQL 查询。
2. **重复费率表解析与线性汇率扫描（M2）**：每笔交易重复反序列化累进费率配置并全表线性扫描汇率序列，比较次数随 `交易数 × (汇率点数 + 费率档位数)` 呈二次方膨胀；优化过程中必须严格保持**逐分零偏差（0 minor-unit drift）**，即银行家舍入（`ROUND_HALF_EVEN`）与 `商户净额 + 平台手续费 + 备付金留存 == 结算本币总额` 恒等式与 v1 基线逐笔完全一致。
3. **热点平台清算/备付金账户锁竞争与透支风险（M3）**：所有商户清分均需扣减或划转共享热点账户（如 `PLAT_CLEARING_USD`、`PLAT_RESERVE_USD`）。v1 在写事务内部执行耗时计费计算并逐笔更新热点账户，8 线程并发结算时频繁触发锁超时或余额校验竞态（超额扣款导致备付金为负）。
4. **无界商户快照与汇率矩阵缓存内存泄漏及惊群（M4）**：`SnapshotCache` 无条目数、字节上限与 TTL 过期机制，持续运行后内存无限增长；并发冷启动未命中同一热点键时重复回源加载（缺乏 Single-Flight 合并）。
5. **全量内存加载的收单对账文件导入与非幂等重放（M5）**：`AcquirerIngestor` 在首个事务提交前将整份 JSONL 收单清单一次性读入内存，且重放含已清分（`SETTLED`）记录或损坏记录的分块时会错误覆盖终态交易、重复累加商户日累计交易额（`merchant_daily_volume`）或留下半截脏分块。
6. **峰值过载下 FIFO 阻塞高优清算通道（M6）**：过载冲击下 v1 按 FIFO 顺序无差别处理所有请求，导致大批量 `T1_BATCH` 日终普通批次耗尽系统配额并饿死 `RTGS_URGENT`（大额实时全额清算）与 `T0_INSTANT`（秒级到账）高优通道。

---

## 2. 代码目录与基线约定

工作目录为 `/app`（Python 3.12 + SQLite 3，离线无外网环境）：

- `clearingscale/config.py`：容量预算、缓存限制、优先级配额与数据库默认参数。
- `clearingscale/models.py`：领域数据模型（`TradeRecord`, `MerchantPlan`, `FxQuote`, `FeeTier`, `SettlementBreakdown`, `BatchResult`, `CapacityReport`）。
- `clearingscale/db.py`：SQLite 连接管理、Schema 初始化、查询/事务计数器（`QueryCounter`）与原地迁移入口 `migrate_database(db_path)`。
- `clearingscale/repository.py`：批次待清分交易、商户方案、汇率序列与累进费率档位的数据读取层。
- `clearingscale/pricing.py`：As-Of 汇率折算、累进/边际阶梯手续费与备付金计提引擎（含比较预算计数器 `comparison_count`）。
- `clearingscale/netting.py`：多商户与热点平台清算户/备付金户的双边及多边轧差（Netting）与原子账务提交器。
- `clearingscale/cache.py`：带条目上限、字节上限、TTL 与并发单飞（Single-Flight）合并的 `BoundedSnapshotCache`。
- `clearingscale/ingestor.py`：流式分块、全有或全无原子回滚且幂等更新日累计额的收单清算文件导入器。
- `clearingscale/admission.py`：分级令牌桶与紧急预留槽位准入控制器（`PriorityAdmissionController`）。
- `clearingscale/engine.py`：统一编排迁移、导入、准入、计费、轧差与复式记账零和校验的 `ClearingEngine`。
- `clearingscale/cli.py`：命令行入口 `python -m clearingscale.cli`（支持 `migrate`、`ingest`、`settle`、`verify-ledger`、`capacity-report`）。
- `data/seed_data.py`：确定性合成压测数据集生成器。
- `tests_legacy/test_legacy_correctness.py`：基线功能与会计分录平衡回归测试（你的改造必须保持 100% 兼容通过）。

> **重要约束**：严禁通过跳过真实账务落库、篡改汇率/费率精度、伪造统计计数器或破坏复式记账零和守恒来换取吞吐量。

---

## 3. 六大耦合里程碑与量化验收契约（M1 – M6）

### M1：原地 WAL 迁移、覆盖复合索引与集合化批次读取（`db.py`, `repository.py`）
1. 实现幂等的 `migrate_database(db_path) -> dict`：
   - 将已有 v1 数据库原地升级为 `PRAGMA journal_mode = WAL`，写入 `schema_meta(version = 2)`，重复执行不报错、不丢失任何存量交易与账务余额。
   - 建立覆盖高频访问路径的复合索引（至少覆盖 `trades(batch_id, status, merchant_id, trade_ts)`、`fx_rates(pair, effective_ts, id)`、`fee_tiers(plan_id, min_volume_minor)`、`ledger_entries(batch_id, account_id)`），使关键批量读取的 `EXPLAIN QUERY PLAN` 不再出现针对大表的无索引全表嵌套扫描。
2. 将 `ClearingRepository.load_batch_context(conn, batch_id)` 改造为**集合化读取（Set-Based Reads）**：
   - 无论单个批次包含 `500` 笔还是 `5,000` 笔待清分交易，`SELECT` 语句执行总数必须 **`<= 6` 次**（v1 基线为 `3N + 2`）。
   - **边界语义保持**：若商户关联的 `plan_id` 在签约表中缺失，必须回退至默认方案 `DEFAULT_STD`（等同 `LEFT JOIN` 回退，绝不可因 `INNER JOIN` 静默丢弃待清分交易）；同一汇率对在相同 `effective_ts` 存在多条修正报价时，必须选取 `effective_ts <= trade_ts` 中 `effective_ts` 最大且 **`id` 最大**（最新修正版）的报价。

### M2：二分索引 As-Of 汇率匹配与预编译累进阶梯计费（`pricing.py`）
1. 构建预排序汇率时间轴与预编译累进费率前缀和表（`CompiledPricingTable`）：
   - 对每笔交易的汇率匹配采用二分查找（`O(log F)`），阶梯累进手续费采用前缀累计快速定位（`O(log T)`）。
   - 在 `2,000` 笔多币种交易 × `400` 条历史汇率 × `8` 档阶梯费率下，`pricing_engine.comparison_count` 必须 **`<= 35,000`**（v1 线性扫描超过 `800,000`），单批纯计费耗时在 2 vCPU 容器内 **`<= 0.35s`**。
2. **逐分零偏差契约（0 Minor-Unit Drift）**：
   - 所有汇率折算：`gross_settlement_minor = round_half_even(amount_minor * rate_ppm / 1_000_000)`。
   - 累进阶梯手续费（Marginal Progressive Tiers）：按商户当日已累计清分本币额 `prior_daily_volume_minor` 起算，跨档部分按各档 `fee_bps` 分段计费求和后执行 `round_half_even(..., 10_000)`，并受方案 `min_fee_minor` 与 `max_fee_minor` 夹逼。
   - 备付金留存：`reserve_withhold_minor = round_half_even(gross_settlement_minor * reserve_bps / 10_000)`。
   - 商户应收净额：`merchant_net_minor = gross_settlement_minor - platform_fee_minor - reserve_withhold_minor`，逐笔满足四项之和守恒且与 v1 参考实现 **100% 逐分一致**。

### M3：热点清算/备付金账户多边轧差与锁外计算原子提交（`netting.py`, `engine.py`）
1. **锁外计算 + 净额聚合轧差（Multilateral Netting）**：
   - `ClearingEngine.settle_batch(batch_id, counter=None, pre_commit_hook=None)` 与 `NettingCommitter.settle_context(db_path, ctx, pricing, pre_commit_hook=None, counter=None)` 均支持可选的 `pre_commit_hook: Callable[[], None] | None` 参数。严禁在持有 SQLite 写事务锁期间执行计费或调用慢速外部钩子（`pre_commit_hook`）：所有交易的 `SettlementBreakdown` 计算及 `pre_commit_hook()` 调用必须在进入 `BEGIN IMMEDIATE` 写事务前完成。
   - 同一子批次内针对同一账户（尤其是共享热点 `PLAT_CLEARING_<CCY>`、`PLAT_FEE_<CCY>`、`PLAT_RESERVE_<CCY>` 及高频商户户 `MCH_SETTLE_<MERCHANT_ID>_<CCY>`）的多笔借贷发生额必须先在内存中轧差累加为每个账户一条净额变动（按 `account_id` 字典序规范化排序后再加锁更新，彻底消除死锁）。
2. **防透支与高并发热点争用**：
   - 在写事务内必须重新校验源清算资金池账户 `PLAT_CLEARING_<CCY>` 的最新可用余额 `balance_minor >= required_net_payout_minor`（`balance_minor` 绝不允许扣成负数；余额不足时回滚并返回 `BatchResult(status="INSUFFICIENT_LIQUIDITY", ...)`）以及每笔交易当前状态仍为 `PENDING`（若已被并发 worker 清分则回滚并返回 `BatchResult(status="STALE_ALREADY_SETTLED", ...)`，防止重复清分）。
   - 在 `8` 个并发线程同时争抢同一热点 `PLAT_CLEARING_USD` 资金池（例如池内余额仅够支付其中 `5` 个批次）时，必须做到：**0 死锁 / 0 未捕获 `OperationalError: database is locked`**（内置有界退避重试）、**0 超额透支（期末 `balance_minor >= 0`）**、**0 重复清分**，且每个成功批次的数据库写提交次数 `commit_count <= 2`。

### M4：字节与条目双受限的 LRU+TTL 缓存及 Single-Flight 防惊群（`cache.py`）
1. 实现线程安全的 `BoundedSnapshotCache(max_entries, max_bytes, ttl_sec)`：
   - **双上限严格驱逐**：同时强制 `len(cache) <= max_entries` 与 `current_bytes <= max_bytes`（按 UTF-8 JSON 序列化或精确递归字节估算）；超限时按**真正 LRU（最近最少使用）**顺序驱逐（`get` 命中必须刷新访问新近度，绝不可退化为 FIFO）。单个对象若本身 `entry_bytes > max_bytes`，直接返回计算结果而不污染/清空已有缓存。
   - **严格 TTL 边界**：当 `now - inserted_at >= ttl_sec`（含**恰好等于 `ttl_sec`**）时视为已过期，必须淘汰并重新回源。
   - **Single-Flight 并发合并**：当 `N`（如 `16`）个线程在同一时刻请求同一个未命中或刚过期的 `key` 时，`get_or_load(key, loader)` 只能调用底层 `loader` **恰好 `1` 次**，所有等待线程共享该次加载结果（若 `loader` 抛出异常，异常透传给当前等待者且不得缓存脏失败状态，后续重试可正常恢复）。

### M5：流式分块、原子回滚与幂等体积累加的收单文件导入（`ingestor.py`）
1. 实现 `AcquirerIngestor.ingest_jsonl_stream(stream_or_path, chunk_size=1000)`：
   - **流式有界内存**：按生成器/迭代器分块读取并每 `chunk_size` 笔提交一次事务；导入 `20,000` 笔收单记录时，Python `tracemalloc` 峰值增量内存必须 **`<= 6.0 MB`**，总提交次数等于有效分块数 `ceil(N / chunk_size)`。
   - **分块级全有或全无原子性（Chunk Atomicity）**：若某个分块中第 `k` 条记录格式非法（如缺失必填字段、`amount_minor <= 0`、非法币种），**整个当前分块**必须完整回滚（前序已成功提交的分块保留，当前损坏分块不得留下任何半截前缀记录或虚增的 `merchant_daily_volume`）。
   - **终态保护与幂等覆盖（Idempotent Upsert）**：
     - 若库中同 `trade_id` 已处于 `SETTLED` 终态，重放导入必须**跳过保护**（不得回退状态、不得篡改已清分金额、不得改动 `merchant_daily_volume`）。
     - 若库中同 `trade_id` 处于 `PENDING` 状态且重放修正了 `amount_minor`，`merchant_daily_volume` 必须精确按差额 `(+ new_minor - old_minor)` 更新，多次重放同一文件后 `merchant_daily_volume` 与真实待清分+已清分总额严丝合缝。

### M6：分级 SLA 准入控制、复式记账零和审计与容量报告 CLI（`admission.py`, `engine.py`, `cli.py`）
1. **分级令牌桶与紧急容量预留（Priority Admission Control）**：
   - 清算请求分为三级 SLA：`RTGS_URGENT`（最高优） > `T0_INSTANT`（次高优） > `T1_BATCH`（普通批量）。
   - 给定窗口总容量预算 `window_capacity_trades` 与紧急预留比例 `urgent_reserve_ratio`（例如总预算 `1,000` 笔，预留 `30%` = `300` 笔专供 `RTGS_URGENT` 与 `T0_INSTANT`）：`T1_BATCH` 最多只能消耗非预留部分（`700` 笔），超出的 `T1_BATCH` 立即标记为 `SHED_DEFERRED`（优雅削峰延后，绝不丢单或阻塞队列），从而保证随后到达的 `RTGS_URGENT` / `T0_INSTANT` 100% 获准进入。
   - 获准进入同一调度周期的批次必须严格按 **`(priority_rank, submitted_ts, batch_id)`** 顺序执行（绝不可退化为普通 FIFO）；当低优批次因资金池不足降级/延后时，不得污染高优通道状态，且一旦补充流动性或进入下一窗口可正常重入清分。
2. **全局复式记账零和守恒校验（`verify_ledger_conservation(conn)`）**：
   - 任意时刻，所有批次产生的 `ledger_entries` 按币种汇总借贷净额必须严格等于 **`0`**（平台清算池扣减 `-gross` + 商户结算户入账 `+merchant_net` + 平台手续费户入账 `+platform_fee` + 平台备付金户入账 `+reserve_withhold` == `0`），且每笔 `SETTLED` 交易恰好对应平衡分录。
3. **统一 CLI 接口（`python -m clearingscale.cli`）**：
   - `migrate --db <path>`：输出 JSON `{"migrated": true, "schema_version": 2, "journal_mode": "wal", "indexes": [...]}`（退出码 `0`）。
   - `ingest --db <path> --file <jsonl> [--chunk-size 1000]`：输出 JSON `{"ingested": ..., "updated": ..., "skipped_settled": ..., "failed_chunks": ..., "commits": ...}`。
   - `settle --db <path> [--batch-id <id>] [--max-capacity <n>]`：执行分级准入与批量轧差清分，输出 JSON 摘要。
   - `verify-ledger --db <path>`：校验全局借贷零和守恒、非负资金池与日累计额一致性，通过时输出 JSON `{"valid": true, ...}`（退出码 `0`，失衡时退出码非 `0`）。
   - `capacity-report --db <path>`：运行内置标准容量基准检查并输出 JSON 指标报告（包含 `select_queries`, `pricing_comparisons`, `commits`, `cache_hit_rate`, `conservation_ok`）。

---

## 4. 自检与调试建议

你可以在 `/app` 内直接运行基线回归测试与 CLI 命令验证行为：

```bash
pytest -q tests_legacy/test_legacy_correctness.py
python -m clearingscale.cli migrate --db /tmp/demo.db
python -m clearingscale.cli capacity-report --db /tmp/demo.db
```

请确保所有模块接口、返回字典字段与异常行为在单线程和多线程高并发场景下均稳定、确定性可复现。
