# Copilot auto mode (research, 2026-12-01)

How GitHub Copilot's own clients use the "Auto" model, what the API returns, and how
`third_party/underclass/0002-copilot-auto-mode.patch` combines them. The patch takes the model
choice from the CLI and the session handling from VS Code. Each was measured against the other in
[copilot-auto-comparison.md](copilot-auto-comparison.md).

## Sources

- **VS Code Copilot Chat**, [microsoft/vscode-copilot-chat](https://github.com/microsoft/vscode-copilot-chat)
  at `5863f5a` (2026-05-20):
  - `src/platform/endpoint/node/automodeService.ts`: session tokens and model selection.
  - `src/platform/endpoint/node/autoChatEndpoint.ts`: the `auto` pseudo-model and its request header.
  - `src/platform/endpoint/node/routerDecisionFetcher.ts`: the optional prompt router.
- **`@vscode/copilot-api` 0.5.2**, which defines the URLs:
  - `capiAutoModelURL` = `{capi}/models/session`
  - `capiModelRouterURL` = `{capi}/models/session/intent`
  - `capiAutoURL` = `{capi}/auto` (not used by the code above)
- **GitHub Copilot CLI 1.0.48**, the JavaScript bundle `app.js`: `createModelSession` and the
  auto-mode session manager. In 1.0.117 the same logic lives in the native runtime
  (`src/runtime/src/model/auto_mode_session.rs`), where only the log strings can be read. One of
  them is "Complementary auto session acquired: parent_model=…", for subagents.
- **Live probes on 2026-12-01** against `api.githubcopilot.com`, with two credentials:
  1. the GitHub CLI's OAuth token (`gho_`), used directly as the bearer with underclass's Copilot
     headers. This has the same shape as underclass's own credential (ADR 0011).
  2. pi's VS Code Copilot token (`tid=`), with VS Code editor headers.

  The probe scripts printed only statuses, non-secret headers, and response fields. No token was
  printed or stored.

## Wire protocol

**Acquire** a session: `POST {copilot-api-base}/models/session` with the account's bearer and this
body:

```json
{"auto_mode": {"model_hints": ["auto"]}}
```

The live response, with the token elided:

```json
{
  "available_models": ["mai-code-2-flash"],
  "selected_model": "mai-code-2-flash",
  "session_token": "<462 chars>",
  "expires_at": 1796131708,
  "discounted_costs": {"mai-code-2-flash": 0.1}
}
```

- `expires_at` is in epoch seconds, one hour ahead.
- `discounted_costs` is the fraction taken off each model's price.
- VS Code's response type has no `selected_model` field. The CLI reads it.

**Use** the session: send the request with `"model": <selected_model>` and the header
`Copilot-Session-Token: <session_token>`.

**Refresh** it: post to `/models/session` again, with `Copilot-Session-Token: <current token>` and
no body. The CLI does this. The answer is a new token and a new expiry.

## How the clients differ

| | Copilot CLI 1.0.48 | VS Code Copilot Chat | underclass (patch 0002) |
|---|---|---|---|
| Session scope | one per CLI session | one per conversation, with a reserve session prefetched per chat location | one per account and sticky key (prompt cache key or `session-id`), up to 1,024, least recently used evicted. Each account also holds a reserve session, as in VS Code |
| Model | `selected_model` | the first `available_models` entry it knows an endpoint for, preferring the conversation's current provider, with a fallback when the request has an image | `selected_model` (else the first available), kept for the conversation while the session offers it. When `GET /models` says that model can't serve the client's endpoint or an image, the first offered model that can |
| Refresh | when less than 5 minutes remain: post the token back without a body | when less than 5 minutes remain and the session has been used: acquire again | post the token back, in the background for sessions in use (every 60 s), or on the request path for a session that went stale unused |
| Refresh failure | 401: acquire a new session. 404: unsupported. Anything else: keep the old token until it expires | the fetch fails | as the CLI. An expired token is never reused |
| Concurrent requests | each acquires its own session | one fetch per conversation | one fetch per conversation |
| Prompt router | none | `POST /models/session/intent` with the prompt, `available_models`, and turn signals, a 1 s timeout, and the session token. Panel chat only, behind an experiment flag | not used: about 230 ms per first turn, and it never changed the model live |
| Header on requests | only when the body's model is the session's model | on every request through the auto endpoint | only on requests that asked for `auto` |

## Live results

| Request | Result |
|---|---|
| acquire, `gho_` bearer, underclass headers | **200**, the session above |
| acquire, `tid=` token, underclass headers (no `Copilot-Integration-Id`) | 403 `token not authorized for this integration` |
| acquire, `tid=` token, VS Code headers | 200, the same models |
| refresh: session token header, no body | 200, a **new** token and expiry |
| refresh with an unknown token | 401 `Invalid session token` (text/plain) |
| `GET /models` | 41 models, **no `auto` entry**. `mai-code-2-flash` lists `supported_endpoints: ["/chat/completions", "/responses"]` |
| `/responses`, selected model, session token | 200, `copilot_usage.total_nano_aiu` 171,000 |
| `/responses`, selected model, no session token | 200, 190,000. The 10% discount applies only with the session |
| `/chat/completions`, selected model, with or without the session | 400 `no_available_model_endpoints` for this credential |
| `"model": "auto"` literally, no session | 400 `model_not_supported` |
| `"model": "auto"` or another model, with a session | 400 `Requested model not available for session` |
| selected model, unknown session token | **401** `Invalid auto-mode selector` |

## Consequences for underclass

1. **Routing.** `auto` is a catalog entry on Copilot only. `fetch_catalog` adds it when the account
   is granted a session, so an unknown-model fallback never sends `auto` to Codex. Its limits are the
   smallest of the listed models the session admits. The live catalog's smallest model has a 16k
   context, which would make clients compact far too early.
2. **Resolution.** A new `Backend::prepare_request` hook runs once per attempt. It takes the
   conversation's session, or the account's reserve for a new conversation. It refreshes the
   session if it has gone stale. Then it chooses the model, rewrites `model`, and adds
   `Copilot-Session-Token`. System One requests are left alone. At boot, `CopilotBackend::warm_up`
   fetches each account's reserve and model list, so the first conversation waits for neither.
   Every session a request is prepared with is then kept hot in the background, including one it
   acquired or refreshed itself. A session that keep-hot renewed is not renewed again until a
   request uses it.
3. **Failures.** A refused session cools only `auto` on that account, the way System One refusals
   do. A 404 or 403 is not a reason to call the credential bad. A network error or 5xx counts as
   transient.
4. **A token Copilot stops honouring** comes back as a 401 on the chat request.
   `Backend::request_rejected` drops the session before the proxy's one same-account retry, so the
   retry acquires a new session instead of marking the account `auth_error`. A concurrent request
   in the same conversation that read the session before the drop does not store it back.
5. **Accounting and logging.** Usage rows, logs, and the request ring buffer record the model that
   answered. Model cooldowns stay on `auto`, which is what the pool routes by. The resolution is
   also logged as `request.model_resolved` and `copilot.auto_selected` (with the reason: `server`,
   `continuity`, `endpoint_override`, or `vision_override`). Session tokens and bearers are never
   logged. Bearers are held in a `Bearer` type whose `Debug` prints `<redacted>`, and the `Debug`
   output of `AutoSession` redacts its session token.

## Live verification (2026-12-01)

A local server built from the first version of the patch (CLI policy), with the `gho_` token as its
only Copilot account:

| Check | Result |
|---|---|
| `/v1/models` | `auto`, 1,050,000 context / 922,000 input / 128,000 output (from `mai-code-2-flash`), `owned_by: underclass-copilot` |
| `/v1/responses`, `auto`, twice in one conversation | `mai-code-2-flash`, "OK", 171,000 nano AIU each (discounted). The second request was a `StickyHit` |
| `/v1/responses`, `auto`, streamed, a new conversation | `response.completed`, model `mai-code-2-flash` |
| `/v1/chat/completions`, `auto` | upstream 400 `no_available_model_endpoints` passed through. The account stays healthy |
| server log | `request.model_resolved auto -> mai-code-2-flash` with the account label. No OAuth token or session token |

The final patch, the same way:

| Check | Result |
|---|---|
| `/v1/responses`, `auto`, twice in one conversation | 200 for both. Usage rows show `mai-code-2-flash`, 10 and 5 tokens, `completed` |
| log | `copilot.auto_selected mai-code-2-flash server`, `request.model_resolved auto -> mai-code-2-flash`. No token |
| proxy overhead, 12 new conversations | 5 ms median (9 ms p90), against 193 ms for the CLI policy and 4 ms for a direct model request |
| 4 concurrent first requests in one conversation, twice | one session each time (the CLI policy: four) |

## Open points

- **The router** (`/models/session/intent`) is not used. VS Code only enables it behind an
  experiment flag.
- **Chat completions.** If Copilot's pick isn't served on `/chat/completions` for underclass's
  credential, as happened live, the client gets the upstream 400. The override can't help:
  `/models` says the model serves both endpoints, and the session offers no other model. This
  matches requesting `mai-code-2-flash` directly.
- **Credential.** All live runs used the GitHub CLI's OAuth token with underclass's headers, not
  a token from underclass's own device flow.
- **Second 401.** A second 401 within one request still marks the account `auth_error`, as for any
  other model.
- **Every account refused.** When every account refuses a session, the client gets the pool's
  `429` with `Retry-After` (the model cooldown), not the 502 that explains why.
- **Boot calls.** Boot makes two calls for the catalog and two more to warm up (the reserve and the
  model list). The catalog's session could become the reserve.
- **No Nix probe yet.** Stock upstream would route `auto` to Codex, so a black-box probe assertion
  can be negative-controlled.
