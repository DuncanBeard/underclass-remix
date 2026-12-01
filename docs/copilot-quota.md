# Copilot quota snapshots (patch 0003): spec

Copilot reports the account's quota on its API responses, and underclass ignores it today. This
change records those **snapshots**. It shows the latest one per account in utop and the web UI. It
stops sending an account's metered models once its premium entitlement runs out and overage is not
allowed, and it keeps a history for `underclass stats quota`. It ships as
`third_party/underclass/0003-copilot-quota-snapshots.patch`, on top of 0001 and 0002 (auto
routing).

Work through the steps in order. Each ends on a completion criterion; a step is not done until its
criterion holds. Update this file as you go: answers in [Evidence](#evidence), decisions in
[Decisions](#decisions).

## Decisions

- **Overage policy defaults to `allow`** (owner, 2026-12-01). With `allow`, an account whose
  entitlement is used up keeps serving while Copilot permits overage (`ovPerm=true`). The opt-in
  `avoid` takes it out of rotation at its entitlement instead.
- **Patch content follows the remix convention**: the patch carries `src/` and `tests/` only, and
  `Cargo.lock` stays unchanged. The docs stay in this repository: this file and the README.
- **Snapshots come from response headers.** Polling Copilot for quota is out of scope, unless step 1
  shows that `copilot_internal/user` works with underclass's credential and the owner asks for it.
  Step 1 showed that it works; nobody has asked for polling, so it stays out of scope.
- **Cooling scope: metered models only** (owner, 2026-12-01). Step 1 found that basic models
  outlive the premium quota, so step 4 does not cool the whole account. When premium is used up
  and overage is not permitted, or under `avoid`, it cools each metered Copilot model on the
  account until `rst` through the per-model cooldown (`report_model_quota`). The account stays
  healthy and keeps serving its exempt models.
  - A model is exempt when every price in its `/models` `billing.token_prices` is zero, for
    example `gpt-4.1`, `gpt-4o`, `gpt-4o-mini`, and `gpt-5.6-luna-utility`.
  - A model with missing or unreadable billing counts as metered. That includes 0002's `auto`
    alias, so an exhausted account also stops taking `auto` requests.
  - Models outside the catalog are not cooled. Copilot decides those.
- **This is patch 0003.** Patch 0002 is auto routing, built in another session. It landed first, and
  this patch was rebased onto it.
- **Open: entitlement cooling does not lift before `rst`** (needs the owner). `report_model_quota`
  never shortens a cooldown. So if an admin raises the budget or permits overage mid-period, the
  metered models stay cooled until `rst`, even though the exempt models' responses show the new
  values. A restart lifts the cooling, because boot re-applies it only from the latest stored
  snapshot, and the new values are recorded at once as an exhaustion edge or a change. Lifting it
  early needs a way to tell entitlement cooldowns apart from other model cooldowns in the pool.

## Evidence

Phase 0 on 2026-11-30 used two credentials for one GitHub account: pi's VS Code `tid=` token on an
enterprise pay-as-you-go seat (`sku=copilot_access_pay_as_you_go`), and an opencode-client `gho_`
token from underclass's own device flow (client `Ov23li8tweQw6odWQebz`, scope `read:user`).

- Responses carry one header per metric. These were observed on `/v1/systemone` 200s:

  ```
  x-quota-snapshot-premium_interactions: ent=1000000&ov=0.0&ovPerm=true&rem=88.9&rst=2026-12-01T00%3A00%3A00Z&totRem=889735.4
  x-quota-snapshot-chat:                 ent=-1&ov=0.0&ovPerm=false&rem=100.0&rst=2026-12-01T00%3A00%3A00Z&totRem=-1
  x-quota-snapshot-completions:          ent=-1&ov=0.0&ovPerm=false&rem=100.0&rst=2026-12-01T00%3A00%3A00Z&totRem=-1
  ```

  - The value is form-encoded. `rst` is a percent-encoded RFC 3339 instant: the period reset, the
    first of the month at 00:00 UTC.
  - `ent` is the entitlement and `totRem` the amount remaining. Their unit is undocumented.
  - `-1` in `ent` and `totRem` means unlimited.
  - `rem` matches `totRem / ent * 100`, truncated to one decimal: `889735.4` gave `88.9`.
  - `ov` is overage used, and `ovPerm` is whether overage is allowed.
- **Presence.** The headers came back only when the request carried `X-GitHub-Api-Version`, which
  underclass always sends (`2026-06-01`). They were absent on `GET /models` even with that header.
  Both credentials for the account saw identical values.
- **Burn.** About 10 classifier calls did not move `totRem`. It fell 891008.7 → 889735.4 over about
  40 minutes while a pi session ran on `github-copilot/claude-opus-5.5`, which suggests chat
  consumes it.
- **Unknown until step 1** (answered below):
  - whether chat, responses, `/v1/messages`, streamed responses, and 4xx/429 errors carry the
    headers;
  - what one chat call costs;
  - whether `/models` still reports per-model `billing` (`is_premium`, `multiplier`). Its
    `warning_message` says "model multipliers no longer apply" under usage-based billing.

Step 1 on 2026-12-01 used underclass's own credential and request headers. The token came from
its device flow (client `Ov23li8tweQw6odWQebz`, scope `read:user`) and stayed in memory. The
headers were `X-GitHub-Api-Version: 2026-06-01`, the opencode user agent, `x-initiator`, and
`Openai-Intent`. The account reports `copilot_plan: enterprise`,
`access_type_sku: copilot_enterprise_seat_quota`, and `token_based_billing: true`.

- **Which responses carry the headers.**

  | Request | Status | Snapshot headers |
  |---|---|---|
  | `POST /chat/completions` (`gpt-4.1`, `claude-haiku-4.5`) | 200 | all three |
  | the same with `stream: true` | 200, `text/event-stream` | all three |
  | `POST /responses` (`gpt-5.6-luna-utility`), plain and streamed | 200 | all three |
  | `POST /v1/messages` (`claude-haiku-4.5`) | 200 | all three |
  | `POST /chat/completions` with an invalid body (`invalid_request_body`) | 400 | none |
  | `POST /chat/completions` with an unknown model (`model_not_supported`) | 400 | none |
  | `GET /models` | 200 | none |

  - A 429 was not provoked, because no cheap way to provoke one exists.
  - Copilot answers `/v1/chat/completions` with 404 and serves chat only at `/chat/completions`.
    underclass strips `/v1` before going upstream, so it calls the working path.
    `/v1/responses` and `/v1/messages` also work.
- **Cost of one cheap call.** Too small to see, and the header lags.
  - `totRem` stayed at 996233.7 across 12 calls in 6 s: 3 to `gpt-4.1`, 3 to
    `claude-haiku-4.5`, the streams, and the 400s. It was still 996233.7 on calls 72 s and 4
    minutes later, while other sessions kept using the account. Then, at 16:00:07 UTC, it read
    995735.3, a drop of 498.4. Between 15:34 and 15:52 UTC it had fallen from 997096.9.
  - So the header value updates in batches minutes apart, not once per call. One run gave a gap
    of at least 4 minutes 20 seconds.
  - Inference: if `totRem` uses the same unit as `token_prices`, an 8-token prompt with 1
    output token on `claude-haiku-4.5` costs 0.0013, below the value's 0.1 resolution. At
    100 input and 500 output per 1,000,000 tokens, that is 8 × 100 / 10⁶ + 500 / 10⁶.
  - A streamed `/responses` call also emits a `copilot_usage.token_details` event with a
    `cost_per_batch` for each token type.
- **Billing in `/models`.** All 41 entries carry `billing`, with no `is_premium` and no
  `multiplier`. No `warning_message` was present.
  - `billing.token_prices` holds a `batch_size` (1,000,000 tokens) and a `default` tier, and some
    models add a `long_context` tier. A tier has `input_price`, `output_price`, `cache_price`, and
    `cache_write_price`, and sometimes `cache_write_1h_price`, image prices, and `context_max`.
  - `billing.restricted_to` lists plans, and `billing.promo` describes a discount.
  - Every price is zero for `gpt-4.1`, `gpt-4o`, `gpt-4o-mini`, `gpt-3.5-turbo`,
    `gpt-4-o-preview`, `gpt-5.6-luna-utility`, their dated variants, the decision models, and the
    embeddings. Every other chat model has nonzero prices.
- **`copilot_internal/user`.** `GET https://api.github.com/copilot_internal/user` accepts the
  `gho_` token with both `Authorization: token` and `Bearer`, and returns `quota_snapshots`.
  - `premium_interactions` showed `entitlement` 1000000, `quota_remaining` 997096.8
    (`remaining` 997096), `percent_remaining` 99.7, `credits_used` 2999, `overage_permitted`
    true, `overage_count` 0, `unlimited` false, and `timestamp_utc`.
  - `chat` and `completions` are `unlimited: true`.
  - `quota_reset_date_utc` is `2027-01-01T00:00:00.000Z`. The header's `rst` also rolled from
    `2026-12-01` to `2027-01-01` that day, so the period is the calendar month.
  - `credits_used` (2999) does not equal entitlement minus remaining (2903.2). This is
    unexplained.
- **Cooling scope.** Basic models can still serve once premium is used up, though this is
  inferred rather than observed at exhaustion. `chat` and `completions` are unlimited, and the
  zero-price models draw nothing from `premium_interactions`. See the cooling-scope decision.

## Steps

### 1. Probe what Phase 0 left open

Probe live with underclass's own credential type. Repeat its device flow (client
`Ov23li8tweQw6odWQebz`, scope `read:user`) and keep the token in memory. The user approves the
device code in their own terminal. Print only statuses and `x-quota-snapshot-*` headers, never a
token. Each call is billed, so use the cheapest chat model in `/models` with `max_tokens: 1`.

Answer each question below:
1. Which of `/chat/completions`, `/responses`, `/v1/messages`, a `stream: true` response, a 400, and
   a 429 (if one can be provoked cheaply) carry the headers.
2. How much `totRem` drops across one cheap chat call.
3. Whether `/models` entries carry `billing` fields, and what they say.
4. Whether `GET https://api.github.com/copilot_internal/user` accepts the `gho_` token and returns
   `quota_snapshots`.

Done when: each question has an answer, with the date, in [Evidence](#evidence). Then answer the
**cooling scope** in [Decisions](#decisions): can basic models still serve once premium is used up?
If yes, step 4 must not cool the whole account. Record that and ask the owner before going further.

### 2. Parse snapshots (pure)

- Add a backend-agnostic `QuotaSnapshot` and its pure logic in a new `src/quota.rs`. Put Copilot's
  header parsing in a new `src/copilot_quota.rs`. New files keep the patch's hunks in files 0001
  already touches small.
- A snapshot holds:
  - the metric name;
  - the entitlement and the remaining amount, each `None` when unlimited;
  - the percent remaining;
  - the overage used and whether overage is permitted;
  - `resets_at_ms`;
  - `observed_at_ms`.
- The parser takes any header value. A header missing a required field yields no snapshot for that
  metric, unknown fields are ignored, and `-1` means unlimited.
- Unit tests use the three headers in [Evidence](#evidence) verbatim, plus malformed values.
- Hegel properties in `tests/properties.rs`:
  - the parser never panics on arbitrary strings;
  - formatting a snapshot and parsing it back yields the same snapshot.

Done when: the unit tests and properties pass and `cc-check format` is clean.

### 3. Show the latest snapshot

- Add a trait method to `provider::Backend`:
  `quota_snapshots(&self, headers: &HeaderMap, now_ms: i64) -> Vec<QuotaSnapshot>`, defaulting to
  none. Copilot implements it with the parser.
- Copilot's `observe_response` returns
  `{"quota": {<metric>: <snapshot>}, "observed_at": <ms>}` from the same parse. When a response
  carries no snapshot header it returns `None`, which keeps the previous observation.
- In utop, `top.rs`'s `quota()` replaces Copilot's `"unknown"` with `premium 88.9% · resets 4d`.
  Append `· seen 2h ago` when the observation is older than 15 minutes, because snapshots update
  only with traffic. Use the `quota-color-severity` bands on the premium percent and widen that
  contract to Copilot. With no observation, show `waiting…` in the muted color.
- The web UI's `formatQuota` renders the premium percent for Copilot observations.

Done when: a unit test covers the utop text and color for fresh, stale, missing, and exhausted
snapshots, and an e2e test shows the observation in `/admin/api/state` after a mock response that
carries the headers.

### 4. Cool an account's metered models at its entitlement

- Step 1 found that basic models outlive the premium quota, so this step cools models, not the
  account (see [Decisions](#decisions)). When premium `remaining <= 0` and overage is not
  permitted, Copilot reports `resets_at_ms` through a model-scoped hook. Under the `avoid` policy it
  reports `resets_at_ms` whenever `remaining <= 0`. `proxy::observe_response` then cools every
  metered model in the catalog on that account through `report_model_quota`. Copilot does not
  implement the account-scoped `exhausted_until_ms`.
- Configuration: `copilot_overage = "allow" | "avoid"` in `FileConfig`, overridden by
  `UNDERCLASS_COPILOT_OVERAGE`, defaulting to `allow`. Pass it into `CopilotBackend`, and update
  every `CopilotBackend { … }` literal, 0001's included.

Done when: e2e tests cover all four cases:
- `totRem=0&ovPerm=false` cools the account's metered models until `rst`, and its exempt models
  still serve;
- `ovPerm=true` under `allow` leaves them serving;
- `ovPerm=true` under `avoid` cools them;
- the 429 a fully cooled pool returns names the reset time.

### 5. Keep a history

- Add a table `quota_snapshots`: account id, backend, metric, `ts`, and the snapshot fields, with an
  index on `(account_id, metric, ts)`. Create it with `CREATE TABLE IF NOT EXISTS` in `schema()`.
  Writes go through immediately (ADR 0005).
- A pure `should_record(last_recorded, next)` decides each write:
  - it records the first snapshot of a metric;
  - it records a period rollover (`resets_at_ms` changed);
  - it records an exhaustion edge (`remaining <= 0` flips);
  - it records any other change once 60 s have passed since the last recorded row;
  - it never records an unchanged value.
  - Unlimited metrics get one row per period.
- Hegel properties:
  - the first snapshot is always recorded;
  - every rollover and every exhaustion edge is recorded;
  - an unchanged value is never recorded twice in a row;
  - consecutive rows of one metric less than 60 s apart differ by a rollover or an edge.
- `proxy::observe_response` calls `quota_snapshots`, `should_record`, and the store. The
  last-recorded snapshot per `(account, metric)` lives in `AppState`, seeded from the store at boot
  so a restart writes no duplicate.
- Before this step, a burst of changes within 60 s leaves its final value unwritten. So the stats
  maintenance tick (`STATS_TICK` in `main.rs`, `stats_api::maintain`) writes each metric's latest
  observed value when it is newer than its last row.
- `maintain` prunes the table with the same `stats_retention_days`. Widen the `stats-retention`
  contract to cover it.

Done when: the properties pass, and an e2e test shows that two identical responses write one row, a
changed value within 60 s waits for the tick, a rollover writes immediately, and pruning removes old
rows.

### 6. Report

- Add `GET /admin/api/quota?since=<duration>&account=<id or label>`, gated by the UI token like
  `/admin/api/stats`. For each account and limited metric, it returns:
  - the latest snapshot;
  - the series since `since`;
  - the burn per day within the current period;
  - the projected exhaustion;
  - the reset.
- Add `underclass stats quota [--since 30d] [--json]` as a `StatsCommand` beside `ImportCodex`, a
  table per account and metric. It uses the admin API like `underclass stats`.
- Projection is a pure `project_exhaustion(series, now_ms)`: linear burn over the current period's
  samples. It returns no projection with fewer than two samples or no burn, and reports "after
  reset" when the projection falls past `resets_at_ms`. Hegel properties:
  - the projection is never earlier than `now`;
  - it is absent when burn ≤ 0;
  - a faster burn never projects later.

Done when: the properties pass, the CLI renders a seeded store (unit test on the formatting), and
`--json` matches the API.

### 7. Ship it in the remix

1. Build the patch the remix way (`AGENTS.md`, "Changing underclass"): `scripts/refresh-patches.sh`,
   then commit on `remix` on top of 0001 and 0002. Run upstream's `cargo fmt --check` and
   `cargo test --locked` there, then `scripts/refresh-patches.sh --export`. Bump `revision` in
   `nix/publish.json`.
2. Add a black-box check `checks.<system>.quota-snapshots`, beside `system-one`, with a negative
   control against `underclass-unpatched`.
   - Its mock Copilot sends `x-quota-snapshot-*` headers on POST responses.
   - It asserts the observation in `/admin/api/monitor`, deduplicated rows in `quota_snapshots`,
     cooling at `totRem=0&ovPerm=false`, and `underclass stats quota --json`.
   - The probe reports every assertion, not just the first failure, and the negative control
     requires each assertion to fail on stock. This is the gap `docs/pending-work.md` item 7 records
     for the System One probe.
3. Add a row for 0003 to the README's "What the patches add" table.

Done when: `nix flake check` passes locally (except the VM test, which needs KVM), CI is green, and
the committed patches equal a fresh export.

### 8. Upstream branch (superseded)

This step no longer applies. AGENTS.md makes upstream read-only (2026-12-01): the change ships here
as a patch and stays here, with no fork, no upstream pull request, and no upstream issue.

## Contracts

Add or widen these `@cc` contracts, `owner:ghuntley`, on the narrowest declaration:

| ID | Obligation |
|---|---|
| `copilot-quota-header-parse` | Never panics; a missing required field yields no snapshot for that metric; `-1` is unlimited. |
| `copilot-entitlement-cooling` | Cools every metered model on the account until `rst` exactly when premium is used up and overage is not permitted, or under `avoid`; exempt (zero-price) models keep serving; the default policy is `allow`. |
| `quota-snapshot-recording` | The `should_record` rules in step 5. |
| `quota-snapshot-persistence` | Each recorded snapshot is written through; a restart writes no duplicate; the tick flushes unwritten latest values. |
| `quota-projection` | The projection rules in step 6. |
| `quota-color-severity` (widen) | Applies to Copilot's premium percent. |
| `stats-retention` (widen) | Also prunes `quota_snapshots`. |

Snapshot values carry no credentials, so they may be logged and stored. Account identity in logs
still goes through `logging.rs`.

## Done when

`0003-copilot-quota-snapshots.patch` is on `main` with CI green, its probe and negative control
pass, and the image built from it shows Copilot quota in `utop`. When that is true, delete item 8
in `docs/pending-work.md`, and keep this file as the design record.
