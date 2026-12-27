#!/usr/bin/env bash
# Verifier entry point. The reward is derived strictly from the pytest exit code.
set -uo pipefail

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export HARBOR_APP_DIR="${HARBOR_APP_DIR:-/app}"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt

cd "${TESTS_DIR}"
python -I -B -m pytest -q --tb=line -p no:cacheprovider --rootdir "${TESTS_DIR}" \
  test_legacy_correctness.py test_outputs.py
status=$?

if [ "${status}" -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
exit "${status}"
