#!/usr/bin/env bash
# Stable broad-validation entry point.
#
# This is the repository broad gate:
#
#   bash scripts/check_harness.sh
#
# It performs no mutation and no network access. It does not replace
# task-specific focused validation or task-specific `git diff --check`.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/.." && pwd)"
cd "${repo_root}"

echo "[check_harness] stage 1/2: python3 scripts/validate_harness.py"
python3 scripts/validate_harness.py

echo "[check_harness] stage 2/2: python3 -m unittest discover -s tests -p 'test_*.py'"
python3 -m unittest discover -s tests -p 'test_*.py'

echo "[check_harness] all stages passed"
