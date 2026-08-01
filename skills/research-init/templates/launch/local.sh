#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec pixi run python scripts/train.py "$@"
