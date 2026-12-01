# Copilot auto mode: the CLI's policy, VS Code's, and the hybrid (2026-12-01)

Three builds of underclass's `auto` support, compared on behavior and latency against a scripted
mock and against real Copilot. The first two follow one official client each. The third combines
them, and it is what patch 0002 now ships.

## The builds

- **CLI**: `scripts/compare-auto/cli-variant.patch`, the first version of 0002, applied on 0001.
- **VS Code**: `scripts/compare-auto/vscode-variant.patch`, applied on top of the CLI build. It was
  built on branch `remix-vscode` in the worktree `.patch-work/underclass-vscode`. The router is off
  by default, as it is in VS Code, where an experiment turns it on. Set
  `UNDERCLASS_COPILOT_AUTO_ROUTER=1` to enable it.
- **Hybrid**: `third_party/underclass/0002-copilot-auto-mode.patch`, applied on 0001. It takes the
  CLI's model choice and VS Code's session handling (see [The hybrid](#the-hybrid-patch-0002)).

| | CLI build | VS Code build |
|---|---|---|
| Model | `selected_model`, else the first `available_models` entry | the first `available_models` entry the client's endpoint can serve, preferring the conversation's provider. An image request falls back to the first model that takes images |
| Model list | not used | `GET /models` per account, kept for an hour, for `vendor`, `supported_endpoints`, and `vision` |
| Router | none | optional: `POST /models/session/intent` on a conversation's first prompt, 1 s timeout |
| New conversation | acquires a session while the request waits | takes the account's reserve session and refills it in the background |
| Near expiry (5 min) | refreshes on the request path by posting the token back | used sessions are re-acquired in the background every 60 s (keep-hot). On the request path it acquires again and never posts the token back |
| Concurrent first requests | one session each | one shared fetch per conversation |
| Boot | catalog only | catalog, then a reserve session and the model list (`Backend::warm_up`) |

Both builds pass their own tests: unit, e2e (19 for the CLI build, 23 for the VS Code build), and
Hegel properties. Both pass `cc-check format`.

## Method

`scripts/compare-auto/compare.py` runs each release binary as a black box:

- **Setup:** a fresh data dir, one Copilot account, and a Codex account so a request can make a
  second attempt.
- **Upstream:** `UNDERCLASS_COPILOT_UPSTREAM` points at `upstream.py`, which logs every upstream
  call: path, timing, model, and a short hash of any session token.
- **`mock`:** a scripted Copilot. Its sessions offer three models. `gpt-auto-alt` is from
  Anthropic and serves chat completions only. `gpt-auto-pick` is from OpenAI, and Copilot selects
  it. `gpt-auto-vision` is from OpenAI and takes images. The mock uses latencies measured live:
  session 180 ms, router 230 ms, model list 250 ms, chat 450 ms.
- **`tap`:** forwards to `api.githubcopilot.com`. The live run: 2 rounds, each with 6 new
  conversations of 2 turns and a burst of 4 concurrent first requests, all on `/v1/responses`
  with `max_output_tokens: 16`. Each round covers four variants: CLI, VS Code, VS Code with the
  router, and a direct `mai-code-2-flash` request without auto as the baseline.
- **Overhead** is the client's latency minus the final upstream chat call, which leaves the
  model's own time out. **Blocking** calls are the critical path before that chat call. Everything
  else ran in the background.

## Behavior (mock, three-model sessions)

| Request | CLI | VS Code | VS Code + router | Hybrid |
|---|---|---|---|---|
| chat, text | `gpt-auto-pick` (selected) | `gpt-auto-alt` (first available) | `gpt-auto-vision` (routed) | `gpt-auto-pick` (selected) |
| `/responses`, text | `gpt-auto-pick` | `gpt-auto-pick` (`gpt-auto-alt` does not serve `/responses`) | `gpt-auto-vision` | `gpt-auto-pick` |
| chat, with an image | `gpt-auto-pick` (**no vision**) | `gpt-auto-vision` (vision fallback) | `gpt-auto-vision` (router skipped for images) | `gpt-auto-vision` (vision override) |
| Copilot picks the chat-only `gpt-auto-alt`: chat | `gpt-auto-alt` | `gpt-auto-alt` | `gpt-auto-vision` | `gpt-auto-alt` |
| the same, `/responses` | `gpt-auto-alt` (**a 400 on real Copilot**) | `gpt-auto-pick` | `gpt-auto-vision` | `gpt-auto-pick` (endpoint override) |
| turn 1, then its tool iteration, then turn 2 | pick, pick, pick | alt, alt, alt | **vision, pick, pick** | pick, pick, pick |
| 5 concurrent first requests | 5 sessions, 5 tokens | 1 session | 1 session | 1 session |
| session revoked on first use (401) | recovers, 829 ms | recovers, 652 ms | recovers, 949 ms | recovers, 647 ms |
| account after the 401 | healthy | healthy | healthy | healthy |

The mock doesn't enforce endpoints, so every row answered 200. On real Copilot a chat-only model
on `/responses` fails.

The VS Code router row shows a quirk in VS Code's own code. After the router picks on a
conversation's first prompt, every later call skips the router and takes the first available
model from the routed model's provider. So the model can change on the very next request, even
a tool iteration within the same turn. That costs the prompt cache. VS Code's spec tests don't
catch it, because in them the routed model is also the first of its provider.

## Latency

Overhead added by the proxy, in milliseconds (medians):

| | mock: new conversation | mock: later turns | mock: request after the expiry margin | **live: first turn** (p90) | live: second turn |
|---|---|---|---|---|---|
| direct, no auto | - | - | - | 6 (10) | 4 |
| CLI | **189** | 7 | **186** (inline refresh) | **213** (262) | 3 |
| VS Code | **5** | 5 | **6** (kept hot) | **5** (10) | 4 |
| VS Code + router | 245 | 4 | 4 | 234 (244) | 3 |
| **Hybrid** | **4** | 3 | **4** (refreshed in the background) | **5** (9) | 3 |

The hybrid's live figures come from a second live run the same day, which repeated the
direct, CLI, and VS Code builds alongside it. That run gave: direct 4 ms (p90 7), CLI 193 ms
(p90 210), VS Code 6 ms (p90 8), hybrid 5 ms (p90 9). Concurrent first requests needed one
session for the hybrid and four for the CLI build.

- **The CLI build** waits for one `/models/session` call on the first request of every
  conversation. That's about 190 to 210 ms, and once an hour it waits again for the refresh.
- **The VS Code build** has no auto overhead on any request after boot. Its new conversations cost
  the same as a direct model request. The session it fetches for each new conversation refills the
  reserve in the background.
- **The router** costs about 230 ms on every first turn (Copilot reports 30 to 40 ms of its own
  time). Live, it never changed the model, because every session offered one model.
- **Total latency.** Live, the model dominates total latency, with medians from 2.4 to 3.7 s and
  p90 from 4 to 6.5 s. That spread is far wider than the differences between builds. On totals,
  no variant was measurably faster than another. Overhead is the number that separates them.

## Upstream calls

| | CLI | VS Code | VS Code + router | Hybrid |
|---|---|---|---|---|
| boot | `GET /models`, 1 session | `GET /models` ×2, 2 sessions | same as VS Code | same as VS Code |
| per new conversation | 1 session, blocking | 1 session, background | 1 session in the background, plus 1 blocking router call | 1 session, background |
| per active conversation per hour | 1 refresh, blocking | 1 re-acquire, background | same as VS Code | 1 refresh (token posted back), background |
| reserve per account per hour | - | - (an unused reserve goes stale) | - | 1 refresh, background |
| per account per hour | - | `GET /models` | same | same |
| concurrent first requests (live, 4) | 4 sessions | 1 | 1 | 1 |

## What live Copilot offers

- **Sessions:** 30 of 30 sampled sessions offered exactly one model, `mai-code-2-flash`, which
  was also `selected_model`. The session request took 180 ms median (195 ms p90).
- **Model choice:** on this account the two policies choose the same model. Only the session
  lifecycle differs.
- **The exception:** one conversation in the live run (VS Code build) got a session for
  `gpt-5.3-codex`, and both turns used it. Copilot varies the session pool occasionally, and
  either build follows whatever the session offers.
- **Model hints:** the hint changes the pool. `model_hints: ["claude-sonnet-4.5"]` gave
  `gpt-5.3-codex`.

## Conclusions

1. **The VS Code session lifecycle is better on every measure.** It removes the roughly 200 ms
   from the first request of every conversation and the hourly inline refresh. It also stops
   duplicate sessions under concurrency. The cost is two extra calls at boot and one model-list
   fetch per account per hour.
2. **Model choice only matters for multi-model sessions.** Those were rare live. VS Code's endpoint
   and vision checks still stop the CLI policy from sending a chat-only model to `/responses`, or
   an image to a model without vision. Both would be guaranteed upstream errors.
3. **The router isn't worth enabling here.** It adds about 230 ms to every first turn for no change
   in model when sessions offer one model. VS Code's code then switches models after the routed
   turn.

## The hybrid (patch 0002)

What 0002 does, following those conclusions:

- **Model.** Copilot's pick, as the CLI uses it. A conversation keeps its model while the session
  offers it, so its prompt cache survives a refresh that picks differently. Copilot's model list
  overrides the pick only when it says the pick can't serve the request (the endpoint, or an
  image). A model the list doesn't describe is left to Copilot.
- **Sessions.** VS Code's lifecycle: a reserve session per account, used sessions kept hot in the
  background, and one fetch per conversation for concurrent requests. Two refinements:
  - underclass refreshes a session by posting its token back, as the CLI does, instead of
    replacing it.
  - underclass also keeps the reserve fresh, so a conversation that starts after an idle hour
    doesn't wait.
- **No router.**
- **Usage rows** record the model that answered. Cooldowns stay on `auto`.

The hybrid makes the CLI build's model choice at the VS Code build's latency.

## Caveats

- **Sample:** one account, one day, one network, and small live samples (24 requests per variant,
  plus bursts).
- **Mock latencies** are medians, so the mock shows mechanism, not variance.
- **Reserve refill timing differs from VS Code.** VS Code's reserve bank first fetches on its
  60 s timer. The VS Code build refills right away.
- **Image requests** were only tested in the mock. Live sessions offered no alternative model to
  fall back to.

## Reproduce

```sh
scripts/refresh-patches.sh                       # .patch-work/underclass = the hybrid (0001 + 0002)
git -C .patch-work/underclass worktree add --detach ../underclass-variants HEAD~1    # 0001 only
git -C .patch-work/underclass-variants am "$PWD/scripts/compare-auto/cli-variant.patch"
# build the CLI binary there and copy it aside, then add the VS Code variant on top and build again:
git -C .patch-work/underclass-variants am "$PWD/scripts/compare-auto/vscode-variant.patch"
# `cargo build --release --locked` (inside `nix develop --no-pure-eval`) for each, then:
python3 scripts/compare-auto/compare.py mock --cli <cli> --vscode <vscode> --hybrid <hybrid> > mock.json
python3 scripts/compare-auto/compare.py live --cli <cli> --vscode <vscode> --hybrid <hybrid> > live.json  # gh auth token
```
