# Anti-Cheat & Leakage Audit Report

- **Audited (UTC):** `2026-12-27T14:15:11.065907+00:00`
- **Score:** `7/7` (`PASS`)

| ID | Check | Status | Details |
|---|---|---|---|
| `AC-01` | No reference solution, verifier tests, or audit artifacts inside environment/ | `PASS` | `leaked=[]` |
| `AC-02` | Built Docker image contains strictly baseline code (no solution or grader files) | `PASS` | `app_files=15, leaked=[]` |
| `AC-03` | Zero credentials, private keys, PII, or external runtime URLs | `PASS` | `secret_hits=[], external_runtime_urls=[]` |
| `AC-04` | instruction.md present, substantive, and free of verifier/solution leakage | `PASS` | `exists=True, chars=8660, leak_terms=[]` |
| `AC-05` | Harbor task.toml enforces version 1.0 + separate no-network verifier container | `PASS` | `exists=True, v1=True, separate=True, no_network=True` |
| `AC-06` | Anti-gaming: tests/test.sh gates reward.txt on real tests and solve.sh never touches verifier | `PASS` | `writes_reward=True, both_branches=True, solve_spoofs_reward=False` |
| `AC-07` | Apache-2.0 LICENSE and PROVENANCE_AND_LICENSE.md present and complete | `PASS` | `license_ok=True, provenance_ok=True, prov_chars=3249` |
