"""
report.py — module 11 (final step of the orchestrator).

Reads :   captions.json, upload.json, audio.json, script.json, video.mp4
Writes:   report.json   — the single source for the completion email:
            {ok, video_id, video_url, title, description, hashtags,
             uploaded_at, privacy, duration_s, size_mb, warnings[], module_errors[]}

Warnings collected: degraded narration, missing reference analysis,
LLM fallbacks, missing music, etc. The orchestrator reads report.json and
sends it by email (see the n8n completion-email step).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import (iso_now, load_json, log_event, probe_duration, save_json)  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    captions = load_json(run_dir / "captions.json") or {}
    upload = load_json(run_dir / "upload.json") or {}
    audio = load_json(run_dir / "audio.json") or {}
    script = load_json(run_dir / "script.json") or {}
    brief = load_json(run_dir / "brief.json") or {}
    run_id = (captions.get("request_id") or script.get("request_id") or run_dir.name)

    warnings: list[str] = []
    errors: list[str] = []

    if audio.get("degraded"):
        warnings.append("TTS unavailable — video rendered with music + captions only "
                        "(no narration). Check edge-tts and network.")
    if (brief.get("generated_by") or "").startswith("fallback"):
        warnings.append("Trend research used the rule-based fallback "
                        "(no LLM/API key or LLM failure).")
    if (script.get("generated_by") or "").startswith("fallback"):
        warnings.append("Script used the template fallback (LLM unavailable).")
    if (captions.get("generated_by") or "").startswith("fallback"):
        warnings.append("Captions/SEO used the template fallback (LLM unavailable).")
    if not (audio.get("music") or {}).get("enabled"):
        warnings.append("No background music (no API key and no public-domain source).")
    if (audio.get("narration") or {}).get("enabled") is False and \
            script.get("voice_style") in ("narration", "narration+music"):
        warnings.append("Narration disabled unexpectedly.")

    video = run_dir / "video.mp4"
    dur = probe_duration(video) if video.exists() else 0.0
    size_mb = round(video.stat().st_size / 1e6, 2) if video.exists() else 0.0

    ok = bool(upload.get("video_id")) and video.exists()
    if not upload.get("video_id"):
        errors.append("upload.json missing video_id — the video was not uploaded "
                      "(check the Upload module / YouTube credentials).")

    report = {
        "ok": ok,
        "request_id": run_id,
        "topic": script.get("topic", brief.get("topic", "")),
        "video_id": upload.get("video_id", ""),
        "video_url": upload.get("url", "") or (f"https://youtu.be/{upload['video_id']}"
                                               if upload.get("video_id") else ""),
        "title": captions.get("title", ""),
        "description": captions.get("description", ""),
        "hashtags": captions.get("hashtags", []),
        "tags": captions.get("tags", ""),
        "privacy": upload.get("privacy", "unlisted"),
        "uploaded_at": upload.get("uploaded_at", ""),
        "duration_s": dur,
        "size_mb": size_mb,
        "video_path": str(video) if video.exists() else "",
        "warnings": warnings,
        "errors": errors,
        "created_at": iso_now(),
    }
    save_json(run_dir / "report.json", report)
    log_event(run_id, "report_done", ok=ok, warnings=len(warnings), errors=len(errors))
    print("RESULT: " + json.dumps({"ok": ok, "video_url": report["video_url"],
                                   "warnings": len(warnings), "errors": len(errors)}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
