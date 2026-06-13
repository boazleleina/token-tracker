"""
ingest_antigravity_rpc.py — Pulls REAL (1:1) token usage for Antigravity/Gemini
sessions directly from Antigravity's local language server RPC.

This is the same local RPC the (removed) "Antigravity Token Monitor" extension
used, reimplemented standalone: no extension needed, talks only to the
language server process(es) already running on your machine.

For each cascade/session found under ~/.gemini/antigravity-{ide,cli}/brain,
calls GetCascadeTrajectoryGeneratorMetadata on the local language server,
which returns the actual backend usage (inputTokens/outputTokens/model) per
model call — exactly what was billed. Dedupes by responseId.
"""

import json
import re
import http.client
import subprocess
from pathlib import Path

from token_logger import _append_log

BRAIN_DIRS = [
    Path.home() / ".gemini" / "antigravity-ide" / "brain",
    Path.home() / ".gemini" / "antigravity-cli" / "brain",
]
SEEN_FILE = Path(__file__).parent / ".antigravity_rpc_seen.json"


def _load_seen() -> set:
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text()))
        except json.JSONDecodeError:
            return set()
    return set()


def _save_seen(seen: set):
    SEEN_FILE.write_text(json.dumps(sorted(seen)))


def _rpc(port: int, csrf: str, method: str, body: dict, timeout=10):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "X-Codeium-Csrf-Token": csrf,
    }
    conn.request("POST", f"/exa.language_server_pb.LanguageServerService/{method}", json.dumps(body), headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    if resp.status != 200:
        return None
    try:
        return json.loads(data)
    except json.JSONDecodeError:
        return None


def discover_connections() -> list[tuple[int, str]]:
    """Find (port, csrf_token) pairs for running language_server processes."""
    out = subprocess.run(["ps", "aux"], capture_output=True, text=True).stdout
    connections = []

    for line in out.splitlines():
        if "language_server" not in line:
            continue
        parts = line.split()
        pid = parts[1]
        token_m = re.search(r"--csrf_token[=\s]+([a-f0-9-]+)", line)
        if not token_m:
            continue
        csrf = token_m.group(1)

        lsof = subprocess.run(
            ["lsof", "-Pan", "-p", pid, "-iTCP", "-sTCP:LISTEN"],
            capture_output=True, text=True,
        ).stdout
        for lline in lsof.splitlines()[1:]:
            pm = re.search(r":(\d+) \(LISTEN\)", lline)
            if not pm:
                continue
            port = int(pm.group(1))
            try:
                if _rpc(port, csrf, "Heartbeat", {}, timeout=2) is not None:
                    connections.append((port, csrf))
            except Exception:
                continue

    return connections


def _last_user_prompt(steps: list, before_index: int) -> str:
    for step in reversed(steps[:before_index]):
        if step.get("source") == "USER_EXPLICIT" or step.get("type") == "USER_INPUT":
            content = step.get("content", "") or ""
            m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
            text = m.group(1).strip() if m else content.strip()
            text = text.replace("\n", " ").strip()
            return text[:80]
    return ""


def ingest() -> int:
    seen = _load_seen()
    connections = discover_connections()
    if not connections:
        return 0

    new_count = 0

    for brain_dir in BRAIN_DIRS:
        if not brain_dir.exists():
            continue
        for conv_dir in brain_dir.iterdir():
            if not conv_dir.is_dir():
                continue
            cascade_id = conv_dir.name

            result = None
            for port, csrf in connections:
                result = _rpc(port, csrf, "GetCascadeTrajectoryGeneratorMetadata", {"cascadeId": cascade_id})
                if result and result.get("generatorMetadata"):
                    break

            if not result:
                continue

            metadata = result.get("generatorMetadata") or []
            if not metadata:
                continue

            transcript_path = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            steps = []
            if transcript_path.exists():
                try:
                    with transcript_path.open(encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line:
                                steps.append(json.loads(line))
                except Exception:
                    steps = []

            for entry in metadata:
                chat_model = entry.get("chatModel", {})
                usage = chat_model.get("usage", {})
                response_id = usage.get("responseId")
                if not response_id or response_id in seen:
                    continue

                model = (
                    chat_model.get("responseModel")
                    or usage.get("model")
                    or "unknown"
                )
                input_tokens = int(usage.get("inputTokens", 0) or 0)
                output_tokens = int(usage.get("outputTokens", 0) or 0)
                thinking_tokens = int(usage.get("thinkingOutputTokens", 0) or 0)
                response_tokens = int(usage.get("responseOutputTokens", 0) or 0)

                step_indices = entry.get("stepIndices") or []
                label = "antigravity"
                if step_indices and steps:
                    label = _last_user_prompt(steps, step_indices[0]) or "antigravity"

                record = {
                    "timestamp": chat_model.get("chatStartMetadata", {}).get("createdAt") or _now_iso(),
                    "label": label,
                    "model": model,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "thinking_tokens": thinking_tokens,
                    "response_tokens": response_tokens,
                    "total_tokens": input_tokens + output_tokens,
                    "source": "antigravity_rpc",
                    "session_id": cascade_id,
                    "response_id": response_id,
                }
                _append_log(record)
                seen.add(response_id)
                new_count += 1

    _save_seen(seen)
    return new_count


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    n = ingest()
    print(f"Ingested {n} new Antigravity/Gemini usage record(s) via RPC.")
