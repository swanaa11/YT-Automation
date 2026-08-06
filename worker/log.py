"""
log.py — JSON-lines logging helper for worker modules.

Every module appends structured events to data/logs/run_<run_id>.jsonl.
Inspect with:  tail -f data/logs/run_<id>.jsonl
               python3 -m json.tool < file | less
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / "data" / "logs"


def log_event(run_id: str, event: str, **data) -> None:
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "run_id": run_id, "event": event, **data}
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / f"run_{run_id}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass
    print(f"[{event}] {json.dumps(data, default=str)[:400]}", flush=True)


if __name__ == "__main__":
    # CLI: python3 log.py <run_id> <event> <key=value>...
    if len(sys.argv) < 3:
        print("usage: log.py <run_id> <event> [key=value ...]")
        sys.exit(2)
    run_id, event = sys.argv[1], sys.argv[2]
    kv = {}
    for a in sys.argv[3:]:
        if "=" in a:
            k, v = a.split("=", 1)
            kv[k] = v
    log_event(run_id, event, **kv)
