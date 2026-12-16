#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-1}"
exec .image-venv/bin/python -m uvicorn app.image_worker:app --host 127.0.0.1 --port 8002
