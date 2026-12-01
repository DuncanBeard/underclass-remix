# Copilot System One: Microsoft-Decision-1 (research, 2026-11-30)

What the GitHub Copilot API's classifier ("decision") models are, how they are called, and what that
means for underclass. These findings back `third_party/underclass/0001-system-one-surface.patch`
(proposed upstream with its ADR, "System One classifier surface").

## Sources

- pi 1.6.0 (`@earendil-works/pi-coding-agent`): `docs/models.md#use-classifier-models`,
  `docs/codemode.md#classify`, and the bundled `typesafe-system-one` transport
  (`dist/bundle/chunks/typesafe-system-one-*.js`, `chunk-RCNEHRMW.js`) and `github-copilot`
  catalog entry.
- Live probes on 2026-11-30 against `api.githubcopilot.com` and `api.enterprise.githubcopilot.com`
  with two credentials:
  1. pi's Copilot login: a VS Code Copilot app user token (`ghu_`) exchanged at
     `api.github.com/copilot_internal/v2/token` for a `tid=` Copilot token on a pay-as-you-go
     enterprise seat.
  2. **underclass's own credential shape**: an opencode OAuth app token (`gho_`, client
     `Ov23li8tweQw6odWQebz`, scope `read:user`) from the same device flow underclass runs, used
     directly as the bearer (ADR 0011).

  The probe scripts printed only statuses, non-secret headers, and response bodies. No token was
  printed or stored.

## What the model is

A classifier, not a chat model. It answers typed questions about a JSON `state`: pick one of several
choices, give a score on an ordered scale, or answer yes or no, each with probabilities. pi lists it
as `github-copilot/microsoft-decision-1`: text input only, a 32,768-token context, and a price of
$0.042 per million input tokens.

`GET /models` lists it, and its siblings, with `capabilities.type: "decisions"`:

| id | `supported_endpoints` | `preview` | vendor |
|---|---|---|---|
| `microsoft-decision-1` | `/v1/systemone` | true | Experimental |
| `microsoft-decision-1-1` | `/v1/systemone` | false | Microsoft |
| `gpt-6-luna-decisions` | `/v1/decisions` (OpenAI Decisions API, a different wire format) | false | OpenAI |

These entries have no `capabilities.limits` and no `tool_calls` support, so underclass's
`parse_models_response` already leaves them out of the chat catalog and `/v1/models`.

## Wire protocol (System One)

`POST {copilot-api-base}/v1/systemone`, JSON in, JSON out, not streamed.

Request:

```json
{
  "model": "microsoft-decision-1",
  "state": { "message": "The change works, thanks." },
  "questions": {
    "approved":  { "type": "noul", "instructions": "Does the user approve of the result?",
                   "criteria": { "true": "Approval", "false": "No approval" } },
    "sentiment": { "type": "choice", "instructions": "How does the user feel about the product?",
                   "criteria": { "positive": "Satisfied or happy", "negative": "Unhappy or frustrated", "neutral": "Neither" } },
    "urgency":   { "type": "score", "instructions": "How urgently does this need a reply?",
                   "criteria": ["no reply needed", "reply this week", "reply today"] }
  }
}
```

A yes/no question travels as `"type": "noul"`. Sending `"bool"` is rejected.

Response (`200`, `application/json`):

```json
{
  "model": "microsoft-decision-1.1",
  "answers": {
    "approved":  { "type": "noul", "noul": 0.99969 },
    "sentiment": { "type": "choice", "choice": "positive", "confidence": 0.977,
                   "probabilities": { "negative": 0.002, "neutral": 0.014, "positive": 0.984 } },
    "urgency":   { "type": "score", "score": 0.049, "confidence": 0.934,
                   "legend": { "0": "no reply needed", "1": "reply this week", "2": "reply today" },
                   "probabilities": { "0": 0.956, "1": 0.039, "2": 0.005 } }
  },
  "usage": { "input_tokens": 123, "output_tokens": 3 }
}
```

- `microsoft-decision-1` and `microsoft-decision-1-1` both answer as `microsoft-decision-1.1`, with
  identical outputs.
- Latency was 140 to 270 ms per call.
- `usage.input_tokens` / `usage.output_tokens` match the field names of the OpenAI Responses usage
  object.

## Authentication and headers

| Credential | Host | Headers | `/v1/systemone` |
|---|---|---|---|
| opencode `gho_`, direct bearer (underclass today) | `api.githubcopilot.com` | underclass's current Copilot headers | **200** |
| opencode `gho_` | `api.githubcopilot.com` | only `User-Agent` | 200 |
| opencode `gho_` | `api.githubcopilot.com` | underclass's + `Copilot-Integration-Id: vscode-chat` | 200 |
| VS Code `tid=` token | either host | VS Code editor headers | 200 |
| VS Code `tid=` token | either host | underclass's headers, no `Copilot-Integration-Id` | 403 `token not authorized for this integration` |
| VS Code `ghu_`, direct bearer | either host | any | 401 |

underclass needs no token exchange, no new client ID, and no extra headers. ADR 0011's credential
model holds.

## Paths

- `/v1/systemone` works. Plain `/systemone` returns `404 page not found` on every host, credential,
  and header combination.
- pi 1.6.0's System One transport builds `new URL("systemone", baseUrl + "/")`. Its built-in
  `github-copilot` entry uses `baseUrl: https://api.individual.githubcopilot.com`, so it calls
  `/systemone` and fails with 404. Running pi's own bundled transport confirmed this; the same call
  succeeds when `baseUrl` ends in `/v1`. A pi client pointed at `http://<underclass>/v1` therefore
  calls `/v1/systemone`.

## Errors

Error bodies come back as `text/plain`, even when they are JSON.

| Case | Status | Body |
|---|---|---|
| unknown model | 400 | `{"error":{"message":"The requested model is not supported.","code":"model_not_supported","param":"model","type":"invalid_request_error"}}` |
| chat model on `/v1/systemone` | 400 | `{"error":{"message":"Model is not supported for this request.","code":"model_not_supported",...}}` |
| decision model on `/chat/completions` | 400 | same as above |
| `bool` instead of `noul` | 400 | `{"error":{"message":"The model provider rejected the request.","code":"upstream_request_rejected"}}` |
| `model` omitted, or empty `questions` | 400 | `Bad Request` |
| no `Authorization` | 400 | `bad request: missing required Authorization header` |
| malformed bearer (not a Copilot token shape) | 400 | `bad request: Authorization header is badly formatted` |
| token Copilot does not accept, for example a GitHub `ghu_` token as a direct bearer | 401 | `unauthorized: token authentication failed` |
| token from another integration | 403 | `token not authorized for this integration` |

The 400 and 401 rows above were observed on 2026-12-01. The 400 body is the same on `/v1/systemone`,
`/chat/completions`, and `/responses`. The 401 body is the same on `/v1/systemone` and
`/chat/completions`, so it says the token is bad everywhere, not that it may not use the classifier.

Not observed: the refusal an account without access to the model gets (for example Copilot Free, or
an org policy that disables preview models).

## Other behavior

- **Key order changes answers.** The same `state` keys in a different order gave
  `approved` 0.99607 vs 0.99702 and `sentiment.confidence` 0.962 vs 0.941. A proxy must forward the
  body byte for byte. underclass's `serde_json` has no `preserve_order`, so re-serializing sorts
  object keys.
- `"stream": true` is ignored: the response is still a single JSON body.
- **Images are read.** Image `assets` on the text-only model are accepted (`200`) and change the
  answers. On 2026-12-01 a 16×16 red PNG moved a "red square?" `noul` from 0.004 to 0.309 and
  `input_tokens` from 81 to 94.
- **Image headers change nothing.** underclass adds `Copilot-Vision-Request: true` to every Copilot
  request whose body has an `image`-typed object, and System One `assets` entries are such objects.
  underclass also drops client headers, so pi's `TypeSafe-Danger-Zone-Images: true` never reaches
  Copilot. On 2026-12-01 one image request went out with the vision header, with pi's header, with
  both, and with neither. All four got the same status, answers, and usage, and the quota snapshot
  did not move. The snapshot reports `rem` as a percentage with one decimal of 1,000,000 premium
  interactions, so it cannot show a single request. These calls used pi's VS Code token and editor
  headers, not underclass's opencode token.
- **Quota.** With `X-GitHub-Api-Version` set, responses carry `x-quota-snapshot-*` headers.
  `premium_interactions` `totRem` did not change across about 10 classifier calls, so on this plan
  classifier calls do not consume premium requests.

## Consequences for underclass

1. A separate request surface (ADR 0024 pattern): only Copilot serves it, and the upstream path is
   `/v1/systemone`.
2. No catalog entry is needed. A model missing from every catalog falls back to the surface's only
   backend, Copilot, and the decision models stay out of `/v1/models`.
3. Bodies on this surface must be forwarded verbatim.
4. A request is not a stream because its body says `"stream": true`; only the upstream content type
   counts.
5. Token accounting works unchanged through the Responses usage field names.
6. A refusal on this surface must not take the account out of chat rotation, because the shape of a
   not-entitled refusal is unknown. The exception is `unauthorized: token authentication failed`,
   which Copilot returns for a bad token on chat and System One alike. That body marks the account
   `auth_error` on System One as it does on chat.
7. When Copilot refuses the classifier on every System One account, the client gets the pool's
   `429` `quota_exhausted`, not Copilot's 401 or 403. The request that met the refusal gets it,
   and so does every request until the model cooldown ends. `Retry-After` is set to that end
   (`copilot_cooldown_secs`, 30 minutes by default). The patch keeps the 429. Requests during the
   cooldown never reach Copilot, so they have no refusal to relay, and relaying it on one request
   only would give one pool state two error shapes. `Retry-After` is when the pool next asks
   Copilot, and upstream answers Anthropic's model-scoped cooldown the same way. The operator still
   sees the refusal. Its usage row keeps Copilot's status, and the server logs `model_cooling` with
   the account label.

## Live verification (2026-11-30, commit 8c6bea4)

A throwaway server built from the System One change, with one Copilot account added through its
own device flow, against the real upstream:

| Check | Result |
|---|---|
| `POST /v1/systemone`, choice + score + `noul` questions | 200, the same answers as calling Copilot directly |
| `POST /systemone` (root alias) | 200, identical |
| `"stream": true` | 200, one JSON body; usage recorded, outcome `completed` |
| unknown model / `bool` instead of `noul` | upstream 400 (`model_not_supported` / `upstream_request_rejected`) relayed unchanged; account stays healthy |
| same `state` keys in two orders | answers equal to the direct-call answers for each order (0.99607… / 0.99702…), so the body reached upstream byte for byte |
| `/v1/models` | no decision models listed |
| usage rows | one per call: endpoint, `copilot`, model, tokens, outcome, sanitized error code, no cache key |
| pi 1.6.0's bundled System One transport, `baseUrl` `http://<underclass>/v1` and `http://<underclass>` | `stop` with answers and priced usage on both; a wrong proxy key gets 401 |
| server log | no proxy key, UI token, or OAuth token; requests logged `Unsticky` with the account label |
