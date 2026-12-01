{ pkgs }:

pkgs.runCommand "underclass-remix-quota-snapshots"
  {
    nativeBuildInputs = [ pkgs.python3 ];
    SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
  }
  ''
    python3 ${./quota_snapshots_probe.py} ${pkgs.lib.getExe pkgs.underclass}

    python3 ${./quota_snapshots_probe.py} --stock ${pkgs.lib.getExe pkgs.underclass-unpatched}
    touch $out
  ''
