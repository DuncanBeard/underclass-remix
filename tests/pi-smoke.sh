#!/usr/bin/env bash
# Smoke-test live underclass models through pi and the pi-underclass extension.
#
#   bash tests/pi-smoke.sh [model ...]
#   MSYS_NO_PATHCONV=1 wsl -d Ubuntu -e bash -lc \
#     'cd /mnt/e/Repos/underclass-remix && bash tests/pi-smoke.sh'
#
# Needs pi, python3, and a running underclass server with live accounts and pi login.
# Set PI_SMOKE_EXTENSION=/path/to/underclass.ts to test a local extension file.
set -euo pipefail

ok() { echo "ok: $*"; }
fail() { echo "FAIL: $*" >&2; return 1; }

if [ "$#" -eq 0 ]; then set -- auto mai-code-2-flash claude-haiku-4.5; fi
command -v pi >/dev/null || fail "pi is not on PATH"
command -v python3 >/dev/null || fail "python3 is not on PATH"
agent_dir="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"

extension_args=()
if [ -n "${PI_SMOKE_EXTENSION:-}" ]; then
  [ -f "$PI_SMOKE_EXTENSION" ] || fail "extension file not found: $PI_SMOKE_EXTENSION"
  extension_args=(--no-extensions -e "$PI_SMOKE_EXTENSION")
  echo "== pi-underclass local extension: $PI_SMOKE_EXTENSION"
else
  checkout="$agent_dir/git/github.com/DuncanBeard/pi-underclass"
  commit=$(git -C "$checkout" rev-parse --short HEAD) || fail "cannot identify the installed pi-underclass"
  echo "== pi-underclass installed commit: $commit"
  if remote=$(GIT_TERMINAL_PROMPT=0 timeout -k 2s 10s git -C "$checkout" ls-remote --exit-code origin refs/heads/main </dev/null 2>/dev/null); then
    [[ "${remote%%$'\t'*}" == "$commit"* ]] ||
      echo "warning: installed pi-underclass differs from remote main (${remote:0:7})" >&2
  else
    echo "warning: could not check pi-underclass remote main" >&2
  fi
fi

run_pi() {
  # Project-local packages can interfere with the installed client.
  timeout -k 5s 60s pi --no-approve --no-session "${extension_args[@]}" "$@" </dev/null
}

catalog_stamp() {
  python3 - "$agent_dir/models-store.json" <<'PY'
import json
import sys

try:
    with open(sys.argv[1]) as store:
        print(json.load(store)["underclass"]["checkedAt"])
except (FileNotFoundError, KeyError):
    pass
PY
}

before=$(catalog_stamp) || fail "cannot read pi's model store"
# A no-prompt session triggers the extension refresh without spending quota.
# A built-in startup model lets it run even with an empty underclass cache.
run_pi --model openai/gpt-4.1 -p >/dev/null || fail "pi catalog warm-up failed"
after=$(catalog_stamp) || fail "cannot read pi's model store"
[[ -n "$after" && "$after" != "$before" ]] || fail "pi did not refresh the underclass catalog"
ok "refreshed pi's underclass catalog"

result=0
for model in "$@"; do
  if output=$(run_pi --model "underclass/$model" -p "Reply with exactly: OK"); then
    if grep -qw 'OK' <<< "$output"; then
      ok "underclass/$model replied OK"
    else
      fail "underclass/$model did not reply OK" || result=1
    fi
  else
    fail "underclass/$model: pi exited $?" || result=1
  fi
done
exit "$result"
