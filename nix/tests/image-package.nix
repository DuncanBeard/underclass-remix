# The published image must run the patched package: its entrypoint, `/bin/underclass`, and
# `/bin/utop` resolve to `pkgs.underclass`, and no layer ships the stock upstream build.
{ pkgs, image }:
let
  patched = pkgs.underclass;
  # Compared as text only, so the stock build is never built for this check.
  stock = builtins.unsafeDiscardStringContext pkgs.underclass-unpatched.outPath;
in
pkgs.runCommand "underclass-remix-image-package" { nativeBuildInputs = [ pkgs.jq ]; } ''
  fail() { echo "image-package: $*" >&2; exit 1; }
  mkdir image root
  tar -xzf ${image} -C image
  config="image/$(jq -r '.[0].Config' image/manifest.json)"
  entrypoint=$(jq -r '.config.Entrypoint[0]' "$config")
  [ "$entrypoint" = "${patched}/bin/underclass" ] || fail "entrypoint is $entrypoint, not the patched package"
  [ "$(jq -r '.config.User' "$config")" = 65532:65532 ] || fail "image does not run as 65532:65532"
  for layer in $(jq -r '.[0].Layers[]' image/manifest.json); do
    tar -xf "image/$layer" -C root
    if tar -tf "image/$layer" | grep -qF "${baseNameOf stock}"; then
      fail "image ships the stock upstream build"
    fi
  done
  [ "$(readlink root/bin/underclass)" = "${patched}/bin/underclass" ] || fail "/bin/underclass is not the patched package"
  [ "$(readlink root/bin/utop)" = "${patched}/bin/utop" ] || fail "/bin/utop is not the patched package"
  touch $out
''
