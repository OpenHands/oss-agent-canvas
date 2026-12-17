#!/bin/bash
set -euo pipefail
SDK_VERSION=$(curl -fsS "${AUTOMATION_API_URL}/sdk-version" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
venv="$(dirname "${AUTOMATION_CONFIG_PATH:?}")/.venv"
uv venv "$venv" --python 'cpython>=3.12,<3.14' --quiet --allow-existing
uv pip install --python "$venv/bin/python" --quiet \
  "openhands-sdk==${SDK_VERSION}" "openhands-tools==${SDK_VERSION}"
