"""
dashboard_server.py — Lightweight local server for the token usage dashboard.

Run once in the background:
    python dashboard_server.py &
    # or keep a dedicated terminal tab open

Then open http://localhost:7823 in your browser.
The dashboard auto-refreshes every 5 seconds.

Config via env vars:
    TOKEN_LOG_FILE   path to your log file   (default: token_usage.log)
    DASHBOARD_PORT   port to serve on        (default: 7823)
"""

import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LOG_FILE = Path(os.getenv("TOKEN_LOG_FILE", Path(__file__).parent / "token_usage.log"))
PORT = int(os.getenv("DASHBOARD_PORT", "7823"))
DASHBOARD_HTML = Path(__file__).parent / "dashboard.html"

# Filters out synthetic "ide_step_N" entries from ide_tracker.py's
# char-count heuristic estimates.
_JUNK_LABEL_RE = re.compile(r"^ide_step_\d+$")


# ── Log parsing ───────────────────────────────────────────────────────────────

def read_log() -> list[dict]:
    if not LOG_FILE.exists():
        return []
    records = []
    with LOG_FILE.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not record.get("model") or _JUNK_LABEL_RE.match(record.get("label", "")):
                    continue
                records.append(record)
    records.sort(key=lambda r: datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")))
    return records


def build_stats(records: list[dict]) -> dict:
    if not records:
        return {
            "total_calls": 0,
            "total_tokens": 0,
            "total_input": 0,
            "total_output": 0,
            "models": {},
            "sessions": [],
            "recent": [],
            "timeline": [],
        }

    # Per-model aggregates
    by_model: dict[str, dict] = defaultdict(lambda: {
        "calls": 0, "input": 0, "output": 0, "total": 0
    })
    for r in records:
        m = r.get("model", "unknown")
        by_model[m]["calls"]  += 1
        by_model[m]["input"]  += r.get("input_tokens", 0)
        by_model[m]["output"] += r.get("output_tokens", 0)
        by_model[m]["total"]  += r.get("total_tokens", r.get("input_tokens", 0) + r.get("output_tokens", 0))

    # Session grouping — a new session starts when there's a >10-min gap
    sessions = []
    if records:
        session_records = [records[0]]
        for prev, curr in zip(records, records[1:]):
            t_prev = datetime.fromisoformat(prev["timestamp"])
            t_curr = datetime.fromisoformat(curr["timestamp"])
            gap = (t_curr - t_prev).total_seconds()
            if gap > 600:  # 10-minute gap = new session
                sessions.append(_summarize_session(session_records))
                session_records = [curr]
            else:
                session_records.append(curr)
        sessions.append(_summarize_session(session_records))

    # Timeline: tokens per hour bucket (last 48 hours only)
    now = datetime.now(timezone.utc)
    hour_buckets: dict[str, int] = defaultdict(int)
    for r in records:
        ts = datetime.fromisoformat(r["timestamp"])
        age_h = (now - ts).total_seconds() / 3600
        if age_h <= 48:
            bucket = ts.strftime("%Y-%m-%dT%H:00")
            hour_buckets[bucket] += r.get("total_tokens", 0)
    timeline = [
        {"hour": k, "tokens": v}
        for k, v in sorted(hour_buckets.items())
    ]

    total_input  = sum(r.get("input_tokens", 0)  for r in records)
    total_output = sum(r.get("output_tokens", 0) for r in records)

    return {
        "total_calls":   len(records),
        "total_tokens":  total_input + total_output,
        "total_input":   total_input,
        "total_output":  total_output,
        "models":        dict(by_model),
        "sessions":      list(reversed(sessions)),   # newest first
        "recent":        list(reversed(records[-50:])),  # last 50 calls
        "timeline":      timeline,
        "log_file":      str(LOG_FILE.resolve()),
        "generated_at":  datetime.now(timezone.utc).isoformat(),
    }


def _summarize_session(records: list[dict]) -> dict:
    models = list({r.get("model", "unknown") for r in records})
    total_in  = sum(r.get("input_tokens", 0)  for r in records)
    total_out = sum(r.get("output_tokens", 0) for r in records)
    labels    = list({r.get("label", "") for r in records if r.get("label")})
    return {
        "start":        records[0]["timestamp"],
        "end":          records[-1]["timestamp"],
        "calls":        len(records),
        "input_tokens": total_in,
        "output_tokens":total_out,
        "total_tokens": total_in + total_out,
        "models":       models,
        "labels":       labels[:8],  # cap for display
    }


# ── HTTP handler ──────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        # Suppress default per-request logging; use our own on errors only
        if args and str(args[1]) not in ("200", "304"):
            super().log_message(fmt, *args)

    def do_OPTIONS(self):
        # Enable CORS preflight
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, x-session-id")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]

        if path == "/api/stats":
            self._json(build_stats(read_log()))

        elif path in ("/", "/index.html"):
            if not DASHBOARD_HTML.exists():
                self._error(404, f"dashboard.html not found next to dashboard_server.py")
                return
            content = DASHBOARD_HTML.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(content))
            self.end_headers()
            self.wfile.write(content)

        else:
            self._error(404, "not found")

    def do_POST(self):
        path = self.path.split("?")[0]

        if path == "/api/log":
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length).decode('utf-8')
                data = json.loads(body)
                
                model = data.get("model")
                prompt_tokens = int(data.get("prompt_tokens") or data.get("input_tokens") or 0)
                completion_tokens = int(data.get("completion_tokens") or data.get("output_tokens") or 0)
                label = data.get("label", "api")
                
                if not model:
                    self._error(400, "Missing 'model' field")
                    return
                    
                from token_logger import log_raw_usage
                log_raw_usage(model, prompt_tokens, completion_tokens, label=label)
                self._json({"status": "success", "message": "Log recorded"})
            except Exception as e:
                self._error(500, str(e))
                
        elif path == "/api/clear":
            try:
                # Wipes the log file
                with LOG_FILE.open("w", encoding="utf-8") as f:
                    f.write("")
                self._json({"status": "success", "message": "Log file cleared"})
            except Exception as e:
                self._error(500, str(e))
        else:
            self._error(404, "not found")

    def _json(self, data: dict):
        body = json.dumps(data, default=str).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, msg: str):
        body = json.dumps({"error": msg}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)


# ── Daemon Control & Entry point ──────────────────────────────────────────────

def get_running_pid():
    pid_file = Path(__file__).parent / ".server.pid"
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, 0)
            return pid
        except (ValueError, OSError):
            pass
    return None

def start_background():
    import subprocess
    pid = get_running_pid()
    if pid:
        print(f"Token Dashboard is already running in background (PID: {pid}).")
        return

    pid_file = Path(__file__).parent / ".server.pid"
    log_file = Path(__file__).parent / "server.log"
    
    # We use PYTHONDONTWRITEBYTECODE=1 to avoid pyc write errors
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    
    with log_file.open("a") as log:
        p = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--run-direct"],
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            preexec_fn=os.setpgrp,
            env=env,
            close_fds=True
        )
    pid_file.write_text(str(p.pid))
    print(f"Token Dashboard started in background on http://localhost:{PORT} (PID: {p.pid})")
    print(f"Logs written to server.log")

def stop_background():
    pid = get_running_pid()
    pid_file = Path(__file__).parent / ".server.pid"
    if not pid:
        print("Token Dashboard server is not running.")
        return
    try:
        os.kill(pid, 15) # SIGTERM
        print(f"Stopped background dashboard server (PID: {pid})")
    except OSError:
        print(f"Error stopping process {pid}")
    if pid_file.exists():
        pid_file.unlink()

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Lightweight local server for the token usage dashboard.")
    parser.add_argument("--start", action="store_true", help="Start the dashboard server in the background")
    parser.add_argument("--stop", action="store_true", help="Stop the background server")
    parser.add_argument("--run-direct", action="store_true", help=argparse.SUPPRESS)
    
    args = parser.parse_args()
    
    if args.start:
        start_background()
    elif args.stop:
        stop_background()
    else:
        # Run directly
        server = HTTPServer(("127.0.0.1", PORT), Handler)
        
        # The data ingestion is now handled exclusively by tracker_daemon.py
        # Dashboard server only serves the UI.

        print(f"╔══════════════════════════════════════════╗")
        print(f"║   Token Dashboard running                ║")
        print(f"║   http://localhost:{PORT}                  ║")
        print(f"║   log file: {str(LOG_FILE):<30}║")
        print(f"║   Ctrl+C to stop                         ║")
        print(f"╚══════════════════════════════════════════╝")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nServer stopped.")
            sys.exit(0)


if __name__ == "__main__":
    main()
