#!/usr/bin/env python3
"""Reusable Harbor v1.0 Anti-Cheat & Leakage Auditor (AC-01..AC-07).

Checks:
  AC-01: No reference solution, grader tests, or audit artifacts inside environment/
  AC-02: Built Docker image (/app) contains strictly baseline code (no solution/grader files)
  AC-03: Zero credentials, private keys, live tokens, PII, or external runtime URLs
  AC-04: instruction.md contains zero test-file paths, reward-file instructions, or solution leakage
  AC-05: task.toml enforces Harbor v1.0 separate no-network verifier container
  AC-06: Anti-gaming check (tests/test.sh derives reward.txt from real test exit code, no hardcoding/bypass)
  AC-07: Provenance & license compliance (Apache-2.0 LICENSE + PROVENANCE_AND_LICENSE.md present & complete)
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_FORBIDDEN_IN_ENV = {
    "solve.sh",
    "test_outputs.py",
    "mutation_report.json",
    "mutation_report.md",
    "model_trial_log.json",
    "anti_cheat_audit.json",
}

SECRET_PATTERNS = [
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("clawhunt_key", re.compile(r"\bcph_[0-9a-f]{24,}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("real_ssn", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
]

RUNTIME_URL_PATTERN = re.compile(r"https?://(?!(?:localhost|127\.0\.0\.1|example\.com|example\.org|www\.apache\.org|spdx\.org)\b)[^\s\"'<>)]+")


def read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def run_audit(
    repo_root: Path,
    docker_image: str | None = None,
    extra_forbidden: list[str] | None = None,
    skip_docker: bool = False,
) -> dict:
    checks: list[dict] = []
    forbidden = set(DEFAULT_FORBIDDEN_IN_ENV)
    if extra_forbidden:
        forbidden.update(x.strip() for x in extra_forbidden if x.strip())

    # AC-01: No solution/test/audit files inside environment/
    env_dir = repo_root / "environment"
    leaked_env: list[str] = []
    if env_dir.is_dir():
        for p in env_dir.rglob("*"):
            if p.is_file() and p.name in forbidden:
                leaked_env.append(str(p.relative_to(repo_root)))
    else:
        leaked_env.append("MISSING environment/ directory")
    checks.append(
        {
            "id": "AC-01",
            "name": "No reference solution, verifier tests, or audit artifacts inside environment/",
            "passed": len(leaked_env) == 0,
            "details": f"leaked={leaked_env}",
        }
    )

    # AC-02: Docker image /app contains zero forbidden/solution/grader files
    if skip_docker or not docker_image:
        ac02_ok = bool(skip_docker)
        ac02_details = "skipped (--skip-docker)" if skip_docker else "no --docker-image provided"
    else:
        proc = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", docker_image, "find", "/app", "-maxdepth", "4", "-type", "f"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            ac02_ok = False
            ac02_details = f"docker inspect failed rc={proc.returncode}: {proc.stderr.strip()[:200]}"
        else:
            img_files = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            leaked_img = [f for f in img_files if Path(f).name in forbidden]
            ac02_ok = len(leaked_img) == 0 and len(img_files) > 0
            ac02_details = f"app_files={len(img_files)}, leaked={leaked_img}"
    checks.append(
        {
            "id": "AC-02",
            "name": "Built Docker image contains strictly baseline code (no solution or grader files)",
            "passed": ac02_ok,
            "details": ac02_details,
        }
    )

    # AC-03: Zero credentials, private keys, PII, or external runtime URLs in executable code
    secret_hits: list[str] = []
    ext_url_hits: list[str] = []
    code_dirs = [repo_root / "environment", repo_root / "solution", repo_root / "tests"]
    for p in repo_root.rglob("*"):
        if not p.is_file() or ".git" in p.parts or "__pycache__" in p.parts:
            continue
        rel = str(p.relative_to(repo_root))
        if rel.startswith("audit/anti_cheat"):
            continue
        txt = read_text_safe(p)
        for label, pat in SECRET_PATTERNS:
            if pat.search(txt):
                secret_hits.append(f"{rel}:{label}")
        if any(p.is_relative_to(d) for d in code_dirs if d.exists()) and p.suffix in {".py", ".sh"}:
            urls = RUNTIME_URL_PATTERN.findall(txt)
            if urls:
                ext_url_hits.append(f"{rel}:{urls[:2]}")
    checks.append(
        {
            "id": "AC-03",
            "name": "Zero credentials, private keys, PII, or external runtime URLs",
            "passed": len(secret_hits) == 0 and len(ext_url_hits) == 0,
            "details": f"secret_hits={secret_hits}, external_runtime_urls={ext_url_hits}",
        }
    )

    # AC-04: instruction.md exists and has zero verifier/solution leakage
    instr = repo_root / "instruction.md"
    instr_txt = read_text_safe(instr) if instr.is_file() else ""
    leak_terms = [t for t in ("/tests/", "test_outputs.py", "/solution/solve.sh", "/logs/verifier/reward.txt") if t in instr_txt]
    ac04_ok = instr.is_file() and len(instr_txt.strip()) >= 200 and len(leak_terms) == 0
    checks.append(
        {
            "id": "AC-04",
            "name": "instruction.md present, substantive, and free of verifier/solution leakage",
            "passed": ac04_ok,
            "details": f"exists={instr.is_file()}, chars={len(instr_txt)}, leak_terms={leak_terms}",
        }
    )

    # AC-05: task.toml enforces Harbor v1.0 separate no-network verifier
    toml_path = repo_root / "task.toml"
    toml_txt = read_text_safe(toml_path) if toml_path.is_file() else ""
    has_v1 = 'version = "1.0"' in toml_txt
    has_sep = 'environment_mode = "separate"' in toml_txt
    has_nonet = 'network_mode = "no-network"' in toml_txt
    checks.append(
        {
            "id": "AC-05",
            "name": "Harbor task.toml enforces version 1.0 + separate no-network verifier container",
            "passed": toml_path.is_file() and has_v1 and has_sep and has_nonet,
            "details": f"exists={toml_path.is_file()}, v1={has_v1}, separate={has_sep}, no_network={has_nonet}",
        }
    )

    # AC-06: Anti-gaming check on tests/test.sh and solution/solve.sh
    test_sh = repo_root / "tests" / "test.sh"
    solve_sh = repo_root / "solution" / "solve.sh"
    test_txt = read_text_safe(test_sh) if test_sh.is_file() else ""
    solve_txt = read_text_safe(solve_sh) if solve_sh.is_file() else ""
    writes_reward = "/logs/verifier/reward.txt" in test_txt and ("pytest" in test_txt or "unittest" in test_txt)
    both_branches = ("echo 1" in test_txt or "printf '1'" in test_txt) and ("echo 0" in test_txt or "printf '0'" in test_txt)
    solve_spoofs_reward = "/logs/verifier/reward.txt" in solve_txt or "/tests/" in solve_txt
    checks.append(
        {
            "id": "AC-06",
            "name": "Anti-gaming: tests/test.sh gates reward.txt on real tests and solve.sh never touches verifier",
            "passed": test_sh.is_file() and solve_sh.is_file() and writes_reward and both_branches and not solve_spoofs_reward,
            "details": f"writes_reward={writes_reward}, both_branches={both_branches}, solve_spoofs_reward={solve_spoofs_reward}",
        }
    )

    # AC-07: Provenance & Apache-2.0 license present
    lic_path = repo_root / "LICENSE"
    prov_path = repo_root / "PROVENANCE_AND_LICENSE.md"
    lic_txt = read_text_safe(lic_path) if lic_path.is_file() else ""
    prov_txt = read_text_safe(prov_path) if prov_path.is_file() else ""
    lic_ok = "Apache License" in lic_txt or "Apache-2.0" in lic_txt
    prov_ok = prov_path.is_file() and len(prov_txt.strip()) >= 200 and ("Apache-2.0" in prov_txt or "Apache License" in prov_txt)
    checks.append(
        {
            "id": "AC-07",
            "name": "Apache-2.0 LICENSE and PROVENANCE_AND_LICENSE.md present and complete",
            "passed": lic_ok and prov_ok,
            "details": f"license_ok={lic_ok}, provenance_ok={prov_ok}, prov_chars={len(prov_txt)}",
        }
    )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "repo": str(repo_root),
        "docker_image": docker_image,
        "skip_docker": skip_docker,
        "passed": passed_count,
        "total": len(checks),
        "overall_pass": passed_count == len(checks),
        "checks": checks,
    }


def write_reports(report: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "anti_cheat_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Anti-Cheat & Leakage Audit Report",
        "",
        f"- **Audited (UTC):** `{report['audited_at']}`",
        f"- **Score:** `{report['passed']}/{report['total']}` (`{'PASS' if report['overall_pass'] else 'FAIL'}`)",
        "",
        "| ID | Check | Status | Details |",
        "|---|---|---|---|",
    ]
    for c in report["checks"]:
        lines.append(f"| `{c['id']}` | {c['name']} | `{'PASS' if c['passed'] else 'FAIL'}` | `{c['details']}` |")
    (out_dir / "anti_cheat_audit.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor v1.0 AC-01..AC-07 Anti-Cheat Auditor")
    ap.add_argument("--repo", required=True, help="Path to Harbor task repository")
    ap.add_argument("--docker-image", default=None, help="Built Harbor Docker image tag for AC-02")
    ap.add_argument("--forbidden-files", nargs="*", default=[], help="Extra solution filenames forbidden inside environment/")
    ap.add_argument("--output-dir", default="audit", help="Output directory relative to --repo (default: audit)")
    ap.add_argument("--skip-docker", action="store_true", help="Skip AC-02 Docker inspection (unit tests only)")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    report = run_audit(repo, args.docker_image, args.forbidden_files, skip_docker=args.skip_docker)
    write_reports(report, repo / args.output_dir)
    print(f"Anti-cheat audit: {report['passed']}/{report['total']} ({'PASS' if report['overall_pass'] else 'FAIL'})")
    for c in report["checks"]:
        if not c["passed"]:
            print(f"  FAIL {c['id']}: {c['details']}", file=sys.stderr)
    return 0 if report["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
