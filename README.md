# underclass-remix

[ghuntley/underclass](https://github.com/ghuntley/underclass), the local proxy that pools
ChatGPT/Codex, GitHub Copilot, and Claude Code subscriptions behind one endpoint, built with Nix
from upstream plus a small patch stack. There is no fork to maintain: upstream is a pinned flake
input, and the changes are numbered patches.

This applies the pattern from Geoffrey Huntley's
[*you can literally just fix everything with a Nix overlay*](https://ghuntley.com/nix)
([ghuntley/nix-demo](https://github.com/ghuntley/nix-demo)). One overlay is the single source of
truth, and the package, NixOS module, tests, and container image all evaluate it.

## What the patches add

| Patch | Adds |
|---|---|
| `0001-system-one-surface.patch` | Copilot's classifier ("decision") models, such as `microsoft-decision-1`, served from the pooled Copilot accounts at `POST /v1/systemone` and a root `POST /systemone` alias |
| `0002-copilot-auto-mode.patch` | Copilot's **auto** model: `"model": "auto"` resolves through Copilot's model-session API to the model Copilot selects, at the session's discount. Model choice follows the Copilot CLI and session handling follows VS Code |
| `0003-copilot-quota-snapshots.patch` | Copilot's quota, read from the `x-quota-snapshot-*` headers on its responses: shown in utop and the web UI, kept as a history for `underclass stats quota`, and used to stop sending an account its metered models once its premium entitlement is used up |

System One (0001):

- Only Copilot accounts serve these routes. Each call goes upstream to `/v1/systemone` with the
  account's credential, and classifier calls don't pin to an account.
- The request body is forwarded byte for byte, because the classifier's answers depend on the
  order of its JSON keys.
- If Copilot refuses an account the classifier, only that model is cooled on the account; the
  account keeps serving chat. A token Copilot rejects outright (`unauthorized: token
  authentication failed`) still marks the account `auth_error`.
- Calls are accounted like any other: tokens, outcome, error code.
- A System One or `/v1/messages` request never redeems a banked Codex reset, because Codex cannot
  serve it. Upstream redeems one for any request while every Codex account is cooling.

The wire protocol, the probes behind these choices, and a live run against Copilot are in
[docs/system-one.md](docs/system-one.md).

Auto mode (0002):

- `/v1/models` lists `auto` when Copilot grants the account an auto-mode session. Only Copilot
  serves it, on `/v1/responses` and `/v1/chat/completions`.
- **Model.** The model is Copilot's pick (`selected_model`), as the Copilot CLI uses it, and a
  conversation keeps it while its session offers it. Copilot's model list overrides the pick only
  when it says the pick can't serve the request (the endpoint, or an image). Usage rows record the
  model that answered.
- **Sessions.** Each account and conversation (prompt cache key or `session-id`) gets its own
  session, handled as VS Code does:
  - a reserve session answers each new conversation;
  - sessions in use are refreshed in the background before they expire;
  - concurrent requests in one conversation share one session.
- **Latency.** Live, `auto` added 5 ms median to a new conversation, against 193 ms when the
  session was fetched inline.
- **Failures.** If Copilot refuses an account a session, only `auto` is cooled on the account. A
  session token Copilot stops honouring is replaced on the retry, without marking the account
  `auth_error`.

The protocol, how the CLI and VS Code differ, the live probes, and open points are in
[docs/copilot-auto.md](docs/copilot-auto.md). The measurements behind the combination are in
[docs/copilot-auto-comparison.md](docs/copilot-auto-comparison.md).

Copilot quota (0003):

- Every successful Copilot response carries the account's quota for the current calendar month.
  utop shows it as `premium 88.9% · resets 4d`, with how long ago it was seen once that is more
  than 15 minutes, and the web UI shows the premium percent.
- Each change is stored in the `quota_snapshots` table, without duplicates, and pruned with the
  other stats (`stats_retention_days`). `underclass stats quota [--since 30d] [--json]` and
  `GET /admin/api/quota` report the latest value, the series, the burn per day, and a projected
  exhaustion for each account.
- When an account's premium entitlement is used up and Copilot does not permit overage, its
  metered models are cooled on that account until the reset. Its zero-price models, such as
  `gpt-4.1`, keep serving. Set `copilot_overage = "avoid"` in `config.toml`, or
  `UNDERCLASS_COPILOT_OVERAGE=avoid`, to cool them whenever the entitlement is used up, even when
  overage is permitted. The default is `allow`. `underclass serve` refuses to start with any
  other value.

The evidence and design are in [docs/copilot-quota.md](docs/copilot-quota.md).

## Use it

### Docker

```sh
docker run -d --name underclass --restart unless-stopped \
  -p 127.0.0.1:8080:8080 -v underclass-data:/data \
  ghcr.io/duncanbeard/underclass-remix:latest
```

The image has the same layout as upstream's Nix-built image (its ADR 0027):

- It runs `underclass serve` as uid/gid 65532 and listens on `0.0.0.0:8080` inside the container.
  The `-p 127.0.0.1:...` mapping keeps it on localhost.
- State (`pool.db`) lives in the `/data` volume, and optional settings go in `/config/config.toml`.
- No secrets are baked in. Keys are minted into `/data` on first start, or supplied at runtime with
  `UNDERCLASS_PROXY_KEY` and `UNDERCLASS_UI_TOKEN` (`--env-file`). The web UI needs the UI token.
- The CLI works through `docker exec`: `docker exec -it underclass utop`,
  `docker exec underclass underclass stats`.

Add subscriptions in the web UI at `http://127.0.0.1:8080/`.

Tags are `<upstream commit>-remix.<revision>`, for example `d7a0ccf-remix.1`, plus `latest`. A tag
never changes once it is published.

To build your own image on top of this one, start a Dockerfile with
`FROM ghcr.io/duncanbeard/underclass-remix:<tag>`. With Nix, build the same image under your own
name:

```nix
# inputs.underclass-remix.url = "github:DuncanBeard/underclass-remix";
underclass-remix.lib.mkDockerImage {
  inherit pkgs;
  underclass = underclass-remix.packages.${system}.underclass;
  name = "my-underclass";
  tag = "1";
}
```

### Nix

- **Overlay**: `nixpkgs.overlays = [ underclass-remix.overlays.default ];`. It includes upstream's
  overlay, so `pkgs.underclass` is the remix build.
- **NixOS**: `imports = [ underclass-remix.nixosModules.default ];` with
  `services.underclass.enable = true;`. This is upstream's module, with the package defaulting to
  the remix build.
- **Run**: `nix run github:DuncanBeard/underclass-remix -- serve`.

### Clients

A System One client uses `http://<host>:8080/v1` as its base URL and sends the proxy key as its
bearer token. pi 1.6.0's own System One transport works this way. pi's built-in
`github-copilot/microsoft-decision-1` entry calls `{baseUrl}/systemone`, which Copilot itself
answers with 404, so routing pi through underclass also works around that.

Any OpenAI-compatible client can ask for `"model": "auto"` on `/v1/responses` or
`/v1/chat/completions`. Copilot decides which model serves it, and the response's `model` field
names that model. Copilot's pick may serve only one of the two endpoints for underclass's
credential: live, `mai-code-2-flash` answered `/v1/responses`, while `/v1/chat/completions` got
Copilot's 400 `no_available_model_endpoints`.

## How it works

```
flake.nix                         inputs: ghuntley/underclass (pinned in flake.lock); nixpkgs follows upstream's
nix/overlay.nix                   pkgs.underclass = upstream + patches   <- the single source of truth
third_party/underclass/
  default.nix                     overrideAttrs: every *.patch in name order, version, image tag
  0001-system-one-surface.patch
  0002-copilot-auto-mode.patch
  0003-copilot-quota-snapshots.patch
nix/docker.nix                    vendored copy of upstream's image function (see below)
nix/publish.json                  image name and patch revision
nix/tests/system_one_probe.py     black-box System One probe: the real binary against a mock Copilot
nix/tests/system-one.nix          the probe on the patched build, then required to FAIL on stock upstream
nix/tests/quota_snapshots_probe.py  black-box quota probe: observation, history, cooling, stats quota
nix/tests/quota-snapshots.nix     the quota probe on the patched build, then required to FAIL on stock
nix/tests/image-package.nix       the image runs the patched package, not upstream's
tests/container-smoke.sh          the image under a real Docker daemon
scripts/refresh-patches.sh        re-apply the patch stack onto upstream and export it back
scripts/bump-upstream.sh          re-pin upstream
.github/workflows/ci.yml          checks, then Rust tests, then publish to GHCR
.github/workflows/bump-upstream.yml   daily upstream re-pin as a PR
```

```mermaid
flowchart LR
    up["ghuntley/underclass<br/>(flake input, pinned)"] --> ov["nix/overlay.nix<br/>upstream + patches"]
    p["third_party/underclass/*.patch"] --> ov
    ov --> pkg["packages.underclass"]
    ov --> mod["nixosModules.default"]
    ov --> img["packages.dockerImage"]
    ov --> chk["checks: probe + negative control,<br/>image, upstream's VM test"]
    img --> ghcr["ghcr.io/duncanbeard/underclass-remix"]
```

- **Patches change only `src/` and `tests/`.** They never touch `Cargo.lock`: `overrideAttrs`
  reuses upstream's vendored Rust dependencies, so a patch that changed them would also have to
  override `cargoDeps`. `scripts/refresh-patches.sh` refuses such a stack.
- **The patch carries code and tests, not docs.** This repository's own docs, such as
  `docs/system-one.md`, describe the patches, so upstream edits to its docs can never break one.
- **The image function is vendored for now.** `nix/docker.nix` is an unchanged copy of upstream's
  work-in-progress `lib.mkDockerImage` (its ADR 0027). `flake.nix` uses upstream's own function as
  soon as the pinned upstream exports it; delete the copy then.
- **Each system evaluates on itself.** Upstream's nixpkgs (`devenv-nixpkgs`) imports a nixpkgs it
  first patches and builds, so `aarch64-linux` outputs evaluate only on an aarch64 machine, and
  `nix flake check --all-systems --no-build` cannot work. CI builds arm64 on an arm runner.

## Tests

```sh
nix flake check -L
nix build .#dockerImage && docker load < result && bash tests/container-smoke.sh ghcr.io/duncanbeard/underclass-remix:<tag>
scripts/refresh-patches.sh && (cd .patch-work/underclass && nix develop --no-pure-eval -c cargo test --locked)
```

- `nix flake check` builds the patched package, runs the System One and quota probes, checks the
  image, and runs upstream's own NixOS service test on the remix module. The VM test needs KVM.
- The System One probe runs the real binary against a mock Copilot. All checks must pass on the
  patched build:
  - Patch checks: proxy-key enforcement; for both routes, HTTP 200, relayed answers, the exact
    upstream path, the pooled credential, and the byte-for-byte request body; a single JSON
    response to `"stream": true`; and usage accounting.
  - Guards: `/v1/models` lists chat models only, and no credential reaches the server log.

  The probe then runs with `--stock` on unpatched upstream. Each patch check must fail, and each
  guard must pass.
- The quota probe works the same way. Its patch checks are:
  - `/admin/api/monitor` shows the parsed premium quota;
  - identical responses write one `quota_snapshots` row per metric, and still one after a
    restart;
  - `stats quota --json` matches `/admin/api/quota`;
  - a used-up entitlement without overage cools the metered model and keeps the free one serving.

  Its guard is that no credential reaches the server log. With `--stock`, each patch check must
  fail for its own expected reason.
- The container smoke test checks:
  - the uid, the volume, and the minted keys;
  - that `/v1/systemone` and `/systemone` exist (stock underclass answers 404);
  - `docker exec`;
  - outbound HTTPS.
- Upstream's unit, end-to-end, and Hegel property tests run outside the Nix build. Upstream builds
  with `doCheck = false`, because hegeltest compiles its engine with a nested cargo that downloads,
  which the sandbox forbids.

## CI and publishing

- `ci.yml` runs on pull requests and `main`:
  - `nix flake check` and the container smoke test;
  - upstream's `cargo fmt --check` and `cargo test` on the patched tree;
  - a check that the committed patches are exactly what `refresh-patches.sh` exports.
- On `main`, publishing to `ghcr.io/duncanbeard/underclass-remix` is **off** until the repository
  variable `PUBLISH_IMAGE` is `true`. Set it to anything else to stop publishing again.
- Each architecture is pushed as `<tag>-amd64` and `<tag>-arm64`, then `<tag>` and `latest` become
  multi-arch tags. arm64 is built only while the repository is public, because GitHub's hosted arm64
  runners are free only for public repositories.
- **Published tags are immutable.** The images are reproducible, so a re-run with the same patches
  is a no-op. Different bytes under an existing tag fail the job: bump `revision` in
  `nix/publish.json` whenever the patches change without an upstream bump.
- A new GHCR package is private. To pull it without logging in, make it public under the package's
  settings.

## Bumping upstream

`bump-upstream.yml` checks upstream `main` daily. When it moves, the workflow re-pins it, resets
`revision` to 1, builds the probe, and opens a pull request that reports whether the patches still
apply. PRs opened with the default `GITHUB_TOKEN` don't trigger `ci.yml`; set a `BOT_TOKEN` secret (a
fine-grained token with contents and pull-requests write) to run CI on them.

To bump by hand:

```sh
nix develop -c scripts/bump-upstream.sh [rev]
nix flake check -L
```

If a patch no longer applies, run `nix develop -c scripts/refresh-patches.sh`. Resolve the conflict
in `.patch-work/underclass` and run `git am --continue` there. Then run
`scripts/refresh-patches.sh --export` and commit.

## Changing the patches

1. Run `scripts/refresh-patches.sh`. It applies the stack in `.patch-work/underclass` on a branch
   named `remix`.
2. Commit your change on that branch: amend, rebase, or add commits, following upstream's AGENTS.md
   and CONTRACTS.
3. Run `scripts/refresh-patches.sh --export`.
4. Bump `revision` in `nix/publish.json` and commit.

## Upstream stays read-only

Nothing goes back to ghuntley/underclass. Every change, including a fix to upstream's own code,
ships here as a numbered patch and stays here. Each upstream bump re-applies the stack (see
[Bumping upstream](#bumping-upstream)). If upstream ever exports `lib.mkDockerImage`, delete
`nix/docker.nix`.

## License

MIT. underclass itself is MIT-licensed by Geoffrey Huntley; the patches are derived from it.
