"""
ingest_claude_code.py — Pulls token usage from Claude Code session transcripts
(~/.claude/projects/*/*.jsonl) into token_usage.log.

Idempotent: skips requestIds already ingested. Safe to re-run anytime
(e.g. via cron or a wrapper around `claude`).
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from token_logger import LOG_FILE, _append_log

PROJECTS_DIR = Path.home() / ".claude" / "projects"


def _project_name(folder: str) -> str:
    # Folder names are absolute paths with "/" -> "-". Strip home prefix for brevity.
    home_prefix = "-Users-" + os.environ.get("USER", "") + "-"
    if folder.startswith(home_prefix):
        folder = folder[len(home_prefix):]
    return folder.replace("-", "/")


def _existing_request_ids() -> set:
    ids = set()
    if not LOG_FILE.exists():
        return ids
    with LOG_FILE.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("source") == "claude_code" and rec.get("request_id"):
                ids.add(rec["request_id"])
    return ids


def _label_from_user_text(text: str) -> str:
    text = text.strip()
    if text.startswith("<"):
        return "claude_code"
    return text.replace("\n", " ")[:80]


def ingest() -> int:
    seen = _existing_request_ids()
    new_count = 0

    for jsonl_path in PROJECTS_DIR.glob("*/*.jsonl"):
        project = _project_name(jsonl_path.parent.name)
        last_label = "claude_code"
        seen_in_file = set()

        with jsonl_path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = entry.get("type")

                if etype == "user":
                    content = entry.get("message", {}).get("content")
                    if isinstance(content, str) and content:
                        last_label = _label_from_user_text(content)

                elif etype == "assistant":
                    msg = entry.get("message", {})
                    usage = msg.get("usage")
                    request_id = entry.get("requestId")
                    if not usage or not request_id:
                        continue
                    if request_id in seen or request_id in seen_in_file:
                        continue
                    seen_in_file.add(request_id)

                    cache_creation = usage.get("cache_creation_input_tokens", 0) or 0
                    cache_read = usage.get("cache_read_input_tokens", 0) or 0
                    input_tokens = (usage.get("input_tokens", 0) or 0) + cache_creation + cache_read
                    output_tokens = usage.get("output_tokens", 0) or 0

                    record = {
                        "timestamp": entry.get("timestamp") or datetime.now(timezone.utc).isoformat(),
                        "label": last_label,
                        "model": msg.get("model", "unknown"),
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "total_tokens": input_tokens + output_tokens,
                        "cache_read_input_tokens": cache_read,
                        "cache_creation_input_tokens": cache_creation,
                        "source": "claude_code",
                        "project": project,
                        "session_id": entry.get("sessionId"),
                        "request_id": request_id,
                    }
                    _append_log(record)
                    seen.add(request_id)
                    new_count += 1

    return new_count


if __name__ == "__main__":
    n = ingest()
    print(f"Ingested {n} new Claude Code usage record(s) into {LOG_FILE}")
