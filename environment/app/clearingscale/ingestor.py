from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, TextIO

from .config import SUPPORTED_CURRENCIES
from .db import QueryCounter, connect_db


class AcquirerIngestor:
    """Baseline v1 ingestor: materializes entire file eagerly and blindly overwrites rows."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)

    def ingest_jsonl_stream(
        self,
        stream_or_path: str | Path | TextIO | Iterable[str],
        chunk_size: int = 1000,
        counter: QueryCounter | None = None,
    ) -> dict:
        if isinstance(stream_or_path, (str, Path)):
            lines = Path(stream_or_path).read_text(encoding="utf-8").splitlines()
        else:
            lines = list(stream_or_path)

        records = [json.loads(line) for line in lines if line.strip()]
        conn = connect_db(self.db_path, counter=counter)
        ingested = 0
        commits = 0
        try:
            for rec in records:
                if rec.get("source_currency") not in SUPPORTED_CURRENCIES or int(rec.get("amount_minor", 0)) <= 0:
                    raise ValueError("Invalid record")
                conn.execute("BEGIN")
                conn.execute(
                    "INSERT OR REPLACE INTO batches(batch_id, priority, submitted_ts, status) VALUES (?, ?, ?, 'QUEUED')",
                    (rec["batch_id"], rec.get("priority", "T1_BATCH"), int(rec.get("trade_ts", 0))),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO trades(trade_id, batch_id, merchant_id, source_currency, amount_minor, trade_ts, status, priority) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)",
                    (
                        rec["trade_id"],
                        rec["batch_id"],
                        rec["merchant_id"],
                        rec["source_currency"],
                        int(rec["amount_minor"]),
                        int(rec["trade_ts"]),
                        rec.get("priority", "T1_BATCH"),
                    ),
                )
                conn.execute("COMMIT")
                ingested += 1
                commits += 1
            return {
                "ingested": ingested,
                "updated": 0,
                "skipped_settled": 0,
                "failed_chunks": 0,
                "commits": commits,
            }
        finally:
            conn.close()
