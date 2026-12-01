#!/usr/bin/env python3
"""A Copilot upstream for comparing underclass builds: a scripted mock, or a logging tap.

    upstream.py mock [--port N]            fake Copilot with real-world latencies
    upstream.py tap  [--port N]            forward to https://api.githubcopilot.com, logging calls

Either way every call is logged (method, path, status, start/end, request model, whether a
`Copilot-Session-Token` was sent, and a short id for that token) and served at GET /__calls.
POST /__reset clears the log. No credential, header value, or body is ever logged.
"""
import argparse, collections, hashlib, http.client, http.server, json, ssl, sys, threading, time

LOG, LOCK = [], threading.Lock()
LIVE_MEDIAN_LATENCY_MS = {"session": 180, "intent": 230, "models": 250, "chat": 450}
SCENARIO_DEFAULTS = {
    "session_lifetime_s": 3600,
    "revoke_first_for": [],
    "unsupported_for": [],
    "selected": "gpt-auto-pick",
}
CONFIG = {"latency_ms": LIVE_MEDIAN_LATENCY_MS, **SCENARIO_DEFAULTS}

IssuedSession = collections.namedtuple("IssuedSession", "bearer expires")


class MockSessions:
    def __init__(self):
        self.reset()

    def reset(self):
        self.by_token = {}
        self.count_by_bearer = {}
        self.revoked_bearers = set()


MOCK_SESSIONS = MockSessions()


def token_id(value):
    return hashlib.sha256(value.encode()).hexdigest()[:6] if value else None


def record(entry):
    with LOCK:
        LOG.append(entry)


AVAILABLE = ["gpt-auto-alt", "gpt-auto-pick", "gpt-auto-vision"]
MockModel = collections.namedtuple("MockModel", "id vendor endpoints vision")
MODELS = [
    MockModel("gpt-auto-alt", vendor="Anthropic", endpoints=["/chat/completions", "/v1/messages"], vision=False),
    MockModel("gpt-auto-pick", vendor="OpenAI", endpoints=["/chat/completions", "/responses"], vision=False),
    MockModel("gpt-auto-vision", vendor="OpenAI", endpoints=["/chat/completions", "/responses"], vision=True),
    MockModel("gpt-direct", vendor="OpenAI", endpoints=["/chat/completions", "/responses"], vision=False),
]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _reply(self, status, payload, content_type="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _control(self):
        if self.path == "/__calls":
            with LOCK:
                self._reply(200, list(LOG))
            return True
        if self.path == "/__reset":
            with LOCK:
                LOG.clear()
            self._reply(200, {"ok": True})
            return True
        if self.path == "/__config":
            CONFIG.update(json.loads(self._body() or b"{}"))
            self._reply(200, CONFIG)
            return True
        return False

    def do_GET(self):
        if self._control():
            return
        self.handle_call("GET", b"")

    def do_POST(self):
        if self._control():
            return
        self.handle_call("POST", self._body())

    def handle_call(self, method, raw):
        started = time.time()
        try:
            model = json.loads(raw).get("model") if raw else None
        except Exception:
            model = None
        session = self.headers.get("Copilot-Session-Token")
        entry = {
            "method": method,
            "path": self.path,
            "model": model,
            "session": token_id(session),
            "has_body": bool(raw),
            "start": started,
        }
        status, extra = self.serve(method, raw, session)
        entry.update(status=status, end=time.time(), **extra)
        record(entry)


class Mock(Handler):
    def serve(self, method, raw, session):
        lat = CONFIG["latency_ms"]
        bearer = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        path = self.path
        if path == "/models":
            time.sleep(lat["models"] / 1000)
            data = [
                {
                    "id": m.id, "name": m.id, "vendor": m.vendor, "supported_endpoints": m.endpoints,
                    "capabilities": {"type": "chat", "supports": {"tool_calls": True, "vision": m.vision},
                                     "limits": {"max_context_window_tokens": 400000,
                                                "max_prompt_tokens": 272000, "max_output_tokens": 128000}},
                }
                for m in MODELS
            ]
            self._reply(200, {"data": data})
            return 200, {}
        if path == "/models/session/intent":
            time.sleep(lat["intent"] / 1000)
            self._reply(200, {"predicted_label": "needs_reasoning", "confidence": 0.9,
                              "chosen_model": "gpt-auto-vision",
                              "candidate_models": ["gpt-auto-vision", "gpt-auto-pick"]})
            return 200, {}
        if path == "/models/session":
            time.sleep(lat["session"] / 1000)
            if bearer in CONFIG["unsupported_for"]:
                self._reply(404, b"404 page not found", "text/plain")
                return 404, {}
            if session and (session not in MOCK_SESSIONS.by_token or raw):
                self._reply(401, b"Invalid session token", "text/plain")
                return 401, {}
            n = MOCK_SESSIONS.count_by_bearer.get(bearer, 0) + 1
            MOCK_SESSIONS.count_by_bearer[bearer] = n
            token = f"sess-{bearer}-{n}"
            expires = int(time.time()) + CONFIG["session_lifetime_s"]
            MOCK_SESSIONS.by_token[token] = IssuedSession(bearer, expires)
            self._reply(200, {"available_models": AVAILABLE, "selected_model": CONFIG["selected"],
                              "session_token": token, "expires_at": expires,
                              "discounted_costs": {m: 0.1 for m in AVAILABLE}})
            return 200, {"issued": token_id(token)}
        if path in ("/chat/completions", "/responses"):
            body = json.loads(raw or b"{}")
            model = body.get("model")
            if model == "auto":
                self._reply(400, {"error": {"code": "model_not_supported"}})
                return 400, {}
            if session:
                info = MOCK_SESSIONS.by_token.get(session)
                revoked = (info and info.bearer in CONFIG["revoke_first_for"]
                           and info.bearer not in MOCK_SESSIONS.revoked_bearers)
                if revoked:
                    MOCK_SESSIONS.revoked_bearers.add(info.bearer)
                if not info or revoked or info.expires < time.time():
                    self._reply(401, b"Invalid auto-mode selector", "text/plain")
                    return 401, {}
                if model not in AVAILABLE:
                    self._reply(400, {"error": {"message": "Requested model not available for session"}})
                    return 400, {}
            time.sleep(lat["chat"] / 1000)
            usage = {"input_tokens": 13, "output_tokens": 5}
            if path == "/chat/completions":
                payload = {"model": model, "choices": [{"message": {"content": "OK"}}],
                           "usage": {"prompt_tokens": 13, "completion_tokens": 5}}
            else:
                payload = {"model": model, "status": "completed", "output_text": "OK", "usage": usage}
            self._reply(200, payload)
            return 200, {}
        self._reply(404, b"404 page not found", "text/plain")
        return 404, {}


class Tap(Handler):
    CONTEXT = ssl.create_default_context()

    def serve(self, method, raw, session):
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in ("host", "content-length", "connection", "accept-encoding")}
        upstream = http.client.HTTPSConnection("api.githubcopilot.com", context=self.CONTEXT, timeout=120)
        upstream.request(method, self.path, body=raw or None, headers=headers)
        response = upstream.getresponse()
        self.send_response(response.status)
        passthrough = [(k, v) for k, v in response.getheaders()
                       if k.lower() not in ("transfer-encoding", "content-length", "connection")]
        for k, v in passthrough:
            self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        first_byte = None
        extra = {}
        while True:
            chunk = response.read1(65536)
            if not chunk:
                break
            if first_byte is None:
                first_byte = time.time()
            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.flush()
            if self.path == "/models/session" and response.status == 200:
                try:
                    extra["issued"] = token_id(json.loads(chunk).get("session_token"))
                except Exception:
                    pass
        self.wfile.write(b"0\r\n\r\n")
        upstream.close()
        extra["first_byte"] = first_byte
        return response.status, extra


def serve(mode, port):
    handler = Mock if mode == "mock" else Tap
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["mock", "tap"])
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    server = serve(args.mode, args.port)
    print(server.server_address[1], flush=True)
    threading.Event().wait()
