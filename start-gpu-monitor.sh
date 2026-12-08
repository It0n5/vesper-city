#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo 'Python 3.9 or newer is required. Install Python, then run this launcher again.' >&2
  exit 1
fi
exec python3 ./vesper_gpu.py --open "$@"
