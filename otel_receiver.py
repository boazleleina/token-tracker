"""
otel_receiver.py — Local OTLP/HTTP receiver that turns Claude Code telemetry
into token_usage.log records, updated live (every prompt).

Claude Code pushes an `api_request` log event for every API call when these
env vars are set (configured in ~/.claude/settings.json "env"):

    CLAUDE_CODE_ENABLE_TELEMETRY=1
    OTEL_LOGS_EXPORTER=otlp
    OTEL_EXPORTER_OTLP_PROTOCOL=http/json
    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
    OTEL_LOGS_EXPORT_INTERVAL=5000

Usage:
    python3 otel_receiver.py --start    # run in background
    python3 otel_receiver.py --stop
    python3 otel_receiver.py            # foreground (Ctrl+C to stop)
"""

import json
import os
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from token_logger import _append_log

PORT = int(os.getenv("OTEL_RECEIVER_PORT", "4318"))
PID_FILE = Path(__file__).parent / ".otel_receiver.pid"
LOG_FILE = Path(__file__).parent / "otel_receiver.log"


def _attr_value(v: dict):
    """Unwrap an OTLP AnyValue ({"stringValue": ...} / {"intValue": ...} / ...)."""
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in v:
            val = v[key]
            if key == "intValue":
                return int(val)
            return val
    return None


def _flatten_attrs(attr_list) -> dict:
    out = {}
    for a in attr_list or []:
        if "key" in a and isinstance(a.get("value"), dict):
            out[a["key"]] = _attr_value(a["value"])
    return out


def _to_int(val) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return 0


# Last user prompt text seen per session, from "user_prompt" events
# (requires OTEL_LOG_USER_PROMPTS=1).
_last_prompt: dict[str, str] = {}


def _handle_log_record(record: dict, resource_attrs: dict) -> bool:
    """Turn one OTLP log record into token_usage.log entries. Returns True if logged."""
    attrs = _flatten_attrs(record.get("attributes"))
    attrs = {**resource_attrs, **attrs}
    session_id = attrs.get("session.id")

    # "user_prompt" events (OTEL_LOG_USER_PROMPTS=1) carry the raw prompt text.
    if "prompt" in attrs:
        text = str(attrs.get("prompt", "")).replace("\n", " ").strip()
        if session_id:
            _last_prompt[session_id] = text
        return False

    # Only api_request-style events carry token counts.
    if "input_tokens" not in attrs and "output_tokens" not in attrs:
        return False

    cache_read = _to_int(attrs.get("cache_read_tokens"))
    cache_creation = _to_int(attrs.get("cache_creation_tokens"))
    input_tokens = _to_int(attrs.get("input_tokens")) + cache_read + cache_creation
    output_tokens = _to_int(attrs.get("output_tokens"))

    ts = record.get("timeUnixNano")
    if ts:
        timestamp = datetime.fromtimestamp(int(ts) / 1e9, tz=timezone.utc).isoformat()
    else:
        timestamp = datetime.now(timezone.utc).isoformat()

    model = attrs.get("model", "unknown")
    prompt_text = _last_prompt.get(session_id, "")[:80]

    base = {
        "model": model,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_creation,
        "source": "claude_code",
        "session_id": session_id,
    }
    if attrs.get("cost_usd") is not None:
        try:
            base["cost_usd"] = float(attrs["cost_usd"])
        except (TypeError, ValueError):
            pass

    _append_log({
        **base,
        "timestamp": timestamp,
        "label": f"Prompt: {prompt_text}" if prompt_text else "claude_code",
        "input_tokens": input_tokens,
        "output_tokens": 0,
        "total_tokens": input_tokens,
    })
    _append_log({
        **base,
        "timestamp": timestamp,
        "label": f"Thinking: {prompt_text}" if prompt_text else "claude_code",
        "input_tokens": 0,
        "output_tokens": output_tokens,
        "total_tokens": output_tokens,
    })
    return True


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)

        if self.path.rstrip("/").endswith("/v1/logs"):
            try:
                payload = json.loads(body)
                n = 0
                for rl in payload.get("resourceLogs", []):
                    resource_attrs = _flatten_attrs(rl.get("resource", {}).get("attributes"))
                    for sl in rl.get("scopeLogs", []):
                        for rec in sl.get("logRecords", []):
                            if _handle_log_record(rec, resource_attrs):
                                n += 1
                if n:
                    print(f"[otel] +{n} claude_code record(s)", flush=True)
            except (json.JSONDecodeError, KeyError, TypeError) as e:
                print(f"[otel] parse error: {e}", flush=True)

        # Always 200 so the exporter doesn't retry/backoff (metrics posts land here too).
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass  # silence per-request access logs


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[otel] listening on http://127.0.0.1:{PORT} (POST /v1/logs)", flush=True)
    server.serve_forever()


def get_running_pid():
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text().strip())
            os.kill(pid, 0)
            return pid
        except (ValueError, OSError):
            pass
    return None


def start_background():
    import subprocess
    pid = get_running_pid()
    if pid:
        print(f"OTEL receiver already running (PID: {pid}).")
        return
    with LOG_FILE.open("a") as log:
        p = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--run-direct"],
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            preexec_fn=os.setpgrp,
            close_fds=True,
            cwd=str(Path(__file__).parent),
        )
    PID_FILE.write_text(str(p.pid))
    print(f"OTEL receiver started in background (PID: {p.pid}). Logs: {LOG_FILE}")


def stop_background():
    pid = get_running_pid()
    if not pid:
        print("OTEL receiver is not running.")
        return
    try:
        os.kill(pid, 15)
        print(f"Stopped OTEL receiver (PID: {pid})")
    except OSError:
        print(f"Error stopping process {pid}")
    if PID_FILE.exists():
        PID_FILE.unlink()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="OTLP receiver: Claude Code telemetry -> token_usage.log")
    parser.add_argument("--start", action="store_true", help="Start in the background")
    parser.add_argument("--stop", action="store_true", help="Stop the background receiver")
    parser.add_argument("--run-direct", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.start:
        start_background()
    elif args.stop:
        stop_background()
    else:
        try:
            serve()
        except KeyboardInterrupt:
            print("\n[otel] stopped.")
