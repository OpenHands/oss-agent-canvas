#!/usr/bin/env bash
# Install the OpenHands SDK for automation_main.py into an isolated .venv,
# pinned to the version the automation service reports (as its presets do).
set -euo pipefail

SDK_VERSION=$(curl -sf "${AUTOMATION_API_URL}/sdk-version" \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['version'])")

uv venv .venv --python 'cpython>=3.12,<3.14' --quiet
uv pip install --python .venv/bin/python --quiet \
  "openhands-sdk==${SDK_VERSION}" \
  "openhands-tools==${SDK_VERSION}" \
  "openhands-workspace==${SDK_VERSION}"
