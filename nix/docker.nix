# VENDORED from ghuntley/underclass's work-in-progress `nix/docker.nix` (ADR 0027, exported upstream
# as `lib.mkDockerImage`). flake.nix prefers `underclass.lib.mkDockerImage` whenever the pinned
# upstream exports it, so once that lands upstream this file is unused: delete it then.
# Keep it identical to upstream so images built either way have the same layout. The
# `container-image-*` contracts it refers to live in upstream's CONTRACTS.
#
# The underclass container image. Contracts: container-image-* in CONTRACTS.
#
# Exported as the flake's `lib.mkDockerImage`. `underclass` is the package the image ships: the
# flake's own build for `packages.dockerImage`, or a patched build from a downstream overlay, which
# then gets the same layout, user, and environment without copying this file.
{
  pkgs,
  underclass,
  name ? "underclass",
  tag ? "latest",
}:
let
  uid = "65532";
  nss = pkgs.dockerTools.fakeNss.override {
    extraPasswdLines = [ "underclass:x:${uid}:${uid}:underclass:/data:/bin/false" ];
    extraGroupLines = [ "underclass:x:${uid}:" ];
  };
in
pkgs.dockerTools.buildLayeredImage {
  inherit name tag;
  contents = [
    underclass
    pkgs.cacert
    nss
  ];
  fakeRootCommands = ''
    mkdir -p data run/underclass tmp
    chown ${uid}:${uid} data run/underclass
    chmod 0700 data
    chmod 0755 run/underclass
    chmod 1777 tmp
  '';
  config = {
    Entrypoint = [ "${underclass}/bin/underclass" ];
    Cmd = [ "serve" ];
    User = "${uid}:${uid}";
    WorkingDir = "/data";
    Env = [
      "PATH=/bin"
      "HOME=/data"
      "SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt"
      "UNDERCLASS_BIND=0.0.0.0:8080"
      "UNDERCLASS_DATA_DIR=/data"
      "UNDERCLASS_CONFIG_DIR=/config"
      "UNDERCLASS_MONITOR_SOCKET=/run/underclass/monitor.sock"
    ];
    ExposedPorts."8080/tcp" = { };
    Volumes."/data" = { };
  };
}
