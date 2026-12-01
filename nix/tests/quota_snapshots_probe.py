"""Black-box probe for Copilot quota snapshots, history, reporting, and cooling.

    python3 quota_snapshots_probe.py [--stock] /path/to/bin/underclass

Runs every check against the given underclass and a loopback mock Copilot. Patch checks
must pass normally and fail for their expected reason with --stock; guards must pass in both.
"""

import argparse
from contextlib import closing
from functools import cache
import http.client
import http.server
import json
import math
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
UI_TOKEN = "probe-ui-token"
ACCOUNT_ID = "probe-copilot"
PREMIUM = "premium_interactions"
RESET_AT = int(time.time()) + 4 * 24 * 60 * 60
RESET = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(RESET_AT)).replace(":", "%3A")
UNLIMITED = f"ent=-1&ov=0.0&ovPerm=false&rem=100.0&rst={RESET}&totRem=-1"
QUOTA_HEADERS = {
    PREMIUM: f"ent=1000000&ov=0.0&ovPerm=true&rem=88.9&rst={RESET}&totRem=889735.4",
    "chat": UNLIMITED,
    "completions": UNLIMITED,
}
MODELS = {
    "data": [
        {
            "id": model,
            "name": name,
            "capabilities": {
                "type": "chat",
                "supports": {"tool_calls": True},
                "limits": {"max_prompt_tokens": 100000, "max_output_tokens": 8000},
            },
            "billing": {"token_prices": {"batch_size": 1000000, "default": prices}},
        }
        for model, name, prices in (
            (
                "gpt-probe", "GPT Probe",
                {"input_price": 100, "output_price": 500, "cache_price": 10, "cache_write_price": 125},
            ),
            (
                "gpt-free", "GPT Free",
                {"input_price": 0, "output_price": 0, "cache_price": 0, "cache_write_price": 0},
            ),
        )
    ]
}
ANSWER = {
    "id": "chatcmpl-probe",
    "object": "chat.completion",
    "created": 0,
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"},
    ],
    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
}
CHAT = {"model": "gpt-probe", "messages": [{"role": "user", "content": "Hi"}]}


class Copilot(http.server.BaseHTTPRequestHandler):
    def reply(self, status, body, quota_headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for metric, value in (quota_headers or {}).items():
            self.send_header(f"x-quota-snapshot-{metric}", value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/models":
            self.reply(200, MODELS)
        else:
            self.reply(404, {"message": "not found"})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/chat/completions":
            model = json.loads(raw)["model"]
            self.reply(200, {**ANSWER, "model": model}, self.server.quota_headers)
        else:
            self.reply(404, {"message": "not found"})

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


work = tempfile.mkdtemp(prefix="quota-snapshots-probe-")
mock = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Copilot)
threading.Thread(target=mock.serve_forever, daemon=True).start()
port = free_port()
base = f"http://127.0.0.1:{port}"
cli_env = {
    "PATH": os.environ.get("PATH", ""),
    # The HTTP client needs a CA bundle even though the only target is loopback.
    "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE", ""),
    "HOME": work,
    "UNDERCLASS_UI_TOKEN": UI_TOKEN,
}
env = {
    **cli_env,
    "UNDERCLASS_DATA_DIR": f"{work}/data",
    "UNDERCLASS_CONFIG_DIR": f"{work}/config",
    "UNDERCLASS_BIND": f"127.0.0.1:{port}",
    "UNDERCLASS_MONITOR_SOCKET": f"{work}/monitor.sock",
    "UNDERCLASS_PROXY_KEY": PROXY_KEY,
    "UNDERCLASS_COPILOT_UPSTREAM": f"http://127.0.0.1:{mock.server_address[1]}",
    "RUST_LOG": "info",
}
db_path = f"{work}/data/pool.db"
log_path = f"{work}/server.log"
server = None


def redact(text):
    for secret in (COPILOT_TOKEN, PROXY_KEY, UI_TOKEN):
        text = text.replace(secret, "[redacted]")
    return text


def print_log_tail():
    if os.path.exists(log_path):
        print("--- server log (tail) ---", file=sys.stderr)
        with open(log_path, errors="backslashreplace") as log:
            print(redact("".join(log.readlines()[-15:])), end="", file=sys.stderr)


def start(underclass):
    global server
    with open(log_path, "a") as log:
        server = subprocess.Popen(
            [underclass, "--log-format", "json", "serve"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"underclass exited with {server.returncode}")
        try:
            with urllib.request.urlopen(base + "/", timeout=1) as response:
                response.read()
            return
        except (OSError, http.client.HTTPException):
            time.sleep(0.2)
    raise RuntimeError("underclass did not start within 30s")


def stop():
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()
        raise


def seed_account():
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "INSERT INTO accounts (id, backend, label, refresh_token, created_at, updated_at)"
            " VALUES (?, 'copilot', 'probe', ?, ?, ?)",
            (ACCOUNT_ID, COPILOT_TOKEN, now, now),
        )


def post_chat(quota_headers=QUOTA_HEADERS, *, model=CHAT["model"]):
    time.sleep(0.01)
    mock.quota_headers = quota_headers
    request = urllib.request.Request(
        base + "/v1/chat/completions",
        data=json.dumps({**CHAT, "model": model}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {PROXY_KEY}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        reply = json.load(response)
        if response.status != 200 or reply["id"] != ANSWER["id"] or reply["model"] != model:
            raise RuntimeError(f"chat did not relay the mock completion for {model}")


@cache
def first_chat():
    post_chat()


def admin_json(path):
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {UI_TOKEN}"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


class StockDifference(Exception):
    """The check saw its expected stock failure, not a broken fixture."""


def check_monitor(_underclass):
    first_chat()
    monitor = admin_json("/admin/api/monitor")
    account = next((a for a in monitor["accounts"] if a["id"] == ACCOUNT_ID), None)
    if account is None:
        return "seeded Copilot account is missing from the monitor"
    if account["observation"] is None:
        raise StockDifference("the seeded Copilot account has no observation")
    premium = account["observation"]["quota"][PREMIUM]
    expected = {
        "percent_remaining": 88.9,
        "remaining": 889735.4,
        "entitlement": 1000000,
        "overage_permitted": True,
    }
    for field, value in expected.items():
        actual = premium[field]
        if actual != value or (isinstance(value, bool) and actual is not value):
            return f"expected premium_interactions.{field} == {value!r}, got {actual!r}"


def quota_rows():
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as db:
        try:
            return db.execute(
                "SELECT metric, ts FROM quota_snapshots"
                " WHERE account_id = ? AND backend = 'copilot' ORDER BY metric, ts",
                (ACCOUNT_ID,),
            ).fetchall()
        except sqlite3.OperationalError as error:
            if str(error) == "no such table: quota_snapshots":
                return None
            raise


def check_rows(rows):
    if rows is None:
        raise StockDifference("no such table: quota_snapshots")
    metrics = [metric for metric, _ in rows]
    expected = sorted(QUOTA_HEADERS)
    if metrics != expected:
        return f"expected one row each for {expected}, got {metrics}"


def check_deduplication(_underclass):
    first_chat()
    post_chat()
    return check_rows(quota_rows())


def check_restart(underclass):
    first_chat()
    before = quota_rows()
    stop()
    start(underclass)
    post_chat()
    after = quota_rows()
    detail = check_rows(after)
    if detail is not None:
        return f"after restart: {detail}"
    detail = check_rows(before)
    if detail is not None:
        return f"before restart: {detail}"
    if before != after:
        return "an identical sample replaced the recorded rows after restart"


def check_stats_quota(underclass):
    result = subprocess.run(
        [underclass, "stats", "quota", "--json", "--url", base],
        env=cli_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        if result.returncode == 2 and "unrecognized subcommand 'quota'" in result.stderr:
            raise StockDifference("unrecognized subcommand 'quota'")
        return f"stats quota exited with {result.returncode}: {result.stderr[:300]!r}"
    cli = json.loads(result.stdout)
    api = admin_json("/admin/api/quota")
    for payload in (cli, api):
        del payload["now_ms"], payload["since_ms"]
    if cli != api:
        return "stats quota JSON does not match /admin/api/quota (excluding time bounds)"
    account = next((a for a in cli["accounts"] if a["account_id"] == ACCOUNT_ID), None)
    if account is None:
        return "seeded Copilot account is missing from stats quota"
    metrics = [entry["metric"] for entry in account["metrics"]]
    if metrics != [PREMIUM]:
        return f"expected only {PREMIUM} (unlimited metrics excluded), got {metrics}"
    remaining = account["metrics"][0]["latest"]["remaining"]
    if remaining != 889735.4:
        return f"expected latest.remaining == 889735.4, got {remaining!r}"


def check_cooling(_underclass):
    catalog = admin_json("/admin/api/catalog/copilot")
    if not {"gpt-probe", "gpt-free"}.issubset(model["id"] for model in catalog["models"]):
        return "the mock Copilot models are missing from the catalog"

    exhausted = {PREMIUM: f"ent=1000000&ov=0.0&ovPerm=false&rem=0.0&rst={RESET}&totRem=0"}
    post_chat(exhausted)
    try:
        post_chat(exhausted)
    except urllib.error.HTTPError as response:
        with response:
            expected = math.ceil(RESET_AT - time.time())
            if response.code != 429:
                return f"expected exhausted gpt-probe to return 429, got {response.code}"
            retry_after = response.headers.get("Retry-After", "")
            if not retry_after.isascii() or not retry_after.isdecimal():
                return f"expected Retry-After in seconds, got {retry_after!r}"
            if abs(int(retry_after) - expected) > 2:
                return f"expected Retry-After within 2 s of {expected}, got {retry_after}"
    else:
        raise StockDifference("the second gpt-probe chat was served with HTTP 200")

    post_chat(exhausted, model="gpt-free")


def check_log(_underclass):
    stop()
    with open(log_path) as log:
        text = log.read()
    if redact(text) != text:
        return "the server log contains a credential"


CHECKS = [
    ("monitor shows the parsed Copilot premium quota", "patch", check_monitor),
    ("two identical responses record one row per quota metric", "patch", check_deduplication),
    ("an identical response after restart keeps the original quota rows", "patch", check_restart),
    ("stats quota --json matches the API and reports limited quota only", "patch", check_stats_quota),
    (
        "a used-up entitlement without overage cools the metered model and keeps the free one serving",
        "patch", check_cooling,
    ),
    ("no credential in the server log", "guard", check_log),
]


def run_checks(stock, underclass):
    all_passed = True
    for name, kind, check in CHECKS:
        stock_difference = False
        try:
            detail = check(underclass)
        except StockDifference as error:
            stock_difference = True
            detail = str(error)
        except (
            OSError, http.client.HTTPException, sqlite3.Error, subprocess.TimeoutExpired,
            ValueError, LookupError, TypeError, RuntimeError,
        ) as error:
            detail = f"{type(error).__name__}: {error}"

        if stock and kind == "patch":
            passed = stock_difference
            if passed:
                message = f"stock fails {name} ({detail})"
            elif detail is None:
                message = f"stock passes patch check {name}"
            else:
                message = f"stock fails {name} for an unexpected reason: {detail}"
        elif stock:
            passed = detail is None
            message = f"stock keeps guard {name}" if passed else f"stock breaks guard {name}: {detail}"
        else:
            passed = detail is None
            message = name if passed else f"{name}: {detail}"
        print(f"{'ok' if passed else 'FAIL'}: {redact(message)}", flush=True)
        all_passed &= passed
    return all_passed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stock", action="store_true", help="require patch checks to fail")
    parser.add_argument("underclass")
    args = parser.parse_args()

    try:
        start(args.underclass)
        stop()
        seed_account()
        start(args.underclass)
        all_passed = run_checks(args.stock, args.underclass)
    except (OSError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as error:
        print(f"FAIL: probe setup: {redact(str(error))}", file=sys.stderr)
        all_passed = False
    finally:
        if server is not None and server.poll() is None:
            stop()

    if not all_passed:
        print_log_tail()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
