{ pkgs }:

pkgs.runCommand "underclass-remix-system-one"
  {
    nativeBuildInputs = [ pkgs.python3 ];
    SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
  }
  ''
    python3 ${./system_one_probe.py} ${pkgs.lib.getExe pkgs.underclass}

    python3 ${./system_one_probe.py} --stock ${pkgs.lib.getExe pkgs.underclass-unpatched}
    touch $out
  ''
