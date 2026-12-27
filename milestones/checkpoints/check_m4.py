#!/usr/bin/env python3
from __future__ import annotations
import os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP_DIR = Path(os.environ.get("HARBOR_APP_DIR", "/app"))
sys.path.insert(0, str(APP_DIR))

from clearingscale.cache import BoundedSnapshotCache

clk = [10.0]
c = BoundedSnapshotCache(max_entries=3, max_bytes=260, ttl_sec=5.0, clock=lambda: clk[0])
c.put("a", "1" * 50)
c.put("b", "2" * 50)
c.put("c", "3" * 50)
assert c.get("a") == "1" * 50
c.put("d", "4" * 50)
assert c.get("b") is None and c.get("a") == "1" * 50
clk[0] = 15.0
assert c.get("a") is None

calls = {"n": 0}
lck = threading.Lock()
bar = threading.Barrier(8)
c2 = BoundedSnapshotCache(max_entries=8, max_bytes=4096, ttl_sec=10.0)
def load():
    with lck:
        calls["n"] += 1
    time.sleep(0.03)
    return {"ok": 1}

with ThreadPoolExecutor(max_workers=8) as ex:
    out = list(ex.map(lambda _: (bar.wait(), c2.get_or_load("k", load))[1], range(8)))
assert calls["n"] == 1 and all(x == {"ok": 1} for x in out)
print("M4 PASS")
