"""
dedupe.py — duplicate-content prevention.

SQLite state database (data/state/yt_state.db):

  runs      — one row per pipeline run (topic hash + status + video refs)
  messages  — Gmail message IDs already processed (stops re-processing)

CLI:
  python3 worker/dedupe.py check-topic --topic "..." [--window-days 14]
  python3 worker/dedupe.py seen-msg    --msg-id <gmail-id>
  python3 worker/dedupe.py mark-msg    --msg-id <gmail-id> [--request-id X]
  python3 worker/dedupe.py record-run  --request-id X --topic Y --status started
  python3 worker/dedupe.py update-run  --request-id X --field status --value uploaded
  python3 worker/dedupe.py recent-runs [--limit 10]

Exit codes: 0 = OK (not duplicate / not seen), 1 = duplicate / seen, 2 = error.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time

from lib import env_int, iso_now, sha256, state_db, state_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    request_id  TEXT PRIMARY KEY,
    topic       TEXT NOT NULL,
    topic_hash  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'started',
    title       TEXT DEFAULT '',
    video_id    TEXT DEFAULT '',
    video_url   TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    msg_id       TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL,
    request_id   TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_runs_hash ON runs(topic_hash, created_at);
"""


def connect() -> sqlite3.Connection:
    state_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_db(), timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def check_topic(topic: str, window_days: int) -> bool:
    """True if this topic was already processed within the window."""
    conn = connect()
    try:
        h = sha256(topic.strip().lower())
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%S%z",
                               time.localtime(time.time() - window_days * 86400))
        row = conn.execute(
            "SELECT request_id, topic, status, created_at FROM runs "
            "WHERE topic_hash = ? AND created_at >= ? LIMIT 1",
            (h, cutoff)).fetchone()
        return row is not None
    finally:
        conn.close()


def seen_msg(msg_id: str) -> bool:
    conn = connect()
    try:
        return conn.execute("SELECT 1 FROM messages WHERE msg_id = ?",
                            (msg_id,)).fetchone() is not None
    finally:
        conn.close()


def mark_msg(msg_id: str, request_id: str = "") -> None:
    conn = connect()
    try:
        conn.execute("INSERT OR REPLACE INTO messages (msg_id, processed_at, request_id) "
                     "VALUES (?,?,?)", (msg_id, iso_now(), request_id))
        conn.commit()
    finally:
        conn.close()


def record_run(request_id: str, topic: str, status: str = "started", title: str = "",
               video_id: str = "", video_url: str = "") -> None:
    conn = connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO runs (request_id, topic, topic_hash, status, title, "
            "video_id, video_url, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (request_id, topic, sha256(topic.strip().lower()), status, title,
             video_id, video_url, iso_now(), iso_now()))
        conn.commit()
    finally:
        conn.close()


def update_run(request_id: str, field: str, value: str) -> None:
    allowed = {"status", "title", "video_id", "video_url"}
    if field not in allowed:
        raise ValueError(f"field must be one of {allowed}")
    conn = connect()
    try:
        conn.execute(f"UPDATE runs SET {field} = ?, updated_at = ? WHERE request_id = ?",
                     (value, iso_now(), request_id))
        conn.commit()
    finally:
        conn.close()


def recent_runs(limit: int = 10) -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT request_id, topic, status, title, video_url, created_at "
            "FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [{"request_id": r[0], "topic": r[1], "status": r[2], "title": r[3],
                 "video_url": r[4], "created_at": r[5]} for r in rows]
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="YT-Automation dedupe store")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check-topic")
    p.add_argument("--topic", required=True)
    p.add_argument("--window-days", type=int, default=env_int("DEDUPE_WINDOW_DAYS", 14))
    p = sub.add_parser("seen-msg"); p.add_argument("--msg-id", required=True)
    p = sub.add_parser("mark-msg"); p.add_argument("--msg-id", required=True)
    p.add_argument("--request-id", default="")
    p = sub.add_parser("record-run")
    p.add_argument("--request-id", required=True)
    p.add_argument("--topic", required=True)
    p.add_argument("--status", default="started")
    p.add_argument("--title", default="")
    p.add_argument("--video-id", default="")
    p.add_argument("--video-url", default="")
    p = sub.add_parser("update-run")
    p.add_argument("--request-id", required=True)
    p.add_argument("--field", required=True)
    p.add_argument("--value", required=True)
    p = sub.add_parser("recent-runs")
    p.add_argument("--limit", type=int, default=10)

    args = ap.parse_args()
    try:
        if args.cmd == "check-topic":
            dup = check_topic(args.topic, args.window_days)
            print("DUPLICATE" if dup else "OK")
            return 1 if dup else 0
        if args.cmd in ("seen-msg",):
            seen = seen_msg(args.msg_id)
            print("SEEN" if seen else "NEW")
            return 1 if seen else 0
        if args.cmd == "mark-msg":
            mark_msg(args.msg_id, args.request_id)
            print("OK")
            return 0
        if args.cmd == "record-run":
            record_run(args.request_id, args.topic, args.status, args.title,
                       args.video_id, args.video_url)
            print("OK")
            return 0
        if args.cmd == "update-run":
            update_run(args.request_id, args.field, args.value)
            print("OK")
            return 0
        if args.cmd == "recent-runs":
            print(json.dumps(recent_runs(args.limit), indent=2, ensure_ascii=False))
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
