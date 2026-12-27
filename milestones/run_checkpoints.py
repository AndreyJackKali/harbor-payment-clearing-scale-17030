#!/usr/bin/env python3
"""Reusable Harbor v1.0 Milestone DAG Validator & Checkpoint Runner.

Reads milestones/milestones.json, validates the dependency DAG (no missing refs,
no cycles via Kahn's algorithm), executes each milestone's checkpoint script in
topological order, records ISO timestamps and duration, and writes
audit/checkpoints_oracle_output.json.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path


def validate_and_toposort(milestones: list[dict]) -> list[dict]:
    by_id = {}
    for m in milestones:
        mid = m["id"]
        if mid in by_id:
            raise ValueError(f"Duplicate milestone id: {mid}")
        by_id[mid] = m

    indeg = {mid: 0 for mid in by_id}
    adj: dict[str, list[str]] = {mid: [] for mid in by_id}
    for m in milestones:
        mid = m["id"]
        for dep in m.get("depends_on", []):
            if dep not in by_id:
                raise ValueError(f"Milestone {mid} depends on unknown id {dep}")
            adj[dep].append(mid)
            indeg[mid] += 1

    q = deque([mid for mid, deg in indeg.items() if deg == 0])
    order: list[dict] = []
    while q:
        cur = q.popleft()
        order.append(by_id[cur])
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)

    if len(order) != len(by_id):
        raise ValueError("Cycle detected in milestone dependency graph")
    return order


def run_checkpoints(repo_root: Path, app_dir: Path | None = None, output_path: Path | None = None) -> dict:
    ms_file = repo_root / "milestones" / "milestones.json"
    raw = json.loads(ms_file.read_text(encoding="utf-8"))
    milestones = raw["milestones"] if isinstance(raw, dict) else raw
    ordered = validate_and_toposort(milestones)

    env = os.environ.copy()
    if app_dir:
        env["PYTHONPATH"] = f"{app_dir}:{env.get('PYTHONPATH', '')}".rstrip(":")
        env["HARBOR_APP_DIR"] = str(app_dir)

    results: list[dict] = []
    passed = 0
    for m in ordered:
        mid = m["id"]
        ckpt_rel = m.get("checkpoint", f"milestones/checkpoints/check_{mid.lower()}.py")
        ckpt_path = repo_root / ckpt_rel
        started = datetime.now(timezone.utc).isoformat()
        t0 = time.monotonic()

        if not ckpt_path.is_file():
            results.append(
                {
                    "id": mid,
                    "name": m.get("name", ""),
                    "depends_on": m.get("depends_on", []),
                    "checkpoint": ckpt_rel,
                    "started_at": started,
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_sec": 0.0,
                    "passed": False,
                    "exit_code": -1,
                    "stderr": f"Missing checkpoint script: {ckpt_rel}",
                }
            )
            continue

        proc = subprocess.run(
            [sys.executable, str(ckpt_path)],
            cwd=app_dir or repo_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        ok = proc.returncode == 0
        if ok:
            passed += 1
        results.append(
            {
                "id": mid,
                "name": m.get("name", ""),
                "depends_on": m.get("depends_on", []),
                "checkpoint": ckpt_rel,
                "started_at": started,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "elapsed_sec": round(time.monotonic() - t0, 3),
                "passed": ok,
                "exit_code": proc.returncode,
                "stdout": proc.stdout.strip()[-1000:],
                "stderr": proc.stderr.strip()[-1000:],
            }
        )

    report = {
        "ran_at": datetime.now(timezone.utc).isoformat(),
        "dag_valid": True,
        "topological_order": [m["id"] for m in ordered],
        "passed": passed,
        "total": len(ordered),
        "overall_pass": passed == len(ordered),
        "results": results,
    }
    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor v1.0 Milestone DAG & Checkpoint Runner")
    ap.add_argument("--repo", required=True, help="Path to Harbor task repository")
    ap.add_argument("--app-dir", default=None, help="Solved application directory to add to PYTHONPATH")
    ap.add_argument("--output", default=None, help="Output JSON path (default: <repo>/audit/checkpoints_oracle_output.json)")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    app_dir = Path(args.app_dir).resolve() if args.app_dir else None
    out_path = Path(args.output).resolve() if args.output else (repo / "audit" / "checkpoints_oracle_output.json")

    report = run_checkpoints(repo, app_dir=app_dir, output_path=out_path)
    print(f"Checkpoints: {report['passed']}/{report['total']} PASS (order={report['topological_order']})")
    return 0 if report["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
