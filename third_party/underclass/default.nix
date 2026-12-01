# Upstream underclass plus every `*.patch` in this directory, applied in name order.
#
#   0001-system-one-surface.patch  Serve Copilot's System One classifiers (microsoft-decision-1)
#                                  on /v1/systemone. See docs/system-one.md.
#   0002-copilot-auto-mode.patch   Resolve Copilot's `auto` model through its model-session API,
#                                  as the Copilot CLI and VS Code do. See docs/copilot-auto.md.
#
# Patches touch only `src/` and `tests/`, never `Cargo.lock`: `overrideAttrs` keeps upstream's
# vendored `cargoDeps`, so a patch that changes dependencies would also have to override those.
# Regenerate the stack with scripts/refresh-patches.sh rather than editing hunks by hand.
{
  lib,
  underclass,
  upstreamRev,
  revision,
}:
let
  patches = lib.pipe (builtins.readDir ./.) [
    (lib.filterAttrs (name: type: type == "regular" && lib.hasSuffix ".patch" name))
    lib.attrNames
    (lib.sort (a: b: a < b))
    (map (name: ./. + "/${name}"))
  ];
in
underclass.overrideAttrs (old: {
  # The source is upstream's; the patches are what make this a different version.
  __intentionallyOverridingVersion = true;
  version = "${old.version}-remix.${toString revision}";
  patches = (old.patches or [ ]) ++ patches;
  passthru = (old.passthru or { }) // {
    inherit upstreamRev revision;
    unpatched = underclass;
    # Image tag: the upstream commit plus this repo's patch revision, e.g. `d7a0ccf-remix.1`.
    imageTag = "${upstreamRev}-remix.${toString revision}";
  };
  meta = old.meta // {
    description = "underclass with Copilot System One and auto mode support (upstream plus remix patches)";
    homepage = "https://github.com/DuncanBeard/underclass-remix";
  };
})
