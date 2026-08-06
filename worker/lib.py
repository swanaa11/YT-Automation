"""
lib.py — shared helpers for all YT-Automation worker scripts.

Every worker script follows the same contract:
    python3 worker/<module>.py --dir /data/runs/<run_id>

Inputs/Outputs are JSON files inside the run directory:
    request.json   (in)   topic, reference, notes        — written by the email intake
    brief.json     (out)  trend research                  — module 04
    script.json    (out)  script + segments               — module 05
    assets.json    (out)  clips + music manifest          — module 06
    audio.json     (out)  narration/music mix plan        — module 07
    subs.ass       (out)  karaoke subtitles               — module 07/08
    video.mp4      (out)  final 1080x1920 Short           — module 08
    captions.json  (out)  title/description/hashtags      — module 09
    upload.json    (out)  video id + url                  — module 10

This directory-based contract is what makes every module swappable:
replace any script with your own implementation as long as it honours
the same file in/out contract.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

# ─────────────────────────────── env ───────────────────────────────

_ENV_LOADED = False


def load_env() -> None:
    """Load .env from repo root (and the container's /data if present)."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    try:
        from dotenv import load_dotenv
        # Walk up from the script location to find the repo root .env
        here = Path(__file__).resolve()
        for cand in [here.parent.parent / ".env", Path("/data/.env"), Path(os.getcwd()) / ".env"]:
            if cand.exists():
                load_dotenv(cand, override=False)
                logging.getLogger("lib").info("loaded env from %s", cand)
                break
    except ImportError:
        pass
    _ENV_LOADED = True


def env(name: str, default: str = "") -> str:
    load_env()
    return os.environ.get(name, default)


def env_bool(name: str, default: bool = False) -> bool:
    v = env(name, "").strip().lower()
    if not v:
        return default
    return v in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)))
    except ValueError:
        return default


def env_json(name: str, default: dict | list | None = None):
    raw = env(name, "").strip()
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


# ─────────────────────────────── paths ───────────────────────────────

_REPO_DATA = Path(__file__).resolve().parent.parent / "data"


def _dir(name: str, default_rel: str) -> Path:
    """Resolve a data dir: env override → container default → repo-local.

    The env defaults are the container paths (/data/...). When running outside
    the container (laptop smoke tests) those are unusable, so fall back to
    ./data inside the repo.
    """
    raw = env(name, "").strip()
    if raw:
        p = Path(raw)
        # usable if it exists and is writable, or its parent is creatable
        try:
            p.mkdir(parents=True, exist_ok=True)
            test = p / ".probe"
            test.write_text("x")
            test.unlink()
            return p
        except OSError:
            pass  # fall through to repo-local
    p = _REPO_DATA / default_rel
    p.mkdir(parents=True, exist_ok=True)
    return p


def runs_dir() -> Path:
    return _dir("RUNS_DIR", "runs")


def state_dir() -> Path:
    return _dir("STATE_DIR", "state")


def log_dir() -> Path:
    return _dir("LOG_DIR", "logs")


def cache_dir() -> Path:
    return _dir("CACHE_DIR", "cache")


def state_db() -> str:
    raw = env("STATE_DB", "").strip()
    if raw:
        p = Path(raw)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            return str(p)
        except OSError:
            pass
    return str(state_dir() / "yt_state.db")


def ensure_dirs(run_dir: Path) -> None:
    for d in [runs_dir(), state_dir(), log_dir(), cache_dir(), run_dir, run_dir / "assets"]:
        d.mkdir(parents=True, exist_ok=True)


# ─────────────────────────────── io ───────────────────────────────

def load_json(path: str | Path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        with open(p, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return default


def save_json(path: str | Path, data, pretty: bool = True) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2 if pretty else None, ensure_ascii=False)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len] or "topic"


# ─────────────────────────────── logging ───────────────────────────────

def log_event(run_id: str, event: str, **data) -> None:
    """Append one JSON line to logs/run_<run_id>.jsonl (also echo to console)."""
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "run_id": run_id, "event": event, **data}
    try:
        log_dir().mkdir(parents=True, exist_ok=True)
        with open(log_dir() / f"run_{run_id}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass
    print(f"[{event}] {json.dumps(data, default=str)[:400]}", flush=True)


def run_cmd(cmd: list[str], timeout: int = 900, cwd: str | None = None) -> subprocess.CompletedProcess:
    """Run a shell command; raise on failure. Used for ffmpeg/ffprobe/edge-tts."""
    logging.getLogger("lib").info("run: %s", " ".join(str(c) for c in cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(str(c) for c in cmd)}\n"
            f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
        )
    return proc


def probe_duration(path: str | Path) -> float:
    """Duration in seconds via ffprobe."""
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return 0.0
    proc = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(p)],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        return 0.0
    try:
        return float(json.loads(proc.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError):
        return 0.0


def probe_resolution(path: str | Path) -> tuple[int, int]:
    """(width, height) of first video stream."""
    proc = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-select_streams", "v:0",
         "-show_streams", str(path)],
        capture_output=True, text=True, timeout=120,
    )
    try:
        s = json.loads(proc.stdout)["streams"][0]
        return int(s.get("width", 0)), int(s.get("height", 0))
    except (KeyError, ValueError, IndexError, json.JSONDecodeError):
        return 0, 0


# ─────────────────────────────── retry / backoff ───────────────────────────────

class RateLimitedError(Exception):
    """HTTP 429 or provider quota error — safe to retry with backoff."""


def backoff_sleep(attempt: int, base: float = 2.0, cap: float = 60.0) -> None:
    """Exponential backoff + jitter (attempt is 0-based)."""
    delay = min(base * (2 ** attempt), cap) + random.uniform(0, 0.5 * base)
    time.sleep(delay)


def with_retry(fn, attempts: int = 3, base: float = 2.0, cap: float = 60.0,
               retry_on: tuple = (RateLimitedError,), label: str = "op"):
    """Call fn() with exponential backoff. fn should raise RateLimitedError for
    retryable conditions (429/5xx). Raises the last error after `attempts`."""
    last_err = None
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on as err:
            last_err = err
            logging.getLogger("lib").warning("%s attempt %d/%d failed: %s",
                                             label, attempt + 1, attempts, err)
            if attempt < attempts - 1:
                backoff_sleep(attempt, base, cap)
    assert last_err is not None
    raise last_err


# ─────────────────────────────── misc ───────────────────────────────

def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def extract_youtube_id(url: str) -> str | None:
    """Pull a YouTube video id out of any common URL shape."""
    if not url:
        return None
    patterns = [
        r"(?:youtube\.com|youtu\.be)/(?:watch\?v=|shorts/|embed/|v/)?([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def http_get_json(url: str, headers: dict | None = None, params: dict | None = None,
                  timeout: int = 30) -> dict:
    """GET → JSON with basic error surfacing (raises RateLimitedError on 429)."""
    import requests
    resp = requests.get(url, headers=headers or {}, params=params, timeout=timeout)
    if resp.status_code == 429:
        raise RateLimitedError(f"429 from {url}")
    if resp.status_code >= 500:
        raise RateLimitedError(f"{resp.status_code} from {url}")
    resp.raise_for_status()
    return resp.json()


def http_download(url: str, dest: str | Path, headers: dict | None = None,
                  timeout: int = 120) -> Path:
    """Stream-download a file; raises RateLimitedError on 429."""
    import requests
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, headers=headers or {}, stream=True, timeout=timeout) as r:
        if r.status_code == 429:
            raise RateLimitedError(f"429 while downloading {url}")
        if r.status_code >= 500:
            raise RateLimitedError(f"{r.status_code} while downloading {url}")
        r.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1 << 16):
                fh.write(chunk)
    return dest


def cli_args(required: list[str], optional: list[str] | None = None):
    """Minimal argparse wrapper: --dir <run dir> plus optional flags."""
    import argparse
    ap = argparse.ArgumentParser()
    for r in required:
        ap.add_argument(f"--{r}", required=True)
    for o in optional or []:
        ap.add_argument(f"--{o}")
    return ap.parse_args()
