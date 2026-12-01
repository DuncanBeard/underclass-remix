"""Black-box probe: does an underclass binary serve Copilot's System One classifier API?

    python3 system_one_probe.py [--stock] /path/to/bin/underclass

Runs every check against the given underclass and a loopback mock Copilot. Patch checks
must pass normally and fail with --stock; guards must pass in both modes.
"""

import argparse
from functools import cache, partial
import http.client
import http.server
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

PROXY_KEY = "probe-proxy-key"
COPILOT_TOKEN = "probe-copilot-token"
ANSWER = {
    "model": "microsoft-decision-1.1",
    "answers": {"approved": {"type": "noul", "noul": 0.99}},
    "usage": {"input_tokens": 50, "output_tokens": 1},
}
# Copilot's /models lists decision models without token limits; underclass must keep them out of
# its chat catalog.
MODELS = {
    "data": [
        {
            "id": "gpt-probe",
            "name": "GPT Probe",
            "capabilities": {
                "type": "chat",
                "supports": {"tool_calls": True},
                "limits": {"max_prompt_tokens": 100000, "max_output_tokens": 8000},
            },
        },
        {
            "id": "microsoft-decision-1",
            "name": "Microsoft-Decision-1",
            "capabilities": {"type": "decisions", "supports": {}},
            "supported_endpoints": ["/v1/systemone"],
        },
    ]
}
# Keys deliberately out of alphabetical order: re-serializing the body would reorder them.
RAW = (
    '{"model":"microsoft-decision-1","state":{"message":"The change works, thanks.",'
    '"author":"maintainer"},"questions":{"approved":{"type":"noul","instructions":'
    '"Does the user approve?","criteria":{"true":"Approval","false":"No approval"}}}}'
)

seen = []


class Copilot(http.server.BaseHTTPRequestHandler):
    def reply(self, status, body, content_type="application/json"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/models":
            self.reply(200, json.dumps(MODELS))
        else:
            self.reply(404, "404 page not found", "text/plain")

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        seen.append((self.path, self.headers.get("Authorization"), raw))
        if self.path == "/v1/systemone":
            self.reply(200, json.dumps(ANSWER))
        else:
            self.reply(404, "404 page not found", "text/plain")

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


work = tempfile.mkdtemp(prefix="system-one-probe-")
mock = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Copilot)
threading.Thread(target=mock.serve_forever, daemon=True).start()
port = free_port()
base = f"http://127.0.0.1:{port}"
env = {
    "PATH": os.environ.get("PATH", ""),
    # The HTTP client refuses to start without a CA bundle, even with no network to reach.
    "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE", ""),
    "HOME": work,
    "UNDERCLASS_DATA_DIR": f"{work}/data",
    "UNDERCLASS_CONFIG_DIR": f"{work}/config",
    "UNDERCLASS_BIND": f"127.0.0.1:{port}",
    "UNDERCLASS_MONITOR_SOCKET": f"{work}/monitor.sock",
    "UNDERCLASS_PROXY_KEY": PROXY_KEY,
    "UNDERCLASS_UI_TOKEN": "probe-ui-token",
    "UNDERCLASS_COPILOT_UPSTREAM": f"http://127.0.0.1:{mock.server_address[1]}",
    "RUST_LOG": "info",
}
log_path = f"{work}/server.log"
server = None


def print_log_tail():
    if os.path.exists(log_path):
        print("--- server log (tail) ---", file=sys.stderr)
        with open(log_path, errors="backslashreplace") as log:
            print("".join(log.readlines()[-15:]), end="", file=sys.stderr)


def abort_start(message):
    print(f"FAIL: {message}", file=sys.stderr)
    print_log_tail()
    sys.exit(1)


def start(underclass):
    global server
    server = subprocess.Popen(
        [underclass, "--log-format", "json", "serve"],
        env=env,
        stdout=open(log_path, "a"),
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
    )
    for _ in range(150):
        if server.poll() is not None:
            abort_start(f"underclass exited with {server.returncode}")
        try:
            urllib.request.urlopen(base + "/", timeout=1).read()
            return
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.2)
    abort_start("underclass did not start within 30s")


def stop():
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
        raise


def post(path, raw, key=PROXY_KEY):
    request = urllib.request.Request(base + path, data=raw.encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    try:
        try:
            response = urllib.request.urlopen(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read()
    except (OSError, http.client.HTTPException) as error:
        return None, str(error).encode()


def seed_account():
    now = int(time.time() * 1000)
    db = sqlite3.connect(f"{work}/data/pool.db")
    db.execute(
        "INSERT INTO accounts (id, backend, label, refresh_token, created_at, updated_at)"
        " VALUES ('probe-copilot', 'copilot', 'probe', ?, ?, ?)",
        (COPILOT_TOKEN, now, now),
    )
    db.commit()
    db.close()


def check_proxy_key():
    status, body = post("/v1/systemone", RAW, key=None)
    if status != 401:
        return f"expected 401, got {status}: {body[:200]!r}"


@cache
def route_call(route):
    seen.clear()
    status, body = post(route, RAW)
    return status, body, tuple(seen)


def check_route_status(route):
    status, body, _ = route_call(route)
    if status != 200:
        return f"expected 200, got {status}: {body[:200]!r}"


def matches_answer_field(body, field):
    try:
        answer = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    return isinstance(answer, dict) and answer.get(field) == ANSWER[field]


def check_route_answers(route):
    _, body, _ = route_call(route)
    if not matches_answer_field(body, "answers"):
        return f"did not get the upstream answers: {body[:200]!r}"


def check_upstream_path(route):
    _, _, hits = route_call(route)
    paths = [path for path, _, _ in hits]
    if paths != ["/v1/systemone"]:
        return f"expected exactly one POST to /v1/systemone, got {paths}"


def check_upstream_credential(route):
    _, _, hits = route_call(route)
    if not hits:
        return "no upstream POST to inspect"
    if any(auth != f"Bearer {COPILOT_TOKEN}" for _, auth, _ in hits):
        return "upstream POST did not carry the pooled Copilot credential"


def check_upstream_body(route):
    _, _, hits = route_call(route)
    if not hits:
        return "no upstream POST to inspect"
    for _, _, raw in hits:
        if raw != RAW.encode():
            return f"upstream POST body changed: {raw[:200]!r}"


def check_stream():
    status, body = post("/v1/systemone", RAW.replace("{", '{"stream":true,', 1))
    if status != 200 or not matches_answer_field(body, "usage"):
        return f"did not get the JSON answer: {status} {body[:200]!r}"


def check_models():
    request = urllib.request.Request(base + "/v1/models")
    request.add_header("Authorization", f"Bearer {PROXY_KEY}")
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.load(response)
    try:
        ids = [model["id"] for model in payload["data"]]
    except (KeyError, TypeError):
        return "missing model IDs in /v1/models data"
    if "gpt-probe" not in ids or "microsoft-decision-1" in ids:
        return f"expected gpt-probe and no decision model, got {ids}"


def check_usage():
    for _ in range(50):
        db = sqlite3.connect(f"file:{work}/data/pool.db?mode=ro", uri=True)
        try:
            rows = db.execute(
                "SELECT backend, model, status, input_tokens, output_tokens, stream_outcome"
                " FROM usage_records WHERE endpoint LIKE '%systemone'"
            ).fetchall()
        finally:
            db.close()
        if len(rows) >= 3:
            break
        time.sleep(0.1)
    expected = ("copilot", "microsoft-decision-1", 200, 50, 1, "completed")
    if len(rows) != 3 or any(row != expected for row in rows):
        return f"expected 3 x {expected}, got {rows}"


def check_log():
    stop()
    with open(log_path) as log:
        text = log.read()
    if any(secret in text for secret in (COPILOT_TOKEN, PROXY_KEY)):
        return "the server log contains a credential"


CHECKS = [
    ("/v1/systemone requires the proxy key", "patch", check_proxy_key),
    *(
        (f"{route} {name}", "patch", partial(check, route))
        for route in ("/v1/systemone", "/systemone")
        for name, check in (
            ("returns 200", check_route_status),
            ("relays the upstream answers", check_route_answers),
            ("reaches upstream exactly at /v1/systemone", check_upstream_path),
            ("sends the pooled Copilot credential upstream", check_upstream_credential),
            ("forwards the body byte for byte", check_upstream_body),
        )
    ),
    ('"stream": true still gets one JSON body', "patch", check_stream),
    ("/v1/models lists chat models only", "guard", check_models),
    ("each call recorded: copilot, model, 50/1 tokens, completed", "patch", check_usage),
    ("no credential in the server log", "guard", check_log),
]


def run_checks(stock):
    all_passed = True
    for name, kind, check in CHECKS:
        try:
            detail = check()
        except (
            OSError, http.client.HTTPException, sqlite3.Error, subprocess.TimeoutExpired, ValueError
        ) as error:
            detail = f"{type(error).__name__}: {error}"

        if stock and kind == "patch":
            passed = detail is not None
            message = f"stock fails {name}" if passed else f"stock passes patch check {name}"
        elif stock:
            passed = detail is None
            message = f"stock keeps guard {name}" if passed else f"stock breaks guard {name}"
        else:
            passed = detail is None
            message = name if passed else f"{name}: {detail}"
        print(f"{'ok' if passed else 'FAIL'}: {message}", flush=True)
        all_passed &= passed
    return all_passed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stock", action="store_true", help="require patch checks to fail")
    parser.add_argument("underclass")
    args = parser.parse_args()

    try:
        # The first start creates pool.db; the second loads the seeded Copilot account.
        start(args.underclass)
        stop()
        seed_account()
        start(args.underclass)
        all_passed = run_checks(args.stock)
    finally:
        if server is not None and server.poll() is None:
            stop()

    if not all_passed:
        print_log_tail()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
