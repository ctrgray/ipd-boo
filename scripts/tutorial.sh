#!/usr/bin/env bash
set -euo pipefail
skill_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec python -B "$skill_dir/terminal/debugger.py" --demo --start-at DEBUG_START \
  --project-context "$skill_dir/terminal/demo_context.md" "$@"
