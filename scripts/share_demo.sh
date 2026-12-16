#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if (($# > 1)) || { (($# == 1)) && [[ "$1" != "--rotate-password" ]]; }; then
  printf 'Usage: bash scripts/share_demo.sh [--rotate-password]\n' >&2
  exit 2
fi

if systemctl --user is-active --quiet cook-tonight-gateway.service 2>/dev/null; then
  if [[ "${1:-}" == "--rotate-password" ]]; then
    rm -f .tools/share-password .tools/share-signing-key
    systemctl --user restart cook-tonight-gateway.service
    for _ in {1..30}; do
      [[ -s .tools/share-password ]] && break
      sleep 0.2
    done
  fi
  printf 'The managed demo is already running.\n'
  if [[ -s .tools/current-share-url ]]; then
    printf 'Share link: %s\n' "$(cat .tools/current-share-url)"
  else
    printf 'Tunnel is starting. Check .tools/current-share-url shortly.\n'
  fi
  printf 'Shared password: %s\n' "$(cat .tools/share-password)"
  exit 0
fi

if ! curl --silent --fail --max-time 5 http://127.0.0.1:7860/api/health >/dev/null; then
  printf 'The cooking app is not responding on 127.0.0.1:7860. Start it first.\n' >&2
  exit 1
fi

cloudflared_bin=".tools/cloudflared"
if [[ ! -x "$cloudflared_bin" ]]; then
  cloudflared_bin="$(command -v cloudflared || true)"
fi
if [[ -z "$cloudflared_bin" ]]; then
  printf 'cloudflared is missing. See https://developers.cloudflare.com/tunnel/downloads/\n' >&2
  exit 1
fi

umask 077
mkdir -p .tools
password_file=".tools/share-password"
if [[ "${1:-}" == "--rotate-password" ]]; then
  rm -f "$password_file"
fi
if [[ ! -s "$password_file" ]]; then
  .venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(20))' > "$password_file"
fi
chmod 600 "$password_file"
share_password="$(cat "$password_file")"
share_secret="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"

COOK_SHARE_PASSWORD="$share_password" COOK_SHARE_SECRET="$share_secret" COOK_JOB_DB=".runtime/share-jobs.sqlite3" \
  .venv/bin/uvicorn app.share:create_share_app --factory --host 127.0.0.1 --port 7861 \
  > .tools/share-proxy.log 2>&1 &
proxy_pid=$!
cleanup() {
  kill "$proxy_pid" 2>/dev/null || true
  wait "$proxy_pid" 2>/dev/null || true
}
trap cleanup EXIT

proxy_ready=false
for _ in {1..30}; do
  if curl --silent --fail --max-time 2 http://127.0.0.1:7861/_share/login >/dev/null; then
    proxy_ready=true
    break
  fi
  if ! kill -0 "$proxy_pid" 2>/dev/null; then
    break
  fi
  sleep 0.2
done
if [[ "$proxy_ready" != true ]]; then
  printf 'The password gateway could not start:\n' >&2
  cat .tools/share-proxy.log >&2
  exit 1
fi

printf '\nShared password: %s\n' "$share_password"
printf 'Starting a temporary HTTPS demo. Share the password separately from the link. Stop with Ctrl+C.\n\n'
"$cloudflared_bin" tunnel --no-autoupdate --url http://127.0.0.1:7861
