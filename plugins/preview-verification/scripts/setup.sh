#!/usr/bin/env bash
# Install Playwright + a headless Chromium for the preview smoke automation.
# Runs once per sandbox before main.py. Designed to tolerate sandboxes that
# cannot install OS packages (no root / no apt) by retrying without --with-deps.
set -euo pipefail

# Install into the interpreter that runs the entrypoint; `uv pip install`
# fails in sandboxes without an active venv.
python3 -m pip install --quiet --no-warn-script-location playwright

# Prefer a system browser if one is already present (the agent server image
# often ships Chromium for its own browser tool). Only download when missing.
if command -v chromium >/dev/null 2>&1; then
  echo "setup: system chromium found, skipping browser download"
elif command -v chromium-browser >/dev/null 2>&1; then
  echo "setup: system chromium-browser found, skipping browser download"
elif command -v google-chrome >/dev/null 2>&1; then
  echo "setup: system google-chrome found, skipping browser download"
else
  echo "setup: installing playwright chromium browser"
  # --with-deps needs root/apt; try it, then retry without it for sandboxes
  # that cannot install OS packages.
  if ! python3 -m playwright install --with-deps chromium; then
    echo "setup: --with-deps failed (likely no root); retrying browser-only"
    python3 -m playwright install chromium
  fi
fi
