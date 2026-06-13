"""
tracker_daemon.py — Background loop that keeps token_usage.log up to date
for Antigravity/Gemini sessions. (Claude Code is tracked live by otel_receiver.py.)

Usage:
    python3 tracker_daemon.py --start    # run in background
    python3 tracker_daemon.py --stop
    python3 tracker_daemon.py            # run in foreground (Ctrl+C to stop)

Config via env var:
    TRACKER_POLL_SECONDS   how often to re-scan (default: 30)
"""

import os
import sys
import time
from pathlib import Path

import ingest_antigravity_rpc

# Claude Code usage now arrives live via otel_receiver.py (OTLP push every
# prompt) — transcript ingest is no longer polled here to avoid double counting.

POLL_SECONDS = int(os.getenv("TRACKER_POLL_SECONDS", "30"))
PID_FILE = Path(__file__).parent / ".tracker_daemon.pid"
LOG_FILE = Path(__file__).parent / "tracker_daemon.log"


def run_once():
    new_antigravity = ingest_antigravity_rpc.ingest()
    if new_antigravity:
        print(f"[tracker] +{new_antigravity} Antigravity/Gemini record(s)")


def loop():
    print(f"[tracker] polling every {POLL_SECONDS}s (Antigravity/Gemini; Claude Code via otel_receiver)")
    while True:
        try:
            run_once()
        except Exception as e:
            print(f"[tracker] error: {e}")
        time.sleep(POLL_SECONDS)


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
        print(f"Tracker daemon already running (PID: {pid}).")
        return

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    with LOG_FILE.open("a") as log:
        p = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--run-direct"],
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            preexec_fn=os.setpgrp,
            env=env,
            close_fds=True,
            cwd=str(Path(__file__).parent),
        )
    PID_FILE.write_text(str(p.pid))
    print(f"Tracker daemon started in background (PID: {p.pid}). Logs: {LOG_FILE}")


def stop_background():
    pid = get_running_pid()
    if not pid:
        print("Tracker daemon is not running.")
        return
    try:
        os.kill(pid, 15)
        print(f"Stopped tracker daemon (PID: {pid})")
    except OSError:
        print(f"Error stopping process {pid}")
    if PID_FILE.exists():
        PID_FILE.unlink()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Background token usage tracker for Claude Code + Antigravity.")
    parser.add_argument("--start", action="store_true", help="Start the daemon in the background")
    parser.add_argument("--stop", action="store_true", help="Stop the background daemon")
    parser.add_argument("--run-direct", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.start:
        start_background()
    elif args.stop:
        stop_background()
    else:
        try:
            loop()
        except KeyboardInterrupt:
            print("\n[tracker] stopped.")
