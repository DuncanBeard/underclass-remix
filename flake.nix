{
  description = "underclass remixed: ghuntley/underclass plus local patches (Copilot System One, auto mode, quota snapshots) as a package, NixOS module, and OCI image";

  inputs = {
    underclass.url = "github:ghuntley/underclass";
    # Same nixpkgs as upstream, so the toolchain and closures match its builds and caches.
    nixpkgs.follows = "underclass/nixpkgs";
  };

  nixConfig = {
    extra-substituters = "https://devenv.cachix.org";
    extra-trusted-public-keys = "devenv.cachix.org-1:w1cLUi8dv3hnoSPGAuibQv+f9TZLr6cv/Hm9XgU50cw=";
  };

  outputs =
    {
      self,
      nixpkgs,
      underclass,
    }:
    let
      inherit (nixpkgs) lib;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      publish = lib.importJSON ./nix/publish.json;
      remix = import ./nix/overlay.nix {
        upstreamRev = underclass.shortRev or "dirty";
        inherit (publish) revision;
      };
      # Upstream's image function as soon as the pinned upstream exports it (its ADR 0027); the
      # vendored copy until then.
      mkDockerImage = underclass.lib.mkDockerImage or (import ./nix/docker.nix);
      forAllSystems =
        f:
        lib.genAttrs systems (
          system:
          f (
            import nixpkgs {
              inherit system;
              overlays = [ self.overlays.default ];
            }
          )
        );
      system = pkgs: pkgs.stdenv.hostPlatform.system;
    in
    {
      # Upstream's overlay plus the remix patches: consumers apply this one overlay.
      overlays.default = lib.composeManyExtensions [
        underclass.overlays.default
        remix
      ];

      # `mkDockerImage { pkgs, underclass, name ? "underclass", tag ? "latest" }`, for images built
      # from this package under another name.
      lib = { inherit mkDockerImage; };

      packages = forAllSystems (pkgs: {
        inherit (pkgs) underclass underclass-unpatched;
        default = pkgs.underclass;
        dockerImage = mkDockerImage {
          inherit pkgs;
          inherit (pkgs) underclass;
          name = publish.image;
          tag = pkgs.underclass.imageTag;
        };
      });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = lib.getExe pkgs.underclass;
        };
        utop = {
          type = "app";
          program = "${pkgs.underclass}/bin/utop";
        };
      });

      # Upstream's module, running the remix package by default.
      nixosModules.default =
        { lib, pkgs, ... }:
        {
          imports = [ underclass.nixosModules.default ];
          services.underclass.package = lib.mkDefault self.packages.${system pkgs}.underclass;
        };

      checks = forAllSystems (pkgs: {
        underclass = pkgs.underclass;
        system-one = import ./nix/tests/system-one.nix { inherit pkgs; };
        quota-snapshots = import ./nix/tests/quota-snapshots.nix { inherit pkgs; };
        image-package = import ./nix/tests/image-package.nix {
          inherit pkgs;
          image = self.packages.${system pkgs}.dockerImage;
        };
        # Upstream's own NixOS service test, run on the remix module and package.
        underclass-vm = import "${underclass}/nixos/tests/underclass.nix" {
          inherit pkgs;
          module = self.nixosModules.default;
        };
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShellNoCC {
          packages = with pkgs; [
            curl
            git
            jq
            python3
            skopeo
          ];
        };
      });

      formatter = forAllSystems (pkgs: pkgs.nixfmt-rfc-style);
    };
}
