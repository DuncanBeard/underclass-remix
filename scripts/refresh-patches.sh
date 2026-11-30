#!/usr/bin/env bash
# Re-apply the patch stack to upstream and write it back out.
#
#   scripts/refresh-patches.sh [rev]    # apply onto rev (default: the upstream rev pinned in flake.lock)
#   scripts/refresh-patches.sh --export # write .patch-work/underclass's `remix` branch back as patches
#
# Applies every third_party/underclass/*.patch with `git am -3` onto a `remix` branch in
# .patch-work/underclass (a clone of upstream), then exports that branch with `git format-patch`.
# Exported patches keep their existing file names by position; new commits get git's names.
#
# On a conflict it stops: resolve in .patch-work/underclass, `git am --continue` until the stack is
# applied, then run this script with --export. To change a patch, commit on `remix` there (amend,
# rebase -i, or a new commit) and run --export.
set -euo pipefail
cd "$(dirname "$0")/.."

work=.patch-work/underclass
dir=third_party/underclass
upstream=https://github.com/ghuntley/underclass
export_only=false
rev=""
for arg in "$@"; do
  case "$arg" in
    --export) export_only=true ;;
    *) rev=$arg ;;
  esac
done
rev=${rev:-$(jq -r .nodes.underclass.locked.rev flake.lock)}
git_am() { git -C "$work" -c user.name=remix -c user.email=remix@localhost am "$@"; }

if ! $export_only; then
  [ -d "$work/.git" ] || git clone -q "$upstream" "$work"
  git_am --abort >/dev/null 2>&1 || true
  git -C "$work" fetch -q origin
  git -C "$work" checkout -q -B remix "$rev"
  for patch in "$dir"/*.patch; do
    if ! git_am -3 -q "$PWD/$patch"; then
      echo "conflict applying $(basename "$patch") onto ${rev:0:7}." >&2
      echo "Resolve it in $work (git status), run 'git am --continue' there, then: $0 --export" >&2
      exit 1
    fi
  done
  patches=("$dir"/*.patch)
  echo "applied ${#patches[@]} patch(es) onto ${rev:0:7}"
fi

if git -C "$work" diff --name-only "$rev" remix | grep -qx Cargo.lock; then
  echo "error: the stack changes Cargo.lock; overrideAttrs reuses upstream's cargoDeps, so it cannot." >&2
  exit 1
fi

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
# Stable bytes regardless of the local git: no commit ids, no version signature.
git -C "$work" format-patch -q --zero-commit --no-signature -o "$out" "$rev..remix"
mapfile -t old < <(ls "$dir"/*.patch 2>/dev/null || true)
mapfile -t new < <(ls "$out"/*.patch)
rm -f "$dir"/*.patch
for i in "${!new[@]}"; do
  name=$(basename "${old[$i]:-${new[$i]}}")
  cp "${new[$i]}" "$dir/$name"
done
echo "exported ${#new[@]} patch(es) to $dir"
git status --short -- "$dir"
