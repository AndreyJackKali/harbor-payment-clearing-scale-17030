# Provenance, Compliance & Open-Source / AI Training License Statement (`ClearingScale` — Problem `#17030` / `#08017`)

## 1. Originality & Traceable Provenance
- **Author & Maintainer:** `VeridianLabs` (2026).
- **100% Original Engineering Benchmark:** Every source file, SQLite schema, deterministic synthetic multi-currency clearing workload generator (`environment/app/data/seed_data.py`), problem specification (`instruction.md`), reference optimization (`solution/solve.sh`), milestone decomposition & checkpoint suite (`milestones/`), semantic mutation test suite (`audit/mutants.json`), and verifier suite (`tests/`) was authored from scratch specifically for this Harbor v1.0 Ultra-Long-Horizon Payment Clearing & Settlement Performance & Capacity Engineering benchmark.
- **Not Stripped Open-Source Code:** The baseline v1 application (`environment/app/clearingscale/`) is a complete, self-contained, runnable multi-currency merchant clearing and reserve settlement engine passing all baseline ledger-conservation and penny-exactness checks out of the box, exhibiting authentic production capacity bottlenecks (N+1 SQLite queries in rollback mode, repeated linear FX/tier scans, hot-account row-lock contention on shared platform clearing/reserve ledgers, unbounded snapshot caches, eager full-file acquirer manifest materialization, and FIFO overload starvation).

## 2. Zero Production Data, Zero Credentials, Zero PII
- **100% Deterministic Synthetic Data:** All merchant profiles, multi-currency FX rate ticks (`USD`, `EUR`, `GBP`, `JPY`, `SGD`), progressive fee schedules, acquirer reconciliation batches, and platform reserve accounts are deterministically generated from fixed PRNG seeds (`seed = 17030`) using synthetic identifiers (`MCH_0001..MCH_0240`, `PLAT_CLEARING_USD`, `TRD_000001..`).
- **Zero Sensitive Content:** Contains **0** real production payment records, **0** live API keys/credentials/tokens/certificates, **0** personal identifiable information (PII) or cardholder data (PAN/CVV), and **0** restricted third-party proprietary assets.

## 3. Third-Party Runtime Dependencies & Licenses
The offline Harbor container (`environment/Dockerfile`, `--network none`) uses only permissive open-source packages:
1. **Python 3.12 (`python:3.12-slim` base image):** Python Software Foundation License Version 2 (`PSF-2.0`) / Debian standard base components.
2. **`pytest == 8.3.4` (`environment/requirements.txt`):** MIT License.
3. **SQLite 3 (bundled via Python standard library `sqlite3`):** Public Domain.

## 4. License & Permanent AI Model Training / Evaluation Grant (`Apache-2.0`)
This repository and all deliverables (code, synthetic datasets, documentation, milestone graphs, checkpoints, mutation manifests, and audit reports) are released under the **Apache License, Version 2.0 (`Apache-2.0`)** (see `LICENSE`).

In addition to all rights granted under `Apache-2.0`, `VeridianLabs` explicitly grants the customer, platform, and downstream licensees a perpetual, worldwide, irrevocable, royalty-free license to copy, redistribute, adapt, remix, rewrite, transform, benchmark, evaluate, fine-tune, and train artificial intelligence / machine learning models on every file in this deliverable without restriction.
