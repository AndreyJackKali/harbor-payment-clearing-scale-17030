#!/usr/bin/env python3
from __future__ import annotations
import json, os, subprocess, sys, tempfile
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
sys.path.insert(0, str(APP_DIR))

from clearingscale.admission import BatchSubmission, PriorityAdmissionController
from data.seed_data import seed_clearing_database

ctrl = PriorityAdmissionController(window_capacity_trades=1000, urgent_reserve_ratio=0.30)
adm, shed = ctrl.plan_window([
    BatchSubmission("S1", "T1_BATCH", 700, 10),
    BatchSubmission("S2", "T1_BATCH", 100, 11),
    BatchSubmission("U1", "RTGS_URGENT", 200, 12),
])
assert [x.batch_id for x in adm] == ["U1", "S1"] and [x.batch_id for x in shed] == ["S2"]

with tempfile.TemporaryDirectory() as td:
    db = Path(td) / "ckpt_m6.db"
    seed_clearing_database(db, num_merchants=10, num_trades=50, fx_ticks_per_pair=20)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(APP_DIR)
    p = subprocess.run([sys.executable, "-m", "clearingscale.cli", "capacity-report", "--db", str(db)], cwd=str(APP_DIR), env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    rep = json.loads(p.stdout.strip())
    assert rep["conservation_ok"] is True and rep["journal_mode"] == "wal"
print("M6 PASS")
