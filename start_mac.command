#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ -x ".venv/bin/python" ]; then
  exec ".venv/bin/python" -m sdi_monitor "$@"
else
  exec python3 -m sdi_monitor "$@"
fi
