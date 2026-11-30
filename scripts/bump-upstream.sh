#!/usr/bin/env bash
# Re-pin upstream underclass and reset the patch revision.
#
#   scripts/bump-upstream.sh         # latest ghuntley/underclass main
#   scripts/bump-upstream.sh <rev>   # a specific upstream commit
#
# Updates flake.lock (nixpkgs follows upstream's) and resets nix/publish.json `revision` to 1 when
# the upstream commit changes. It does not touch the patches: if upstream moved code, the build
# fails at the patch step and scripts/refresh-patches.sh is how a human fixes it.
#
# Writes `changed`, `from`, `to` to $GITHUB_OUTPUT when run in Actions.
set -euo pipefail
cd "$(dirname "$0")/.."

out() { [ -n "${GITHUB_OUTPUT:-}" ] && echo "$1=$2" >> "$GITHUB_OUTPUT"; return 0; }
locked() { jq -r .nodes.underclass.locked.rev flake.lock; }

from=$(locked)
if [ -n "${1:-}" ]; then
  nix flake lock --accept-flake-config --override-input underclass "github:ghuntley/underclass/$1"
else
  nix flake update --accept-flake-config underclass
fi
to=$(locked)
out from "${from:0:7}"
out to "${to:0:7}"

if [ "$from" = "$to" ]; then
  echo "up to date: ghuntley/underclass@${to:0:7}"
  out changed false
  exit 0
fi
jq '.revision = 1' nix/publish.json > nix/publish.json.new && mv nix/publish.json.new nix/publish.json
echo "bumped ghuntley/underclass ${from:0:7} -> ${to:0:7}"
out changed true
