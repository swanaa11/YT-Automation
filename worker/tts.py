"""
tts.py — module 07.

Reads :   script.json, assets.json
Writes:   audio.json  {
            "mode": "narration" | "music" | "narration+music",
            "narration": {"enabled": bool, "voice": str,
                          "segments": [{"index", "path", "duration_s", "text"}]},
            "music": {"enabled": bool, "path", "volume"},
            "degraded": bool   (true when narration fell back to silence)
          }

Voice is Microsoft Edge TTS (free, no API key) — per-niche voice mapping,
configurable via EDGE_TTS_VOICE / EDGE_TTS_VOICE_MAP env. If Edge TTS is
unreachable the video still renders: narration becomes timed silence and the
video plays music + karaoke subtitles (degraded=true is reported to the
completion email so you know).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import (env, env_json, iso_now, load_json, log_event, probe_duration,  # noqa: E402
                 run_cmd, save_json)

DEFAULT_VOICES = {
    "gaming": "en-US-GuyNeural", "animals": "en-US-JennyNeural",
    "facts": "en-US-ChristopherNeural", "motivation": "en-US-GuyNeural",
    "movie": "en-US-JennyNeural", "travel": "en-US-AriaNeural",
    "food": "en-US-JennyNeural", "fitness": "en-US-GuyNeural",
    "tech": "en-US-ChristopherNeural", "default": "en-US-JennyNeural",
}


def pick_voice(niche: str) -> str:
    over = env("EDGE_TTS_VOICE", "").strip()
    if over:
        return over
    m = env_json("EDGE_TTS_VOICE_MAP", {}) or {}
    if niche in m:
        return str(m[niche])
    return DEFAULT_VOICES.get(niche, DEFAULT_VOICES["default"])


def edge_tts(text: str, voice: str, out_path: Path, rate: str = "+8%") -> bool:
    """Synthesize one line. Returns False on failure (caller falls back)."""
    try:
        import edge_tts
        async def _run() -> None:
            com = edge_tts.Communicate(text, voice, rate=rate)
            await com.save(str(out_path))
        asyncio.run(_run())
        return out_path.exists() and out_path.stat().st_size > 500
    except Exception as exc:  # noqa: BLE001
        log_event("", "edge_tts_error", reason=str(exc)[:200])  # logged at caller too
        return False


def silence_audio(out_path: Path, duration_s: float) -> None:
    """Timed silence — keeps subtitle timing intact when TTS is down."""
    run_cmd(["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono",
             "-t", f"{duration_s:.2f}", "-c:a", "libmp3lame", "-q:a", "9", str(out_path)])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    script = load_json(run_dir / "script.json") or {}
    assets = load_json(run_dir / "assets.json") or {}
    run_id = script.get("request_id", run_dir.name)

    niche = script.get("niche", "default")
    style = str(script.get("voice_style") or "narration+music")
    want_narration = style in ("narration", "narration+music")
    want_music = style in ("music", "narration+music")

    log_event(run_id, "voice_start", style=style, niche=niche)
    voice = pick_voice(niche)

    narration_on = False
    segments_audio = []
    if want_narration:
        voice_ok = False
        for i, seg in enumerate(script.get("segments", [])):
            out = run_dir / "assets" / f"narr_{i}.mp3"
            text = seg.get("text", "")
            ok = False
            for attempt in range(3):  # retry TTS up to 3x
                ok = edge_tts(text, voice, out)
                if ok:
                    break
            if not ok:
                silence_audio(out, float(seg.get("duration_s", 4.0)))
                log_event(run_id, "voice_fallback_silence", index=i, reason="edge-tts failed")
            else:
                voice_ok = True
            segments_audio.append({"index": i, "path": str(out),
                                   "duration_s": round(probe_duration(out), 2),
                                   "text": text})
        narration_on = voice_ok  # degraded if none of the lines could be spoken

    music_on = want_music and bool(assets.get("music", {}).get("path"))
    music_path = assets.get("music", {}).get("path") if music_on else None

    audio = {
        "mode": style,
        "narration": {
            "enabled": narration_on and want_narration,
            "voice": voice,
            "segments": segments_audio,
        },
        "music": {"enabled": music_on, "path": music_path,
                  "volume": assets.get("music", {}).get("volume", 0.16)},
        "degraded": bool(want_narration and segments_audio and not narration_on),
        "created_at": iso_now(),
    }
    save_json(run_dir / "audio.json", audio)
    log_event(run_id, "voice_done", narration=audio["narration"]["enabled"],
              music=audio["music"]["enabled"], degraded=audio["degraded"], voice=voice)
    print("RESULT: " + json.dumps({"ok": True,
                                   "narration": audio["narration"]["enabled"],
                                   "music": audio["music"]["enabled"],
                                   "voice": voice,
                                   "degraded": audio["degraded"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
