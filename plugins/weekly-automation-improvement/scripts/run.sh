#!/bin/bash
set -euo pipefail
exec "$(dirname "${AUTOMATION_CONFIG_PATH:?}")/.venv/bin/python" "$(dirname "$0")/triage_workflow.py" "$@"
