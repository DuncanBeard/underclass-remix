#!/usr/bin/env bash
# Smoke-test the remix image against a real Docker daemon.
#
#   nix build .#dockerImage && docker load < result
#   bash tests/container-smoke.sh ghcr.io/duncanbeard/underclass-remix:<tag>
#
# Needs docker and curl. Set SMOKE_EGRESS=0 to skip the outbound-HTTPS check (it starts a GitHub
# device flow to prove the CA bundle works; nothing is authorized or stored).
set -euo pipefail
export MSYS_NO_PATHCONV=1 # keep Git Bash on Windows from rewriting /data

image="${1:?usage: container-smoke.sh <image:tag>}"
port="${SMOKE_PORT:-18081}"
run="remix-smoke-$$"
volume="$run-data"
base="http://127.0.0.1:$port"

cleanup() {
  docker rm -f "$run-1" "$run-2" >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  echo "FAIL: $*" >&2
  for c in "$run-1" "$run-2"; do
    docker logs "$c" 2>&1 | tail -n 20 | sed "s/^/[$c] /" >&2 || true
  done
  exit 1
}
ok() { echo "ok: $*"; }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

wait_ready() {
  for _ in $(seq 1 60); do
    [ "$(status "$base/")" = 200 ] && return 0
    sleep 0.5
  done
  fail "$1 did not serve $base/ within 30s"
}

minted_proxy_key() {
  docker exec "$1" underclass connect --dry-run 2>/dev/null |
    grep -o '"apiKey": *"[^"]*"' | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/'
}

echo "== first start: no secrets supplied, keys are minted into the /data volume"
docker volume create "$volume" >/dev/null
docker run -d --name "$run-1" -p "127.0.0.1:$port:8080" -v "$volume:/data" "$image" >/dev/null
wait_ready "$run-1"

[ "$(docker top "$run-1" -o pid,uid | awk 'NR > 1 { print $2 }' | sort -u)" = 65532 ] ||
  fail "server is not running as uid 65532"
ok "runs as uid 65532"
curl -sf "$base/" | grep -qi underclass || fail "web ui is not served"
[ "$(status "$base/v1/models")" = 401 ] || fail "/v1/models accepted a request without the proxy key"
[ "$(status "$base/admin/api/state")" = 401 ] || fail "admin api accepted a request without the UI token"
ok "web ui served; /v1 and admin require credentials"

key="$(minted_proxy_key "$run-1")"
[ -n "$key" ] || fail "no proxy key was minted"
[ "$(status -H "Authorization: Bearer $key" "$base/v1/models")" = 200 ] ||
  fail "/v1/models rejected the minted proxy key"
ok "proxy key minted into the volume and accepted"

echo "== System One routes are present (stock underclass answers 404)"
for route in /v1/systemone /systemone; do
  [ "$(status -X POST "$base$route")" = 401 ] || fail "$route without the proxy key is not 401"
  code=$(status -X POST -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
    -d '{"model":"microsoft-decision-1","state":{},"questions":{}}' "$base$route")
  [ "$code" = 503 ] || fail "$route with the proxy key and an empty pool answered $code, not 503"
done
ok "/v1/systemone and /systemone: 401 without the key, 503 with an empty pool"

docker exec "$run-1" underclass stats --since 1h >/dev/null ||
  fail "docker exec underclass stats could not reach the server"
ok "docker exec underclass stats reaches the server"
if docker logs "$run-1" 2>&1 | grep -qF "$key"; then fail "container logs expose the proxy key"; fi

echo "== second start: same volume, UI token supplied at runtime"
docker rm -f "$run-1" >/dev/null
docker run -d --name "$run-2" -p "127.0.0.1:$port:8080" -v "$volume:/data" \
  -e UNDERCLASS_UI_TOKEN=smoke-ui-token "$image" >/dev/null
wait_ready "$run-2"
[ "$(minted_proxy_key "$run-2")" = "$key" ] || fail "the minted proxy key did not survive a new container"
curl -sf -H 'Authorization: Bearer smoke-ui-token' "$base/admin/api/state" | grep -q accounts ||
  fail "admin api rejected the runtime UI token"
if docker logs "$run-2" 2>&1 | grep -qF smoke-ui-token; then fail "container logs expose the UI token"; fi
ok "state persists in the volume; runtime UI token accepted and not logged"

if [ "${SMOKE_EGRESS:-1}" != 0 ]; then
  echo "== outbound HTTPS verifies upstream certificates"
  curl -sf -X POST -H 'Authorization: Bearer smoke-ui-token' -H 'Content-Type: application/json' \
    -d '{"backend":"copilot"}' "$base/admin/api/flows" | grep -q user_code ||
    fail "could not start a GitHub device flow (CA bundle or egress problem)"
  ok "GitHub device flow starts over verified HTTPS"
fi

echo "container smoke test passed"
