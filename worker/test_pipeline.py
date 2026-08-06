"""
test_pipeline.py — offline end-to-end smoke test for the worker pipeline.

Runs every module back-to-back with NO API keys (all fallback paths get
exercised) and verifies the final video renders. Requires ffmpeg + python
deps from requirements.txt.

Usage:
  python3 worker/test_pipeline.py                # full 30-60s render (~1-3 min)
  python3 worker/test_pipeline.py --topic "Funny cat fails"
  python3 worker/test_pipeline.py --dry          # stop after captions (no render)

Exit code 0 = whole pipeline works on this machine.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "data" / "runs"
ENV = dict(os.environ)


def step(name: str, script: str, run_dir: Path, extra_env: dict | None = None) -> dict:
    print(f"\n── {name} ──", flush=True)
    e = dict(ENV)
    if extra_env:
        e.update(extra_env)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "worker" / script), "--dir", str(run_dir)],
        capture_output=True, text=True, timeout=3600, env=e, cwd=ROOT,
    )
    tail = (proc.stdout or "")[-3000:]
    if proc.returncode != 0:
        print(tail)
        print("STDERR:", (proc.stderr or "")[-2000:])
        raise SystemExit(f"STEP FAILED: {name}")
    # last line should be "RESULT: {json}"
    result = {}
    for line in reversed((proc.stdout or "").splitlines()):
        if line.startswith("RESULT:"):
            result = json.loads(line[len("RESULT:"):].strip())
            break
    ok = result.get("ok")
    print(f"→ {result}")
    if not ok:
        raise SystemExit(f"STEP REPORTED NOT OK: {name}: {result}")
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", default="GTA V funny moments with NPCs")
    ap.add_argument("--reference", default="", help="optional reference short URL")
    ap.add_argument("--notes", default="Focus on hilarious NPC interactions")
    ap.add_argument("--dry", action="store_true", help="stop after captions (no ffmpeg render)")
    args = ap.parse_args()

    RUNS.mkdir(parents=True, exist_ok=True)
    run_id = f"test-{time.strftime('%Y%m%d-%H%M%S')}"
    run_dir = RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    request = {
        "request_id": run_id,
        "topic": args.topic,
        "reference_url": args.reference,
        "notes": args.notes,
        "source_email": "test@local",
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (run_dir / "request.json").write_text(json.dumps(request, indent=2), encoding="utf-8")
    print(f"run dir: {run_dir}")

    # Force fallback-only mode unless real keys are already in the environment
    e = dict(ENV)
    if not e.get("GEMINI_API_KEY") and not e.get("OPENROUTER_API_KEY") \
            and e.get("LLM_PROVIDER", "gemini") != "ollama":
        e["LLM_PROVIDER"] = "none"
    if not e.get("PEXELS_API_KEY"):
        e.pop("PEXELS_API_KEY", None)
    if not e.get("PIXABAY_API_KEY"):
        e.pop("PIXABAY_API_KEY", None)
    e.setdefault("RUNS_DIR", str(ROOT / "data" / "runs"))
    e.setdefault("STATE_DIR", str(ROOT / "data" / "state"))
    e.setdefault("LOG_DIR", str(ROOT / "data" / "logs"))
    e.setdefault("CACHE_DIR", str(ROOT / "data" / "cache"))

    step("04 Trend Research", "trend_research.py", run_dir, e)
    step("05 Script Generation", "script_gen.py", run_dir, e)
    step("06 Asset Collection", "asset_fetch.py", run_dir, e)
    step("07 Voice Generation", "tts.py", run_dir, e)
    step("07b Subtitles", "subtitles.py", run_dir, e)
    step("09 Captions/SEO", "captions_seo.py", run_dir, e)

    if args.dry:
        print("\nDRY RUN OK — stopped before render.")
        return 0

    r = step("08 Video Assembly", "assemble.py", run_dir, e)
    video = Path(r["video"])
    assert video.exists() and video.stat().st_size > 100_000, "video missing or tiny"

    # verify dimensions + duration with ffprobe
    probe = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format",
         str(video)],
        capture_output=True, text=True, timeout=120)
    info = json.loads(probe.stdout)
    vstream = next(s for s in info["streams"] if s["codec_type"] == "video")
    dur = float(info["format"]["duration"])
    print(f"\n✔ video: {vstream['width']}x{vstream['height']} @ {vstream.get('r_frame_rate')}, "
          f"{dur:.1f}s, {video.stat().st_size/1e6:.1f} MB")
    assert vstream["width"] == 1080 and vstream["height"] == 1920, "wrong resolution"
    assert 20 <= dur <= 75, f"suspicious duration {dur}"
    assert any(s["codec_type"] == "audio" for s in info["streams"]), "no audio track"

    print("\n✅ PIPELINE OK — full offline run works on this machine.")
    print(f"   video: {video}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
