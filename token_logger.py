"""
token_logger.py — Tracks Anthropic API token usage to a log file.
Drop this into any project and wrap your API calls with log_usage().
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────
DEFAULT_LOG_PATH = Path(__file__).parent / "token_usage.log"
LOG_FILE = Path(os.getenv("TOKEN_LOG_FILE", DEFAULT_LOG_PATH))


# ── Core logger ───────────────────────────────────────────────────────────────
def extract_usage(response) -> tuple[str, int, int]:
    """Extract model, input_tokens, and output_tokens from any supported response object or dict."""
    model = "unknown"
    input_tokens = 0
    output_tokens = 0

    if not response:
        return model, input_tokens, output_tokens

    # Case 1: Response is a dictionary
    if isinstance(response, dict):
        model = response.get("model") or response.get("model_name") or "unknown"
        # Check Anthropic/OpenAI usage structure
        usage = response.get("usage")
        if isinstance(usage, dict):
            input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or 0
        # Check Gemini usage structure
        usage_metadata = response.get("usage_metadata") or response.get("usageMetadata")
        if isinstance(usage_metadata, dict):
            input_tokens = usage_metadata.get("prompt_token_count") or usage_metadata.get("promptTokenCount") or 0
            output_tokens = usage_metadata.get("candidates_token_count") or usage_metadata.get("candidatesTokenCount") or 0
        return model, input_tokens, output_tokens

    # Case 2: Response is an object (SDK response)
    # Get model name
    if hasattr(response, "model"):
        model = getattr(response, "model")
    elif hasattr(response, "model_name"):
        model = getattr(response, "model_name")

    # Get token counts
    if hasattr(response, "usage"):
        usage = getattr(response, "usage")
        if usage:
            if hasattr(usage, "input_tokens"):
                input_tokens = getattr(usage, "input_tokens", 0) or 0
                output_tokens = getattr(usage, "output_tokens", 0) or 0
            elif hasattr(usage, "prompt_tokens"):
                input_tokens = getattr(usage, "prompt_tokens", 0) or 0
                output_tokens = getattr(usage, "completion_tokens", 0) or 0
    elif hasattr(response, "usage_metadata"):
        usage_meta = getattr(response, "usage_metadata")
        if usage_meta:
            input_tokens = getattr(usage_meta, "prompt_token_count", 0) or 0
            output_tokens = getattr(usage_meta, "candidates_token_count", 0) or 0
    elif hasattr(response, "usageMetadata"):
        usage_meta = getattr(response, "usageMetadata")
        if usage_meta:
            input_tokens = getattr(usage_meta, "promptTokenCount", 0) or 0
            output_tokens = getattr(usage_meta, "candidatesTokenCount", 0) or 0

    return str(model), int(input_tokens), int(output_tokens)


def log_usage(response, label: str = "") -> dict:
    """
    Log token usage from an Anthropic, Gemini, OpenAI, or dict API response.
    """
    try:
        model, input_tokens, output_tokens = extract_usage(response)
    except Exception as e:
        print(f"[tokens] Warning: failed to parse response usage dynamically: {e}")
        model, input_tokens, output_tokens = "unknown", 0, 0

    record = {
        "timestamp":                  datetime.now(timezone.utc).isoformat(),
        "label":                      label or "unlabeled",
        "model":                      model,
        "input_tokens":               input_tokens,
        "output_tokens":              output_tokens,
        "total_tokens":               input_tokens + output_tokens,
    }

    _append_log(record)
    _print_summary(record)
    return record


def log_raw_usage(model: str, input_tokens: int, output_tokens: int, label: str = "") -> dict:
    """Log token usage using explicit values instead of a response object."""
    record = {
        "timestamp":                  datetime.now(timezone.utc).isoformat(),
        "label":                      label or "unlabeled",
        "model":                      model,
        "input_tokens":               input_tokens,
        "output_tokens":              output_tokens,
        "total_tokens":               input_tokens + output_tokens,
    }
    _append_log(record)
    _print_summary(record)
    return record


def _append_log(record: dict):
    """Append a JSON line to the log file."""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _print_summary(record: dict):
    """Print a one-line summary to stdout."""
    cache_info = ""
    cache_read = record.get("cache_read_input_tokens", 0)
    if cache_read:
        cache_info = f" | cache_read={cache_read}"
    print(
        f"[tokens] {record['label']} | model={record['model']} "
        f"| in={record['input_tokens']} out={record['output_tokens']} "
        f"total={record['total_tokens']}{cache_info}"
    )


# ── Session totals ─────────────────────────────────────────────────────────────
class TokenTracker:
    """
    Accumulate totals across multiple calls in a single session.

    Example:
        tracker = TokenTracker()
        response = client.messages.create(...)
        tracker.track(response, label="step_1")
        tracker.summary()           # print running totals
    """

    def __init__(self):
        self.records: list[dict] = []

    def track(self, response, label: str = "") -> dict:
        record = log_usage(response, label=label)
        self.records.append(record)
        return record

    def summary(self):
        if not self.records:
            print("No API calls tracked yet.")
            return

        total_in  = sum(r["input_tokens"]  for r in self.records)
        total_out = sum(r["output_tokens"] for r in self.records)
        total     = total_in + total_out
        models    = {r["model"] for r in self.records}

        print("\n─── Token Session Summary ───────────────────────────────")
        print(f"  Calls tracked : {len(self.records)}")
        print(f"  Models used   : {', '.join(sorted(models))}")
        print(f"  Input tokens  : {total_in:,}")
        print(f"  Output tokens : {total_out:,}")
        print(f"  Total tokens  : {total:,}")
        print("─────────────────────────────────────────────────────────\n")


# ── Log reader ─────────────────────────────────────────────────────────────────
def read_log(log_file: Path = LOG_FILE) -> list[dict]:
    """Parse the log file and return a list of records."""
    if not log_file.exists():
        return []
    records = []
    with log_file.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return records


def print_log_summary(log_file: Path = LOG_FILE):
    """Print aggregate stats from the full log file."""
    records = read_log(log_file)
    if not records:
        print(f"No records found in {log_file}")
        return

    from collections import defaultdict
    by_model: dict[str, dict] = defaultdict(lambda: {"calls": 0, "input": 0, "output": 0})

    for r in records:
        m = r["model"]
        by_model[m]["calls"]  += 1
        by_model[m]["input"]  += r["input_tokens"]
        by_model[m]["output"] += r["output_tokens"]

    print(f"\n─── Full Log Summary ({log_file}) ───────────────────────")
    print(f"  Total records : {len(records)}")
    print(f"  Date range    : {records[0]['timestamp'][:10]} → {records[-1]['timestamp'][:10]}")
    print()
    for model, stats in sorted(by_model.items()):
        total = stats["input"] + stats["output"]
        print(f"  {model}")
        print(f"    calls={stats['calls']}  in={stats['input']:,}  out={stats['output']:,}  total={total:,}")
    print("─────────────────────────────────────────────────────────\n")


# ── CLI & Self Check ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Log token usage dynamically to token_usage.log")
    parser.add_argument("--model", type=str, help="Model name (e.g. gemini-2.5-flash, claude-3-5-sonnet)")
    parser.add_argument("--prompt", type=int, help="Prompt token count")
    parser.add_argument("--completion", type=int, help="Completion token count")
    parser.add_argument("--label", type=str, default="cli", help="Optional call tag/label")
    parser.add_argument("--demo", action="store_true", help="Run self-check demo using mock data")

    args, unknown = parser.parse_known_args()
    
    if args.demo:
        # Run local self-check demo using mock responses to test dynamic parsing
        print("\n[demo] Running self-check...")
        
        # 1. Test Anthropic mock response
        class MockAnthropicUsage:
            input_tokens = 450
            output_tokens = 120
        class MockAnthropicResponse:
            model = "claude-3-5-sonnet-demo"
            usage = MockAnthropicUsage()
            
        print("[demo] Parsing Anthropic style...")
        log_usage(MockAnthropicResponse(), label="demo_claude")

        # 2. Test Gemini mock response
        class MockGeminiUsage:
            prompt_token_count = 820
            candidates_token_count = 210
        class MockGeminiResponse:
            model_name = "models/gemini-2.5-flash-demo"
            usage_metadata = MockGeminiUsage()
            
        print("[demo] Parsing Gemini style...")
        log_usage(MockGeminiResponse(), label="demo_gemini")

        # 3. Test Dictionary response
        mock_dict = {
            "model": "gpt-4o-mini-demo",
            "usage": {
                "prompt_tokens": 150,
                "completion_tokens": 85
            }
        }
        print("[demo] Parsing Dict/OpenAI style...")
        log_usage(mock_dict, label="demo_dict")
        
        print_log_summary()
    elif args.model and (args.prompt is not None) and (args.completion is not None):
        # Direct CLI logging
        log_raw_usage(args.model, args.prompt, args.completion, label=args.label)
        print_log_summary()
    else:
        # Default behavior: Show the summary of actual log file usage
        print_log_summary()

