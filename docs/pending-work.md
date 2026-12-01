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
- From Git Bash, call WSL as `wsl -d Ubuntu -e bash -lc '...'` with `MSYS_NO_PATHCONV=1`. On the
  development machine only the `Ubuntu` distro has Nix; the default distro, `Ubuntu-24.04`, has
  none. Plain `wsl -- ...` expands `$variables` in the outer shell, and Git Bash rewrites `/paths`.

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
3. Check that `ghcr.io/duncanbeard/underclass-remix:d7a0ccf-remix.5` and `:latest` exist, and that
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

`docs/system-one.md` records the evidence so far. Act on these when new evidence appears.

- **Refusal shape.** Nobody has seen how Copilot refuses an account that may not use the model
  (Copilot Free, or an org policy that disables preview models). The patch cools the model on any
  System One 401/403 except Copilot's token rejection (`unauthorized: token authentication
  failed`), which marks the account `auth_error`. When a real refusal is observed, add its body to
  `docs/system-one.md`, and narrow the classification if needed.
- **429s.** A 429 on `/v1/systemone` cools the whole account, as on chat. Whether Copilot's
  classifier rate limit is shared with chat is unknown.
- **Another surface.** Copilot also lists `gpt-6-luna-decisions` on `/v1/decisions`, the OpenAI
  Decisions API. Serving it would be another surface, with its own wire format.

## 8. Copilot quota snapshots (`0003-copilot-quota-snapshots.patch`)

State: in review on branch `copilot-quota-snapshots` since 2026-12-01. The patch covers steps 1 to
7 of `docs/copilot-quota.md`, which also records the live evidence from step 1 and the owner's
cooling-scope decision (cool metered models, not the account). Step 8 no longer applies, because
upstream is read-only.

- Not verified: the VM test (no KVM locally), the web UI in a browser, and a live Copilot account
  in the image.
- Open for the owner: whether entitlement cooling should lift before `rst` (see the spec's
  Decisions).

Next: let CI run on the pull request, then merge it.

Done when: the spec's own "Done when" holds. Then delete this item.

## 9. A lone account gets no retry after its token refresh

Tracked in https://github.com/DuncanBeard/underclass-remix/issues/2, which holds the evidence, the
decision (fold the fix into patch 0001), and the acceptance criteria.

Done when: issue #2 is closed. Then delete this item.

## 10. Copilot auto mode (`0002-copilot-auto-mode.patch`)

State: the patch serves `"model": "auto"` through Copilot's model-session API. The live runs on
2026-12-01 used the GitHub CLI's OAuth token with underclass's headers, not a token from
underclass's own device flow. With that token, Copilot's pick answered `/v1/responses` but returned
400 `no_available_model_endpoints` on `/v1/chat/completions`, the same as asking for the model
directly. `docs/copilot-auto.md` lists the other open points.

Next:

1. Add a Copilot account through underclass's device flow, then repeat the live checks in
   `docs/copilot-auto.md` on both endpoints.
2. Add `auto` assertions to the Nix probe, and keep its negative control. Stock upstream routes
   `auto` to Codex, so the assertions must fail on `underclass-unpatched`.
3. A Codex reset can be redeemed for an `auto` request. Patch 0001 now gives `maybe_reset` the
   request's surface, but `auto` shares the OpenAI surface with Codex, so a saturated `auto` pool
   with blocked Codex accounts still redeems a Codex reset that cannot serve `auto`. Check the
   requested model as well.
4. Left open by the 2026-12-01 comment pass (`/skill:no-comments`):
   - A failed keep-hot renewal keeps the conversation and retries it every tick, while a failed
     reserve renewal drops the reserve. Decide whether a conversation should be forgotten too:
     a revoked or deleted account keeps posting back until its conversations are evicted.
   - Nothing tests the `warm_up` call in `src/main.rs` (`refresh_copilot_catalogs_on_boot`).
   - `third_party/underclass/default.nix` lists only 0001 in its patch index. Delete the index,
     since the directory listing already is one.
   - `scripts/compare-auto/*-variant.patch` were not swept. They record the measured builds.
   - When item 9 (issue #2) lets a lone account retry after its token refresh,
     `e2e_auto_session_rejected_by_copilot_is_replaced` no longer needs its `codex-second-attempt`
     account. Drop it then.

Done when: `auto` is verified on an account onboarded through underclass, the probe covers it,
and the reset check covers `auto`.
