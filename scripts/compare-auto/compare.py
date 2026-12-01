#!/usr/bin/env python3
"""Compare underclass auto-mode builds: behaviour against a scripted mock, performance live.

    compare.py mock [--cli BIN] [--vscode BIN] [--hybrid BIN]   > mock.json
    compare.py live [--cli BIN] [--vscode BIN] [--hybrid BIN]   > live.json   (`gh auth token`; real Copilot)

Each build runs as a black box: a fresh data dir, one Copilot account (plus a Codex account so a
request can make a second attempt), and `UNDERCLASS_COPILOT_UPSTREAM` pointed at upstream.py,
which logs every upstream call. A request's upstream calls are the ones that started while it was
in flight: those that ended before its chat call started held it up ("blocking"); the rest ran in
the background.
"""
import argparse, concurrent.futures, http.client, json, os, socket, sqlite3, statistics, subprocess, sys
import tempfile, time, urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import upstream  # noqa: E402

PROXY_KEY = "bench-key"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Underclass:
    def __init__(self, binary, upstream_port, bearer, env=None):
        self.binary, self.bearer = binary, bearer
        self.work = tempfile.mkdtemp(prefix="auto-compare-")
        self.port = free_port()
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": self.work,
            "SSL_CERT_FILE": os.environ.get("SSL_CERT_FILE", "/etc/ssl/cert.pem"),
            "UNDERCLASS_DATA_DIR": f"{self.work}/data",
            "UNDERCLASS_CONFIG_DIR": f"{self.work}/config",
            "UNDERCLASS_BIND": f"127.0.0.1:{self.port}",
            "UNDERCLASS_MONITOR_SOCKET": f"{self.work}/monitor.sock",
            "UNDERCLASS_PROXY_KEY": PROXY_KEY,
            "UNDERCLASS_UI_TOKEN": "bench-ui",
            "UNDERCLASS_AUTO_CODEX_RESETS": "false",
            "UNDERCLASS_COPILOT_UPSTREAM": f"http://127.0.0.1:{upstream_port}",
            "UNDERCLASS_CODEX_UPSTREAM": "http://127.0.0.1:9",
            **(env or {}),
        }
        self.proc = None

    def _start(self):
        log = open(f"{self.work}/server.log", "a")
        self.proc = subprocess.Popen([self.binary, "serve"], env=self.env, stdout=log, stderr=log)
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.1).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError(f"{self.binary} did not start; see {self.work}/server.log")

    def _stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None

    def start(self):
        self._start()
        self._stop()
        now = int(time.time() * 1000)
        db = sqlite3.connect(f"{self.work}/data/pool.db")
        db.execute(
            "INSERT INTO accounts (id, backend, label, refresh_token, created_at, updated_at)"
            " VALUES ('bench-copilot', 'copilot', 'bench', ?, ?, ?)", (self.bearer, now, now))
        db.execute(
            "INSERT INTO accounts (id, backend, label, refresh_token, access_token, expires_at,"
            " token_refreshed_at, created_at, updated_at)"
            " VALUES ('bench-codex', 'codex', 'bench-codex', 'unused', 'unused', ?, ?, ?, ?)",
            (now + 86_400_000, now, now, now))
        db.commit()
        db.close()
        self._start()

    def stop(self):
        self._stop()
        for name in os.listdir(f"{self.work}/data"):
            if name.startswith("pool.db"):
                os.remove(f"{self.work}/data/{name}")

    def post(self, route, body):
        """(status, total ms, response model, response body)"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        payload = json.dumps(body)
        started = time.time()
        conn.request("POST", route, body=payload, headers={
            "Authorization": f"Bearer {PROXY_KEY}", "Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        ended = time.time()
        conn.close()
        try:
            model = json.loads(raw).get("model")
        except Exception:
            model = None
        return {"status": response.status, "ms": round((ended - started) * 1000, 1),
                "model": model, "start": started, "end": ended,
                "error": None if response.status == 200 else raw[:160].decode(errors="replace")}

    def models(self):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/models")
        request.add_header("Authorization", f"Bearer {PROXY_KEY}")
        return json.load(urllib.request.urlopen(request, timeout=10))["data"]


def calls():
    with upstream.LOCK:
        return list(upstream.LOG)


def reset_upstream(**config):
    with upstream.LOCK:
        upstream.LOG.clear()
    upstream.SESSIONS.clear()
    upstream.ISSUED.clear()
    upstream.REVOKED.clear()
    upstream.CONFIG.update({"session_lifetime_s": 3600, "revoke_first_for": [], "unsupported_for": [],
                            "selected": "gpt-auto-pick"})
    upstream.CONFIG.update(config)


SLACK_S = 0.025  # local processing allowed between one upstream call and the next on a path


def attribute(result, log):
    """Annotates a request with the upstream calls made on its behalf.

    The blocking calls are the critical path: walking back from the final chat call, each step
    is the latest call that ended just before the current one started. Everything else that
    started while the request was in flight ran in the background (or concurrently)."""
    window = [c for c in log if result["start"] <= c["start"] <= result["end"]]
    chats = [c for c in window if c["path"] in ("/chat/completions", "/responses")]
    final = max(chats, key=lambda c: c["start"]) if chats else None
    path, cursor = [], final["start"] if final else result["end"]
    while True:
        previous = [c for c in window if c is not final and c not in path
                    and cursor - SLACK_S <= c["end"] <= cursor + 0.001]
        if not previous:
            break
        step = max(previous, key=lambda c: c["end"])
        path.append(step)
        cursor = step["start"]
    path.reverse()
    background = [c for c in window if c is not final and c not in path]
    describe = lambda c: f'{c["method"]} {c["path"]}' + (" +token" if c["session"] else "") + (
        "" if c["has_body"] or c["method"] == "GET" else " (no body)") + (
        f' [{c["status"]}]' if c["status"] != 200 else "")
    final_ms = round((final["end"] - final["start"]) * 1000, 1) if final else 0.0
    result.update(
        upstream_chat_calls=len(chats),
        chat_models=[c["model"] for c in chats],
        chat_sessions=[c["session"] for c in chats],
        chat_ms=final_ms,
        blocking=[describe(c) for c in path],
        blocking_ms=round(sum((c["end"] - c["start"]) * 1000 for c in path), 1),
        background=[describe(c) for c in background],
    )
    result["overhead_ms"] = round(result["ms"] - final_ms, 1)
    return result


def chat(conversation, text, image=False):
    content = text if not image else [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]
    return {"model": "auto", "prompt_cache_key": conversation, "max_tokens": 16,
            "messages": [{"role": "user", "content": content}]}


def responses(conversation, text, model="auto"):
    return {"model": model, "prompt_cache_key": conversation, "max_output_tokens": 16,
            "input": text, "stream": False}


def run_requests(server, plan):
    out = []
    for label, route, body in plan:
        result = server.post(route, body)
        result["label"] = label
        out.append(result)
        time.sleep(0.05)
    time.sleep(0.5)
    log = calls()
    return [attribute(r, log) for r in out]


def boot(binary, bearer, env=None, settle=1.5):
    server = Underclass(binary, UPSTREAM_PORT, bearer, env)
    server.start()
    time.sleep(settle)
    boot_calls = [f'{c["method"]} {c["path"]}' for c in calls()]
    return server, boot_calls


def burst(server, conversation, n, route, body_for):
    with upstream.LOCK:
        upstream.LOG.clear()
    with concurrent.futures.ThreadPoolExecutor(n) as pool:
        results = list(pool.map(lambda i: server.post(route, body_for(i)), range(n)))
    time.sleep(0.5)
    log = calls()
    sessions = [c for c in log if c["path"] == "/models/session"]
    chats = [c for c in log if c["path"] in ("/chat/completions", "/responses")]
    return {
        "requests": n,
        "statuses": [r["status"] for r in results],
        "ms": sorted(r["ms"] for r in results),
        "session_fetches": len(sessions),
        "distinct_chat_sessions": len({c["session"] for c in chats}),
    }


def variants(binaries, router=True):
    """(name, binary, env) for each build given; the VS Code build also runs with its router."""
    out = []
    if binaries.get("cli"):
        out.append(("cli", binaries["cli"], {}))
    if binaries.get("vscode"):
        out.append(("vscode", binaries["vscode"], {}))
        if router:
            out.append(("vscode+router", binaries["vscode"], {"UNDERCLASS_COPILOT_AUTO_ROUTER": "1"}))
    if binaries.get("hybrid"):
        out.append(("hybrid", binaries["hybrid"], {}))
    return out


def mock_suite(binaries):
    report = {}
    for name, binary, env in variants(binaries):
        bearer = f"bench-{name}"
        reset_upstream()
        server, boot_calls = boot(binary, bearer, env)
        auto = next((m for m in server.models() if m["id"] == "auto"), None)
        with upstream.LOCK:
            upstream.LOG.clear()
        choice = run_requests(server, [
            ("chat, text", "/v1/chat/completions", chat("choice-text", "hi")),
            ("responses, text", "/v1/responses", responses("choice-resp", "hi")),
            ("chat, image", "/v1/chat/completions", chat("choice-img", "what is this?", image=True)),
        ])
        with upstream.LOCK:
            upstream.LOG.clear()
        first = "plan a refactor"
        turns = run_requests(server, [
            ("turn 1", "/v1/chat/completions", chat("turns", first)),
            ("turn 1, tool result", "/v1/chat/completions", {
                "model": "auto", "prompt_cache_key": "turns", "messages": [
                    {"role": "user", "content": first},
                    {"role": "assistant", "content": None, "tool_calls": []},
                    {"role": "tool", "tool_call_id": "1", "content": "ok"}]}),
            ("turn 2", "/v1/chat/completions", {
                "model": "auto", "prompt_cache_key": "turns", "messages": [
                    {"role": "user", "content": first}, {"role": "user", "content": "now write it"}]}),
        ])
        with upstream.LOCK:
            upstream.LOG.clear()
        fresh = run_requests(server, [
            (f"new conversation {i}", "/v1/responses", responses(f"fresh-{i}", "hi")) for i in range(6)
        ])
        burst_result = burst(server, "burst", 5, "/v1/responses",
                             lambda i: responses("burst-conv", "hi"))
        server.stop()

        # 306 s is six seconds more than the 300 s refresh margin.
        reset_upstream(session_lifetime_s=306)
        expiry_env = dict(env, UNDERCLASS_COPILOT_AUTO_KEEP_HOT_MS="1000")
        server, _ = boot(binary, bearer + "-exp", expiry_env, settle=0.5)
        with upstream.LOCK:
            upstream.LOG.clear()
        first_exp = server.post("/v1/responses", responses("expiry", "hi"))
        time.sleep(7)
        second_exp = server.post("/v1/responses", responses("expiry", "again"))
        time.sleep(0.3)
        log = calls()
        expiry = [attribute(dict(first_exp, label="t=0"), log), attribute(dict(second_exp, label="t=7s"), log)]
        between = [f'{c["method"]} {c["path"]}' + (" +token" if c["session"] else "")
                   for c in log if first_exp["end"] < c["start"] < second_exp["start"]]
        server.stop()

        reset_upstream(revoke_first_for=[bearer + "-rev"])
        server, _ = boot(binary, bearer + "-rev", env, settle=0.5)
        with upstream.LOCK:
            upstream.LOG.clear()
        revoked = run_requests(server, [("revoked first session", "/v1/responses", responses("revoke", "hi"))])
        account = sqlite3.connect(f"{server.work}/data/pool.db").execute(
            "SELECT status FROM accounts WHERE id='bench-copilot'").fetchone()[0]
        server.stop()

        reset_upstream(selected="gpt-auto-alt")
        server, _ = boot(binary, bearer + "-chatonly", env, settle=0.5)
        with upstream.LOCK:
            upstream.LOG.clear()
        chat_only = run_requests(server, [
            ("chat, text", "/v1/chat/completions", chat("chatonly-text", "hi")),
            ("responses, text", "/v1/responses", responses("chatonly-resp", "hi")),
        ])
        server.stop()

        report[name] = {
            "boot_calls": boot_calls, "auto_entry": auto, "choice": choice, "chat_only_pick": chat_only,
            "turns": turns,
            "new_conversations": fresh, "burst": burst_result,
            "expiry": {"requests": expiry, "background_between": between},
            "revoked": {"requests": revoked, "account_status": account},
        }
    return report


def live_suite(binaries, rounds=2, conversations=6, router=True):
    token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    any_binary = next(b for b in binaries.values() if b)
    runs = {"direct (no auto)": (any_binary, {}, "mai-code-2-flash"),
            **{name: (binary, env, "auto") for name, binary, env in variants(binaries, router)}}
    report = {name: {"first_turn": [], "second_turn": [], "bursts": [], "boot_calls": None}
              for name in runs}
    try:
        for round_no in range(rounds):
            for name, (binary, env, model) in runs.items():
                reset_upstream()
                server, boot_calls = boot(binary, token, env, settle=2.0)
                report[name]["boot_calls"] = boot_calls
                with upstream.LOCK:
                    upstream.LOG.clear()
                plan = []
                for i in range(conversations):
                    conv = f"live-{round_no}-{i}-{time.time_ns()}"
                    plan.append(("first turn", "/v1/responses", responses(conv, "Reply with OK.", model)))
                    plan.append(("second turn", "/v1/responses", responses(conv, "Reply with OK again.", model)))
                for result in run_requests(server, plan):
                    key = "first_turn" if result["label"] == "first turn" else "second_turn"
                    report[name][key].append(result)
                conv = f"live-burst-{round_no}-{time.time_ns()}"
                report[name]["bursts"].append(
                    burst(server, conv, 4, "/v1/responses",
                          lambda i, conv=conv, model=model: responses(conv, "Reply with OK.", model)))
                server.stop()
    finally:
        token = None
    return report


def summarize_live(report):
    def stats(rows, key):
        values = [r[key] for r in rows if r["status"] == 200]
        if not values:
            return None
        values.sort()
        return {"n": len(values), "median": round(statistics.median(values), 1),
                "p90": round(values[int(0.9 * (len(values) - 1))], 1),
                "mean": round(statistics.mean(values), 1)}
    out = {}
    for name, data in report.items():
        out[name] = {
            "boot_calls": data["boot_calls"],
            "first_turn_total": stats(data["first_turn"], "ms"),
            "first_turn_overhead": stats(data["first_turn"], "overhead_ms"),
            "first_turn_blocking": sorted({" + ".join(r["blocking"]) or "-" for r in data["first_turn"]}),
            "second_turn_total": stats(data["second_turn"], "ms"),
            "second_turn_overhead": stats(data["second_turn"], "overhead_ms"),
            "second_turn_blocking": sorted({" + ".join(r["blocking"]) or "-" for r in data["second_turn"]}),
            "background_per_conversation": sorted({" + ".join(r["background"]) or "-" for r in data["first_turn"]}),
            "models": sorted({r["model"] or "?" for r in data["first_turn"] + data["second_turn"]}),
            "non_200": [(r["label"], r["status"], r["error"]) for r in data["first_turn"] + data["second_turn"] if r["status"] != 200],
            "bursts": data["bursts"],
        }
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["mock", "live"])
    parser.add_argument("--cli")
    parser.add_argument("--vscode")
    parser.add_argument("--hybrid")
    parser.add_argument("--no-router", action="store_true", help="skip the VS Code build's router run")
    args = parser.parse_args()
    binaries = {"cli": args.cli, "vscode": args.vscode, "hybrid": args.hybrid}
    server = upstream.serve("mock" if args.mode == "mock" else "tap", 0)
    UPSTREAM_PORT = server.server_address[1]
    if args.mode == "mock":
        print(json.dumps(mock_suite(binaries), indent=1, default=str))
    else:
        raw = live_suite(binaries, router=not args.no_router)
        json.dump(raw, open("live-raw.json", "w"), indent=1, default=str)  # in the working directory
        print(json.dumps(summarize_live(raw), indent=1, default=str))
