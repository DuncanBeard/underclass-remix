# The single source of truth: anything that asks for `pkgs.underclass` gets upstream plus the
# patches in third_party/underclass. The NixOS module, the VM test, the sandbox probe, and the
# image all evaluate this one definition, so they cannot drift apart.
#
# Applied after upstream's `overlays.default`, which provides `prev.underclass`.
{ upstreamRev, revision }:
final: prev: {
  underclass = final.callPackage ../third_party/underclass {
    underclass = prev.underclass;
    inherit upstreamRev revision;
  };

  # Stock upstream build. Not for use: only the negative control in nix/tests.
  underclass-unpatched = prev.underclass;
}
