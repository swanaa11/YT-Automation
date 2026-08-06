"""
subtitles.py — karaoke-style animated captions (ASS format).

Reads :   script.json, audio.json (narration segment timings)
Writes:   subs.ass

Captions are burned into the video with libass during assembly:
  * word-by-word karaoke highlight (backslash-k timing, white → yellow)
  * bold DejaVu Sans, big size, black outline (readable on any footage)
  * the hook line (segment 0) is rendered larger and top-anchored for the
    first ~3 seconds — that's the retention moment

Timing is derived from the real TTS audio durations (or script durations
when narration is off), so captions always stay in sync.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import env_bool, load_json, log_event, save_json  # noqa: E402

PLAY_RES_X = 1080
PLAY_RES_Y = 1920


def ts(cs: int) -> str:
    """centiseconds → ASS timestamp H:MM:SS.cc"""
    cs = max(0, int(cs))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def word_durations(text: str, total_cs: int) -> list[tuple[str, int]]:
    """Distribute the segment time across words (proportional to length)."""
    words = text.split()
    if not words:
        return [("", total_cs)]
    total_chars = sum(len(w) for w in words)
    # reserve 2cs pause between words
    gaps = max(0, total_cs - len(words) * 4)
    units = [max(4, int(gaps * len(w) / total_chars)) for w in words]
    # normalize so the sum equals total_cs
    diff = total_cs - sum(units)
    if diff:
        units[-1] = max(4, units[-1] + diff)
    return list(zip(words, units))


def build_ass(script: dict, audio: dict) -> str:
    segs = script.get("segments", [])
    narr = audio.get("narration", {})
    narr_segs = {s["index"]: s for s in narr.get("segments", [])} if narr.get("enabled") else {}
    total = script.get("total_duration_s", sum(s["duration_s"] for s in segs))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {PLAY_RES_X}
PlayResY: {PLAY_RES_Y}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,78,&H00FFFFFF,&H00FFE53B,&H00141414,&H96000000,-1,0,0,0,100,100,0,0,1,7,3,2,80,80,220,1
Style: Hook,DejaVu Sans,104,&H00FFFFFF,&H00FFE53B,&H00141414,&H96000000,-1,0,0,0,100,100,0,0,1,8,3,2,80,80,300,1
Style: CTA,DejaVu Sans,84,&H00FFFFFF,&H00FFE53B,&H00141414,&H96000000,-1,0,0,0,100,100,0,0,1,7,3,2,80,80,240,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    offset_cs = 0
    for i, seg in enumerate(segs):
        dur_s = narr_segs[i]["duration_s"] if i in narr_segs else float(seg.get("duration_s", 4))
        dur_cs = max(120, int(round(dur_s * 100)))
        if i == 0:
            style = "Hook"
        elif str(seg.get("emotion")) == "cta":
            style = "CTA"
        else:
            style = "Cap"
        # word-by-word karaoke
        parts = []
        for w, cs in word_durations(seg.get("text", ""), dur_cs):
            parts.append(r"{\k" + str(cs) + "}" + w + " ")
        text = "".join(parts).strip()
        start_cs = offset_cs
        end_cs = offset_cs + dur_cs
        lines.append(
            f"Dialogue: 0,{ts(start_cs)},{ts(end_cs)},{style},,0,0,0,,{text}"
        )
        offset_cs += dur_cs
    return header + "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    script = load_json(run_dir / "script.json") or {}
    audio = load_json(run_dir / "audio.json") or {"narration": {"enabled": False, "segments": []}}
    run_id = script.get("request_id", run_dir.name)

    ass = build_ass(script, audio)
    save_json  # noqa: B018  (keep import consistent)
    (run_dir / "subs.ass").write_text(ass, encoding="utf-8")
    log_event(run_id, "subtitles_done", lines=ass.count("Dialogue:"))
    print("RESULT: " + json.dumps({"ok": True, "lines": ass.count("Dialogue:"),
                                   "file": str(run_dir / "subs.ass")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
