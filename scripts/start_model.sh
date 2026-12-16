#!/usr/bin/env bash
set -euo pipefail

MODEL_DIR="${COOKING_MODEL_DIR:-$HOME/.cache/cook-tonight/qwen}"
VLLM_BIN="${VLLM_BIN:-vllm}"
if ! command -v "$VLLM_BIN" >/dev/null; then
  echo "Install vLLM or set VLLM_BIN to its executable." >&2
  exit 1
fi
if [[ ! -f "$MODEL_DIR/config.json" ]]; then
  echo "Missing model in $MODEL_DIR. Download Qwen or set COOKING_MODEL_DIR." >&2
  exit 1
fi
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-0}"

exec "$VLLM_BIN" serve "$MODEL_DIR" \
  --served-model-name "${QWEN_MODEL:-Qwen/Qwen3.8-27B-FP8}" \
  --host 127.0.0.1 \
  --port 8001 \
  --tensor-parallel-size "${COOKING_TENSOR_PARALLEL_SIZE:-1}" \
  --max-model-len "${COOKING_MAX_MODEL_LEN:-8192}" \
  --gpu-memory-utilization "${COOKING_GPU_MEMORY_UTILIZATION:-0.78}" \
  --max-num-seqs "${COOKING_MAX_NUM_SEQS:-2}" \
  --reasoning-parser qwen3
