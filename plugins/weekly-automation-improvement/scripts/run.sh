#!/bin/bash
set -euo pipefail
exec "$(dirname "${AUTOMATION_CONFIG_PATH:?}")/.venv/bin/python" "$(dirname "$0")/discovery_workflow.py" "$@"
