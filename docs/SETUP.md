# Local model setup

Start with the [web app quick start](../README.md#try-it-without-a-gpu). Run the following commands from the repository root in separate terminals. All three services bind to the loopback interface.

| Service | Local URL | How to check it |
| --- | --- | --- |
| Web app | http://127.0.0.1:7860 | `GET /api/health` reports the catalog count and model connection. |
| Qwen | http://127.0.0.1:8001 | `GET /v1/models` lists the served model. |
| FLUX | http://127.0.0.1:8002 | `GET /health` reports readiness and queue length. |

The development machine used two 48 GB NVIDIA GPUs, one per model. The scripts in this release default to GPU 0 for Qwen and GPU 1 for FLUX. Set `CUDA_VISIBLE_DEVICES` separately for each process to match your hardware. With one GPU, start with Qwen alone. The full two-model workflow needs sufficient memory for both models.

## Photo recognition and recipe generation

Use a dedicated environment with vLLM and the Hugging Face CLI (`hf`). The development installation used vLLM 0.18.1. Choose a build compatible with your GPU and drivers.

```bash
python3.11 -m venv .vllm-venv
.vllm-venv/bin/python -m pip install 'vllm==0.18.1' huggingface-hub
export COOKING_MODEL_DIR="$HOME/.cache/cook-tonight/qwen"
.vllm-venv/bin/hf download Qwen/Qwen3.8-27B-FP8 --local-dir "$COOKING_MODEL_DIR"
VLLM_BIN="$PWD/.vllm-venv/bin/vllm" CUDA_VISIBLE_DEVICES=0 bash scripts/start_model.sh
```

If you already serve [Qwen3.8-27B-FP8](https://huggingface.co/Qwen/Qwen3.8-27B-FP8), skip the download and launch. Set `QWEN_API_BASE` (default `http://127.0.0.1:8001/v1`) and `QWEN_MODEL` (default `Qwen/Qwen3.8-27B-FP8`) in the web and image worker terminals before starting them. The endpoint must support multimodal chat completions. Use a trusted endpoint because it receives photos and preferences.

## Serving illustrations

Use a separate image environment with a CUDA-enabled PyTorch build. The development setup used PyTorch 2.10.0. Verify CUDA support before downloading [FLUX.2 Klein 4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B).

```bash
python3.11 -m venv .image-venv
.image-venv/bin/python -m pip install 'torch==2.10.0' -r requirements-images.txt
.image-venv/bin/python -c 'import torch; assert torch.cuda.is_available(), "CUDA unavailable"'
.image-venv/bin/python scripts/setup_images.py
CUDA_VISIBLE_DEVICES=1 bash scripts/start_images.sh
```

The downloader and worker both read `COOK_IMAGE_MODEL_DIR`, defaulting to `~/.cache/cook-tonight/flux2-klein-4b`. The image worker uses device index 0 within the visible devices. Run it in the same checkout as the web app so both processes share `.runtime/recipe-images/`. If you set `COOK_IMAGE_CACHE`, use the same absolute path for both.

## Access from another computer

For your own access, forward only the web port with `ssh -N -L 7860:127.0.0.1:7860 username@server` and open [the forwarded app](http://127.0.0.1:7860). Keep the raw app and inference ports private.

For an optional shared demo, install `cloudflared` and run `bash scripts/share_demo.sh` while the app is running. This opens an external tunnel to a password gateway on port 7861. Send the password separately. Stop the foreground tunnel with Ctrl+C. The link can change on restart. Use `bash scripts/share_demo.sh --rotate-password` to start with a new password.

The optional systemd installer starts all five services including a public tunnel and enables them on login. It expects the `cloudflared` executable at `.tools/cloudflared` and vLLM on the user service PATH or configured via `VLLM_BIN`. Avoid installing it alongside existing Cook Tonight services. The quick start does not use systemd.
