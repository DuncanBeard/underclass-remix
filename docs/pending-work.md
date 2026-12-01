# Pending work

Open work on this repository as of 2026-11-30 (`main` at `0827012`, upstream pinned at
ghuntley/underclass `d7a0ccf`). Each item states where it stands, the next step, and when it is
done. Delete an item once it is done, and delete this file when it is empty (with its pointer in
AGENTS.md).

## Environment

- Nix builds need Linux. On a Windows machine, use WSL. Building from a clone on the Windows drive
  (`/mnt/<drive>/...`) works because `.gitattributes` keeps LF line endings; a clone inside the WSL
  filesystem builds faster.
- On the development machine the Nix daemon does not advertise `kvm`, so
  `checks.<system>.underclass-vm` runs only in CI. The other checks run locally.
- From Git Bash, call WSL as `wsl -e bash -lc '...'` with `MSYS_NO_PATHCONV=1`. Plain `wsl -- ...`
  expands `$variables` in the outer shell, and Git Bash rewrites `/paths`.

## 1. First image publish

State: CI is green on `main`, but nothing has been published. The `PUBLISH_IMAGE` repository
variable is unset. The push logic (immutable tags, idempotent re-runs) was tested against a local
registry, not GHCR. The repository is private, so the plan job builds amd64 only.

Next:

1. Decide the repository visibility with the owner first. Public gets the free arm64 runners,
   unauthenticated pulls, and unmetered Actions. Before making the repository public, review
   `docs/system-one.md`, `docs/copilot-auto.md`, and `docs/copilot-auto-comparison.md`. They record
   probes of Copilot endpoints made with personal and enterprise-seat credentials.
2. Run `gh variable set PUBLISH_IMAGE -b true`, then `gh workflow run ci.yml`.
3. Check that `ghcr.io/duncanbeard/underclass-remix:d7a0ccf-remix.2` and `:latest` exist, and that
   the package is linked to this repository. If it is not linked, link it in the package settings.
4. Re-run the workflow. The push step must report "already published with this image".

Done when: both tags pull and pass `bash tests/container-smoke.sh <tag>`, and a re-run publishes
nothing.

## 2. Bump PRs run CI

State: `bump-upstream.yml` has run only its no-op path (upstream unchanged). The PR path has not
run. The `BOT_TOKEN` secret is not set, so a bump PR would not trigger `ci.yml`.

Next:

1. Add a `BOT_TOKEN` secret: a fine-grained token for this repository with contents and
   pull-requests write.
2. Exercise the PR path with `gh workflow run bump-upstream.yml -f rev=<an older upstream commit>`,
   then close the PR and delete its branch.

Done when: a bump PR opens with its probe status in the body, and `ci.yml` runs on it.

## 3. Upstream the System One change

State: the change is on branch `copilot-systemone` in a local clone of ghuntley/underclass,
commits `856941c`, `8c6bea4`, and `b072b46` on top of `d7a0ccf`. That branch carries the code, the
tests, ADR 0028, the README and AGENTS.md lines, and `docs/research/copilot-systemone.md`. It is not
on GitHub yet. This repository's patch is the code-and-tests subset of that branch.

Conflicts to resolve before opening the PR:

- **Work in progress in the upstream checkout** proposes a different
  `docs/adr/0028-claude-code-copilot-bridge.md` and also changes Copilot's `surfaces()`. Renumber
  this change's ADR, and rebase it once that work lands.
- **The contract change.** The branch rewords `failover-bounded-by-accounts`, whose owner is
  ghuntley: a second 401/403 now goes through `Backend::classify_endpoint`. Call this out in the PR.

Next: push the branch to a fork and open the PR against ghuntley/underclass. When upstream merges
it, run `scripts/bump-upstream.sh`, delete `third_party/underclass/0001-system-one-surface.patch`,
and confirm `nix flake check` still passes. The probe's negative control fails at that point, by
design: switch the probe to a regression check, or remove it with the patch.

Done when: upstream serves `/v1/systemone` and this repository carries no patch for it.

## 4. Vendored image function

State: `nix/docker.nix` is a copy of `nix/docker.nix` from uncommitted ADR 0027 work in the
upstream checkout, which upstream exports as `lib.mkDockerImage`. flake.nix prefers upstream's
function whenever the pinned upstream exports it.

Next: keep the copy identical if that work changes before it lands. After a bump to an upstream
that exports `lib.mkDockerImage`, delete `nix/docker.nix`. Then confirm with
`nix flake check` and the container smoke test that the image is unchanged.

Done when: `nix/docker.nix` is gone and the image comes from upstream.

## 5. Wire pi to the pool's classifier

State: pi 1.6.0's own System One transport works against this server, with `baseUrl`
`http://<host>:8080/v1` (or the host root) and the proxy key as the API key. This was verified by
calling pi's bundled `typesafe-system-one` classifier directly. No pi configuration uses it yet.

Open questions:

- Does a `models.json` override of the built-in `github-copilot` provider (`baseUrl` plus `apiKey`)
  replace its OAuth credential? That override would also send pi's Copilot chat models through the
  pool, and Copilot's `anthropic-messages` models would then call `{baseUrl}/v1/messages` on the
  wrong surface.
- Does an extension calling `pi.registerProvider()` with a `type: "classifier"` model on the
  built-in `typesafe-system-one` API work without supplying its own `classifiers` implementation?

Next: prototype the extension route, and check it in codemode with
`models.getAvailableOfType("classifier")` and a `models.classify()` call. Separately, report to pi
that its built-in `github-copilot/microsoft-decision-1` calls `{baseUrl}/systemone`, which Copilot
answers with 404; `/v1/systemone` works.

Done when: a pi session classifies through the pool with a committed configuration documented in
README.md.

## 6. Open behaviour questions (System One)

These are recorded in the upstream branch's ADR. Act on them when the evidence appears.

- **Refusal shape.** Nobody has seen how Copilot refuses an account that may not use the model
  (Copilot Free, or an org policy that disables preview models). The patch cools the model on any
  System One 401/403. When a real refusal is observed, add its body to
  `docs/system-one.md`, and narrow the classification if needed.
- **429s.** A 429 on `/v1/systemone` cools the whole account, as on chat. Whether Copilot's
  classifier rate limit is shared with chat is unknown.
- **Another surface.** Copilot also lists `gpt-6-luna-decisions` on `/v1/decisions`, the OpenAI
  Decisions API. Serving it would be another surface, with its own wire format.

## 7. Copilot auto mode (patch 0002)

State: `0002-copilot-auto-mode.patch` serves `"model": "auto"` through Copilot's model-session
API. The live runs on 2026-12-01 used the GitHub CLI's OAuth token with underclass's headers, not a
token from underclass's own device flow. With that token, Copilot's pick answered `/v1/responses`
but returned 400 `no_available_model_endpoints` on `/v1/chat/completions`, the same as asking for
the model directly. `docs/copilot-auto.md` lists the other open points.

Next:

1. Add a Copilot account through underclass's device flow, then repeat the live checks in
   `docs/copilot-auto.md` on both endpoints.
2. Add `auto` assertions to the Nix probe, and keep its negative control. Stock upstream routes
   `auto` to Codex, so the assertions must fail on `underclass-unpatched`.
3. Upstream the change to ghuntley/underclass, with an ADR, after the System One change (item 3).

Done when: `auto` is verified on an account onboarded through underclass, the probe covers it, and
upstream carries the change.
