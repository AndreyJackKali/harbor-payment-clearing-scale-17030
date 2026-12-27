#!/usr/bin/env python3
"""Reusable Harbor v1.0 Mutation Testing Engine.

Manifest format (mutants.json):
[
  {
    "id": "MUT-01",
    "milestone": "M1",
    "file": "app/pkg/module.py",
    "target": "exact original snippet",
    "replacement": "mutated snippet",
    "description": "What fault this mutant injects"
  }
]
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


def run_cmd(cmd: str, cwd: Path, extra_env: dict[str, str] | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(cmd, shell=True, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def extract_first_failure(output: str) -> str:
    for line in output.splitlines():
        s = line.strip()
        if s.startswith("FAILED ") or s.startswith("ERROR ") or "AssertionError" in s:
            return s[:180]
    lines = [l.strip() for l in output.splitlines() if l.strip()]
    return lines[-1][:180] if lines else ""


def run_mutations(
    solved_dir: Path,
    mutants_path: Path,
    test_cmd: str,
    pythonpath: str | None = None,
    min_kill_rate: float = 0.95,
    timeout: int = 120,
) -> dict:
    mutants = json.loads(mutants_path.read_text(encoding="utf-8"))
    if not isinstance(mutants, list) or not mutants:
        raise ValueError("mutants.json must be a non-empty list")

    extra_env = {"PYTHONPATH": pythonpath} if pythonpath else {}

    # Baseline check: tests MUST pass on unmutated solved_dir
    base_res = run_cmd(test_cmd, solved_dir, extra_env=extra_env, timeout=timeout)
    if base_res.returncode != 0:
        raise RuntimeError(
            f"Baseline oracle test failed (rc={base_res.returncode}):\n{base_res.stdout[-1000:]}\n{base_res.stderr[-1000:]}"
        )

    results: list[dict] = []
    killed = 0
    invalid = 0

    for m in mutants:
        mid = m["id"]
        rel_file = m["file"]
        target = m["target"]
        replacement = m["replacement"]
        t0 = time.monotonic()

        with tempfile.TemporaryDirectory(prefix=f"mut_{mid}_") as td:
            work = Path(td) / "work"
            shutil.copytree(solved_dir, work, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
            fpath = work / rel_file
            if not fpath.is_file():
                invalid += 1
                results.append(
                    {
                        "id": mid,
                        "milestone": m.get("milestone", ""),
                        "file": rel_file,
                        "description": m.get("description", ""),
                        "status": "INVALID",
                        "reason": f"File not found: {rel_file}",
                        "elapsed_sec": round(time.monotonic() - t0, 3),
                    }
                )
                continue

            src = fpath.read_text(encoding="utf-8")
            count = src.count(target)
            if count != 1 or target == replacement:
                invalid += 1
                results.append(
                    {
                        "id": mid,
                        "milestone": m.get("milestone", ""),
                        "file": rel_file,
                        "description": m.get("description", ""),
                        "status": "INVALID",
                        "reason": f"Expected unique target match (found {count})",
                        "elapsed_sec": round(time.monotonic() - t0, 3),
                    }
                )
                continue

            fpath.write_text(src.replace(target, replacement, 1), encoding="utf-8")
            # Rebase PYTHONPATH if pointing inside solved_dir
            mut_env = {}
            if pythonpath:
                mut_env["PYTHONPATH"] = pythonpath.replace(str(solved_dir), str(work))
            proc = run_cmd(test_cmd, work, extra_env=mut_env, timeout=timeout)
            elapsed = round(time.monotonic() - t0, 3)

            if proc.returncode != 0:
                killed += 1
                status = "KILLED"
                trigger = extract_first_failure(proc.stdout + "\n" + proc.stderr)
            else:
                status = "SURVIVED"
                trigger = ""

            results.append(
                {
                    "id": mid,
                    "milestone": m.get("milestone", ""),
                    "file": rel_file,
                    "description": m.get("description", ""),
                    "status": status,
                    "exit_code": proc.returncode,
                    "trigger": trigger,
                    "elapsed_sec": elapsed,
                }
            )

    total = len(mutants)
    kill_rate = killed / total if total else 0.0
    overall_pass = invalid == 0 and kill_rate >= min_kill_rate
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "test_cmd": test_cmd,
        "total_mutants": total,
        "killed": killed,
        "survived": total - killed - invalid,
        "invalid": invalid,
        "kill_rate": round(kill_rate, 4),
        "min_kill_rate": min_kill_rate,
        "overall_pass": overall_pass,
        "results": results,
    }


def write_reports(report: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "mutation_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Mutation Testing Report",
        "",
        f"- **Generated (UTC):** `{report['generated_at']}`",
        f"- **Kill Rate:** `{report['killed']}/{report['total_mutants']}` (`{report['kill_rate']*100:.1f}%`, threshold `{report['min_kill_rate']*100:.0f}%`)",
        f"- **Invalid Mutants:** `{report['invalid']}` | **Overall:** `{'PASS' if report['overall_pass'] else 'FAIL'}`",
        "",
        "| ID | Milestone | File | Description | Status | Trigger |",
        "|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        trig = r.get("trigger") or r.get("reason") or ""
        lines.append(
            f"| `{r['id']}` | `{r['milestone']}` | `{r['file']}` | {r['description']} | `{r['status']}` | `{trig[:90]}` |"
        )
    (out_dir / "mutation_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor v1.0 Mutation Testing Runner")
    ap.add_argument("--solved-dir", required=True, help="Directory containing solved app + tests")
    ap.add_argument("--mutants", required=True, help="Path to mutants.json manifest")
    ap.add_argument("--test-cmd", required=True, help="Shell test command to execute per mutant")
    ap.add_argument("--pythonpath", default=None, help="Optional PYTHONPATH (auto-rebased into temp copy)")
    ap.add_argument("--output-dir", required=True, help="Directory to write mutation_report.{json,md}")
    ap.add_argument("--min-kill-rate", type=float, default=0.95, help="Minimum required kill rate (default: 0.95)")
    ap.add_argument("--timeout", type=int, default=120, help="Per-mutant timeout in seconds")
    args = ap.parse_args()

    report = run_mutations(
        solved_dir=Path(args.solved_dir).resolve(),
        mutants_path=Path(args.mutants).resolve(),
        test_cmd=args.test_cmd,
        pythonpath=args.pythonpath,
        min_kill_rate=args.min_kill_rate,
        timeout=args.timeout,
    )
    write_reports(report, Path(args.output_dir).resolve())
    print(
        f"Mutation tests: {report['killed']}/{report['total_mutants']} KILLED "
        f"({report['kill_rate']*100:.1f}%, invalid={report['invalid']}, pass={report['overall_pass']})"
    )
    return 0 if report["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
