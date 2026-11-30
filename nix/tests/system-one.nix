# Sandboxed check (no VM; loopback only): run the real patched binary against a mock Copilot and
# prove it serves System One, then prove the same probe fails on stock upstream.
{ pkgs }:

pkgs.runCommand "underclass-remix-system-one"
  {
    nativeBuildInputs = [ pkgs.python3 ];
    SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
  }
  ''
    python3 ${./system_one_probe.py} ${pkgs.lib.getExe pkgs.underclass}

    # Negative control: the probe MUST fail against stock upstream, or its assertions are vacuous.
    if python3 ${./system_one_probe.py} ${pkgs.lib.getExe pkgs.underclass-unpatched} > unpatched.log 2>&1; then
      cat unpatched.log
      echo "FAIL: the probe passed against unpatched upstream; it proves nothing" >&2
      exit 1
    fi
    grep -m1 '^FAIL' unpatched.log
    echo "ok: negative control: stock upstream fails the probe"
    touch $out
  ''
