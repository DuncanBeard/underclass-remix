# AGENTS.md

This repository builds ghuntley/underclass with local patches, as a Nix package, NixOS module, and
OCI image. It holds no upstream source: upstream is the `underclass` flake input, pinned in
`flake.lock`. Read README.md before changing the build or CI.

**Upstream is read-only.** Every change to underclass, including a fix to upstream's own code, ships
here as a patch and stays here. Plans never include a fork, an upstream pull request, or an upstream
issue.

**Open work** lives in GitHub Issues (see "Issue tracker" below). List the open issues before
starting a task here.

## Changing underclass

Upstream code changes only through `third_party/underclass/*.patch`, and those files are always
generated: run `scripts/refresh-patches.sh`, commit on the `remix` branch in
`.patch-work/underclass`, then run `scripts/refresh-patches.sh --export`. CI fails when the committed
patches differ from that export.

- Patch content follows upstream's own AGENTS.md, CONTRACTS, and testing policy (unit tests, Hegel
  properties, `@cc` code contracts). Read them in `.patch-work/underclass`.
- Patches change `src/` and `tests/` only. Keep `Cargo.lock` unchanged: `overrideAttrs` reuses
  upstream's vendored dependencies.
- A patch change without an upstream bump also increments `revision` in `nix/publish.json`, because
  published image tags are immutable.

## Verifying

- `nix flake check -L --accept-flake-config`: the patched build, the System One probe and its
  negative control, the image checks, and upstream's NixOS VM test (needs KVM).
- In `.patch-work/underclass`: `nix develop --no-pure-eval -c bash -c 'cargo fmt --check && cargo test --locked'`.
- `bash tests/container-smoke.sh <image:tag>` after `docker load < $(nix build --print-out-paths .#dockerImage)`.
- `bash tests/pi-smoke.sh` after a patch adds or changes a model or its routing. It needs a running
  server with live accounts and pi in WSL. pi's client is the DuncanBeard/pi-underclass extension,
  which picks each model's wire API.

Where to run them:

- Nix builds need Linux. On Windows, use WSL. A clone on the Windows drive (`/mnt/<drive>/...`)
  builds, because `.gitattributes` keeps LF line endings; a clone inside the WSL filesystem builds
  faster.
- On the development machine the Nix daemon does not advertise `kvm`, so
  `checks.<system>.underclass-vm` runs only in CI. The other checks run locally.
- From Git Bash, call WSL as `MSYS_NO_PATHCONV=1 wsl -d Ubuntu -e bash -lc '...'`. Only the `Ubuntu`
  distro has Nix; the default, `Ubuntu-24.04`, has none. Plain `wsl -- ...` expands `$variables` in
  the outer shell, and Git Bash rewrites `/paths`.
- `pi -p` run through `wsl -e` waits on stdin until EOF; redirect `</dev/null`.

The System One probe's `--stock` mode requires each patch check to fail on `underclass-unpatched`
and each guard to pass. For container smoke tests, verify by hand that stock upstream fails each
new assertion.

## Vendored image

`nix/docker.nix` is an unchanged copy of upstream's `lib.mkDockerImage`. Keep it identical to
upstream, and delete it once the pinned upstream exports `lib.mkDockerImage` (flake.nix then uses
upstream's).

## Agent skills

### Issue tracker

Issues live in GitHub Issues on DuncanBeard/underclass-remix; run `gh` through WSL. See
`docs/agents/issue-tracker.md`.

### Triage labels

The five default triage labels, each named after its role. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
