#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

./scripts/validate-config.py config.yaml
python3 scripts/test-suite.py
./scripts/test-daily.sh
echo "ALL TESTS PASSED"
