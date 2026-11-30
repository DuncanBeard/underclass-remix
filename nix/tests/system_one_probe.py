"""Black-box probe: does an underclass binary serve Copilot's System One classifier API?

    python3 system_one_probe.py /path/to/bin/underclass

Starts a mock Copilot upstream and the given underclass on loopback only, seeds one Copilot
account, and checks the behaviour the System One patch adds. Exits non-zero, printing `FAIL: ...`
and the server log tail, on the first broken expectation. Standard library only, so it runs in the
Nix build sandbox.
"""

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

UNDERCLASS = sys.argv[1]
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

seen = []  # (path, authorization, raw body) for every upstream POST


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
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        seen.append((self.path, self.headers.get("Authorization"), raw))
        if self.path == "/v1/systemone":
            self.reply(200, json.dumps(ANSWER))
        else:  # Copilot answers plain /systemone (and anything unknown) with a 404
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


def fail(message):
    print(f"FAIL: {message}", file=sys.stderr)
    if os.path.exists(log_path):
        print("--- server log (tail) ---", file=sys.stderr)
        print("".join(open(log_path).readlines()[-15:]), file=sys.stderr)
    if server:
        server.kill()
    sys.exit(1)


def start():
    global server
    server = subprocess.Popen(
        [UNDERCLASS, "--log-format", "json", "serve"],
        env=env,
        stdout=open(log_path, "a"),
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
    )
    for _ in range(150):
        if server.poll() is not None:
            fail(f"underclass exited with {server.returncode}")
        try:
            urllib.request.urlopen(base + "/", timeout=1).read()
            return
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.2)
    fail("underclass did not start within 30s")


def stop():
    server.terminate()
    server.wait(timeout=10)


def post(path, raw, key=PROXY_KEY):
    request = urllib.request.Request(base + path, data=raw.encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def ok(message):
    print(f"ok: {message}")


# First start creates pool.db; then seed one Copilot account and start again so the account (and
# its catalog refresh from the mock /models) is loaded at boot.
start()
stop()
now = int(time.time() * 1000)
db = sqlite3.connect(f"{work}/data/pool.db")
db.execute(
    "INSERT INTO accounts (id, backend, label, refresh_token, created_at, updated_at)"
    " VALUES ('probe-copilot', 'copilot', 'probe', ?, ?, ?)",
    (COPILOT_TOKEN, now, now),
)
db.commit()
db.close()
start()

status, _ = post("/v1/systemone", RAW, key=None)
if status != 401:
    fail(f"/v1/systemone without the proxy key answered {status}, not 401")
ok("/v1/systemone requires the proxy key")

for route in ("/v1/systemone", "/systemone"):
    seen.clear()
    status, body = post(route, RAW)
    if status != 200:
        fail(f"{route} answered {status}: {body[:200]}")
    if json.loads(body).get("answers") != ANSWER["answers"]:
        fail(f"{route} did not relay the upstream answers: {body[:200]}")
    hits = [hit for hit in seen if hit[0].endswith("systemone")]
    if [hit[0] for hit in hits] != ["/v1/systemone"]:
        fail(f"{route} reached upstream as {[hit[0] for hit in hits]}, not exactly ['/v1/systemone']")
    if hits[0][1] != f"Bearer {COPILOT_TOKEN}":
        fail(f"{route} did not carry the pooled Copilot credential upstream")
    if hits[0][2] != RAW:
        fail(f"{route} body was changed on the way upstream: {hits[0][2][:200]}")
    ok(f"{route} -> upstream /v1/systemone, pooled credential, body byte for byte")

status, body = post("/v1/systemone", RAW.replace("{", '{"stream":true,', 1))
if status != 200 or json.loads(body).get("usage") != ANSWER["usage"]:
    fail(f'"stream": true did not get the JSON answer: {status} {body[:200]}')
ok('"stream": true still gets one JSON body')

request = urllib.request.Request(base + "/v1/models")
request.add_header("Authorization", f"Bearer {PROXY_KEY}")
ids = [model["id"] for model in json.load(urllib.request.urlopen(request, timeout=10))["data"]]
if "gpt-probe" not in ids or "microsoft-decision-1" in ids:
    fail(f"/v1/models should list gpt-probe and no decision model: {ids}")
ok("/v1/models lists chat models only")

rows = []
for _ in range(50):
    db = sqlite3.connect(f"file:{work}/data/pool.db?mode=ro", uri=True)
    rows = db.execute(
        "SELECT backend, model, status, input_tokens, output_tokens, stream_outcome"
        " FROM usage_records WHERE endpoint LIKE '%systemone'"
    ).fetchall()
    db.close()
    if len(rows) >= 3:
        break
    time.sleep(0.1)
expected = ("copilot", "microsoft-decision-1", 200, 50, 1, "completed")
if len(rows) != 3 or any(row != expected for row in rows):
    fail(f"usage rows should be 3 x {expected}: {rows}")
ok("each call recorded: copilot, model, 50/1 tokens, completed")

stop()
log = open(log_path).read()
for secret in (COPILOT_TOKEN, PROXY_KEY):
    if secret in log:
        fail("the server log contains a credential")
ok("no credential in the server log")
