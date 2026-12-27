from __future__ import annotations

import sqlite3
from pathlib import Path


class QueryCounter:
    """Tracks SQL statement classifications and commit counts via sqlite3 trace callbacks."""

    def __init__(self) -> None:
        self.select_count = 0
        self.write_count = 0
        self.commit_count = 0
        self.statements: list[str] = []

    def reset(self) -> None:
        self.select_count = 0
        self.write_count = 0
        self.commit_count = 0
        self.statements.clear()

    def trace(self, sql: str) -> None:
        s = sql.strip()
        upper = s.upper()
        if len(self.statements) < 200:
            self.statements.append(s)
        if upper.startswith("SELECT"):
            self.select_count += 1
        elif upper.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            self.write_count += 1
        elif upper.startswith("COMMIT"):
            self.commit_count += 1


SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT PRIMARY KEY,
    settlement_currency TEXT NOT NULL,
    reserve_bps INTEGER NOT NULL,
    min_fee_minor INTEGER NOT NULL,
    max_fee_minor INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fee_tiers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    min_volume_minor INTEGER NOT NULL,
    max_volume_minor INTEGER,
    fee_bps INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS merchants (
    merchant_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE'
);

CREATE TABLE IF NOT EXISTS merchant_daily_volume (
    merchant_id TEXT PRIMARY KEY,
    cumulative_minor INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fx_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pair TEXT NOT NULL,
    effective_ts INTEGER NOT NULL,
    rate_ppm INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    currency TEXT NOT NULL,
    balance_minor INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    priority TEXT NOT NULL DEFAULT 'T1_BATCH',
    submitted_ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED'
);

CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    merchant_id TEXT NOT NULL,
    source_currency TEXT NOT NULL,
    amount_minor INTEGER NOT NULL,
    trade_ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    priority TEXT NOT NULL DEFAULT 'T1_BATCH',
    gross_settlement_minor INTEGER,
    platform_fee_minor INTEGER,
    reserve_withhold_minor INTEGER,
    merchant_net_minor INTEGER
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    trade_id TEXT,
    account_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    delta_minor INTEGER NOT NULL,
    entry_kind TEXT NOT NULL
);
"""


def connect_db(db_path: str | Path, counter: QueryCounter | None = None, timeout: float = 5.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    if counter is not None:
        conn.set_trace_callback(counter.trace)
    return conn


def init_v1_schema(db_path: str | Path) -> None:
    conn = connect_db(db_path)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.executescript(SCHEMA_V1_SQL)
        conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '1')")
    finally:
        conn.close()


def migrate_database(db_path: str | Path) -> dict:
    """Baseline v1 stub: not yet migrated to WAL + composite indexes."""
    raise NotImplementedError("M1 migrate_database is not implemented in baseline v1")
