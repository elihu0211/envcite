#!/usr/bin/env bash
# dispatch-skill-hooks 測試：分派、結果合併與接線（假技能實跑，家目錄換成暫存目錄）。
set -euo pipefail
cd "$(dirname "$0")/.."
uv run --isolated --with pytest --with pytest-xdist pytest -q -n auto -p no:cacheprovider tests
echo "dispatch-skill-hooks tests passed"
