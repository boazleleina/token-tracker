# Token Tracker

Tracks how many tokens (and how much money) your AI coding sessions use — Claude Code, Gemini/Antigravity, or any custom script — and shows it live on a local dashboard. Runs entirely on your machine, no external dependencies.

![Dashboard screenshot](assets/dashboard.png)

## Features

- **Live Claude Code telemetry** — local OTLP/HTTP receiver captures every API call (input/output/cache tokens, cost, model, prompt label) within seconds, via Claude Code's native OTEL export.
- **Gemini / Antigravity ingestion** — pulls exact per-call token usage from Antigravity's local language-server RPC.
- **Generic adapter** — `token_logger.py` parses Anthropic, OpenAI, and Gemini response shapes (SDK objects or dicts) for any other script.
- **Dashboard** — auto-refreshing web UI: per-model totals, session grouping, hourly timeline, cost in USD.
- **Cache-aware** — separates `cache_read` / `cache_creation` tokens from fresh input so totals reflect prompt-caching discounts.

## Architecture

```
                ┌─────────────────────────┐
                │   Claude Code session    │
                │  (any project, global    │
                │   env config)            │
                └────────────┬─────────────┘
                              │ OTLP/HTTP logs, every 5s
                              ▼
                ┌─────────────────────────┐
                │  otel_receiver.py        │
                │  :4318  POST /v1/logs    │
                └────────────┬─────────────┘
                              │
┌─────────────────────────┐  │
│ Antigravity / Gemini     │  │
│ language_server (local)  │  │
└────────────┬──────────────┘  │
             │ RPC               │
             ▼                   ▼
┌─────────────────────────┐   ┌──────────────────┐
│ ingest_antigravity_rpc.py│──▶│  token_usage.log  │◀── token_logger.py
│ (via tracker_daemon.py,  │   │  (JSON lines)      │    (generic adapter,
│  polls every 30s)        │   └─────────┬──────────┘     /api/log)
└─────────────────────────┘             │
                                          │ read + aggregate
                                          ▼
                              ┌─────────────────────────┐
                              │  dashboard_server.py     │
                              │  :7823  /api/stats       │
                              │  serves dashboard.html   │
                              └────────────┬─────────────┘
                                            │
                                            ▼
                                   Browser dashboard
                                 (charts, sessions, cost)
```

## Components

| File | Role |
|---|---|
| `otel_receiver.py` | Local OTLP/HTTP server (`:4318`). Receives Claude Code telemetry pushes, writes paired input/output rows to `token_usage.log`. |
| `dashboard_server.py` | Local HTTP server (`:7823`). Aggregates `token_usage.log` and serves `dashboard.html` + `/api/stats`. |
| `dashboard.html` | Single-page dashboard frontend (polls `/api/stats` every 5s). |
| `token_logger.py` | Shared logging library — generic `log_usage()`/`log_raw_usage()` for Anthropic/OpenAI/Gemini response shapes, plus `_append_log()` used by all writers. |
| `ingest_antigravity_rpc.py` | Pulls real per-call Gemini/Antigravity usage via local language-server RPC, dedupes by `responseId`. |
| `tracker_daemon.py` | Background loop (default 30s) that runs `ingest_antigravity_rpc.py` repeatedly. |
| `ingest_claude_code.py` | Backfill tool — scans `~/.claude/projects/*/*.jsonl` transcripts into `token_usage.log`. Not needed for live tracking (otel_receiver covers that), kept for one-off backfills. |
| `token_usage.log` | JSON-lines store, one record per logged call. |

## Setup

### 1. Enable Claude Code telemetry

Add to `~/.claude/settings.json`:

```json
{
  "env": {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318",
    "OTEL_LOGS_EXPORT_INTERVAL": "5000",
    "OTEL_LOG_USER_PROMPTS": "1"
  }
}
```

This is global — applies to Claude Code sessions in any project.

### 2. Requirements

- Python 3.10+ (stdlib only, no `pip install` needed)

## Launch

Start the OTLP receiver (captures Claude Code usage live):

```bash
python3 otel_receiver.py --start    # background
# or
python3 otel_receiver.py            # foreground
```

Start the dashboard:

```bash
python3 dashboard_server.py --start # background
# or
python3 dashboard_server.py         # foreground
```

Open the dashboard:

```
http://localhost:7823
```

Optional — track Gemini/Antigravity usage too:

```bash
python3 tracker_daemon.py --start
```

### Stopping

```bash
python3 otel_receiver.py --stop
python3 dashboard_server.py --stop
python3 tracker_daemon.py --stop
```

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `OTEL_RECEIVER_PORT` | `4318` | otel_receiver listen port |
| `DASHBOARD_PORT` | `7823` | dashboard listen port |
| `TOKEN_LOG_FILE` | `token_usage.log` | shared log file path |
| `TRACKER_POLL_SECONDS` | `30` | Antigravity/Gemini poll interval |

## API

- `GET /api/stats` — aggregated usage JSON (per-model, sessions, timeline, recent calls)
- `POST /api/log` — log usage from an external script: `{"model": ..., "input_tokens": ..., "output_tokens": ..., "label": ...}`
- `POST /api/clear` — wipe `token_usage.log`

## Data format

Each line in `token_usage.log` is a JSON object, e.g.:

```json
{"model": "claude-sonnet-4-6", "input_tokens": 30002, "output_tokens": 0, "cache_read_input_tokens": 29562, "cache_creation_input_tokens": 438, "total_tokens": 30002, "cost_usd": 0.0126426, "source": "claude_code", "session_id": "...", "timestamp": "2026-06-12T22:58:06.517000+00:00", "label": "claude_code"}
```
