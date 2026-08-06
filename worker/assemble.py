"""
assemble.py — module 08.

Reads :   script.json, assets.json, audio.json, subs.ass (auto-generated if missing)
Writes:   video.mp4   (1080x1920, 30 fps, H.264 + AAC, faststart)

FFmpeg pipeline built dynamically:
  * per clip:  loop-if-short → upscale → crop 9:16 → Ken Burns zoompan (in/out
               alternating, subtle pan) → 30 fps
  * transitions: xfade chain (fade / slide / circle / dissolve …) 0.4 s
  * captions: karaoke .ass burned via libass
  * hook line: drawtext overlay for the first ~3 seconds (if DRAW_HOOK_TEXT)
  * audio: narration segments adelay'd + amixed → sidechain-compresses the
           music (auto-ducking) → loudnorm (-14 LUFS) → fade in/out

Everything is derived from the JSON manifests, so changing any upstream module
(topic, script, voice, music) never requires touching this code.
"""
from __future__ import annotations

import argparse
import glob
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import (env, env_bool, env_float, env_int, iso_now, load_json,  # noqa: E402
                 log_event, probe_duration, run_cmd)
from subtitles import build_ass  # noqa: E402

W, H = 1080, 1920
FPS = 30
XFADE = 0.4
TRANSITIONS = ["fade", "slideleft", "slideup", "circleopen", "dissolve",
               "wipeleft", "smoothleft", "radial"]

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/system/fonts/DejaVuSans.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def find_font() -> str | None:
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return p
    hits = glob.glob("/usr/share/fonts/**/*[Bb]old*.ttf", recursive=True)
    return hits[0] if hits else None


def seg_durations(script: dict, audio: dict) -> list[float]:
    """Per-segment on-screen durations (use real TTS durations when enabled)."""
    narr = audio.get("narration", {})
    segs = script.get("segments", [])
    if narr.get("enabled") and narr.get("segments"):
        by_index = {s["index"]: s["duration_s"] for s in narr["segments"]}
        return [float(by_index.get(i, segs[i].get("duration_s", 4))) for i in range(len(segs))]
    return [float(s.get("duration_s", 4)) for s in segs]


def build_video_filter(assets: dict, durations: list[float]) -> tuple[str, float, str]:
    """Returns (filtergraph, total_visual_duration, final_output_label).

    Rules (empirically verified against ffmpeg 7.x):
    * xfade consumes the FIRST input up to (offset + XFADE) and resumes the
      SECOND input from its own time = XFADE after the transition. So every
      clip must be LONGER than its display duration. We therefore loop every
      clip (-stream_loop -1) and never trim before xfade; the output is cut
      with `-t total`.
    * Transition k starts at offset_k = sum(d_0..d_{k-1}) - XFADE.
    * Total = sum(durations) - XFADE (n >= 2), else durations[0].
    * No setpts before xfade (setpts=PTS-STARTPTS makes xfade emit no frames
      in ffmpeg >= 7).
    """
    clips = assets["clips"]
    assert len(clips) == len(durations), "clip/segment count mismatch"
    n = len(clips)
    chain: list[str] = []

    for i, (clip, dur) in enumerate(zip(clips, durations)):
        zoom_in = (i % 2 == 0)
        if zoom_in:
            zexpr = "min(zoom+0.0011,1.22)"
        else:
            zexpr = "max(zoom-0.0011,1.0)"
        if i % 4 == 1:
            xexpr = "iw/2-(iw/zoom/2)+40*sin(on/45)"
            yexpr = "iw/2-(iw/zoom/2)"
        elif i % 4 == 3:
            xexpr = "iw/2-(iw/zoom/2)"
            yexpr = "ih/2-(ih/zoom/2)+40*cos(on/45)"
        else:
            xexpr = "iw/2-(iw/zoom/2)"
            yexpr = "ih/2-(ih/zoom/2)"
        # Work at 1080x1920 (not 2x supersampled): zoompan at 8MP per frame is
        # slow and memory-heavy; 1080x1920 keeps renders fast on a small VPS.
        vf = (
            f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},fps={FPS},"
            f"zoompan=z='{zexpr}':x='{xexpr}':y='{yexpr}':d=1:s={W}x{H}:fps={FPS}[v{i}]"
        )
        chain.append(vf)

    # xfade chain — offset_k = sum(d_0..d_{k-1}) - XFADE
    prev = "v0"
    offset = durations[0] - XFADE
    for i in range(1, n):
        trans = random.choice(TRANSITIONS)
        out = f"x{i}"
        chain.append(f"[{prev}][v{i}]xfade=transition={trans}:duration={XFADE}:offset={offset:.3f}[{out}]")
        prev = out
        offset = offset + durations[i]  # next transition = previous + d_i
    total_v = (sum(durations) - XFADE) if n >= 2 else durations[0]
    # callers append more stages as new chains, e.g.
    #   graph + f";[{prev}]ass=subs.ass,format=yuv420p[vfinal]"
    return ";".join(chain), total_v, prev


def build_audio_filter(assets: dict, audio: dict, script: dict,
                       durations: list[float], total: float) -> tuple[str, int]:
    """Returns (filter part, number of audio inputs consumed by narration).

    Input layout of the final ffmpeg command is:
        [0..len(clips)-1]  video clips
        [next...]          narration mp3 files (existing ones only)
        [last]             music file
    """
    clips = assets["clips"]
    narr = audio.get("narration", {})
    music = audio.get("music", {})
    segs = script.get("segments", [])
    parts: list[str] = []
    narr_count = 0
    narr_base = len(clips)  # first narration input index

    offsets: list[float] = []
    acc = 0.0
    for d in durations:
        offsets.append(acc)
        acc += d

    music_on = music.get("enabled") and music.get("path") and Path(music["path"]).exists()
    vol = float(music.get("volume", 0.16))
    narr_label = "narr_a"

    if narr.get("enabled") and narr.get("segments"):
        narr_segs = sorted(narr["segments"], key=lambda s: s["index"])
        for idx, s in enumerate(narr_segs):
            if not Path(s["path"]).exists():
                continue
            off_ms = int(round(offsets[s["index"]] * 1000))
            parts.append(f"[{narr_base + narr_count}:a]adelay={off_ms}|{off_ms}[na{idx}]")
            narr_count += 1
        if narr_count:
            parts.append(
                "[" + "][".join(f"na{i}" for i in range(narr_count)) + "]"
                f"amix=inputs={narr_count}:duration=longest:normalize=0,"
                "volume=1.0[narr_a]"
            )
        else:
            # narration requested but no audio files — timed silence
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{total:.3f}[narr_a]")
            narr_count = 1
    else:
        parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{total:.3f}[narr_a]")
        narr_count = 1

    if music_on:
        # asplit is REQUIRED when the narration feeds TWO consumers: a label
        # consumed by two filters later in the graph is not supported by
        # ffmpeg's forward-only label resolver (errors or silent mis-bind).
        # Only add it when music is present — otherwise [narr_sc] would dangle.
        parts.append("[narr_a]asplit=2[narr][narr_sc]")
        narr_label = "narr"

    music_input_idx = narr_base + narr_count

    if music_on:
        # NOTE: no asetpts here — asetpts=PTS-STARTPTS on a chain that feeds
        # sidechaincompress/amix breaks stream binding in ffmpeg >= 7.
        parts.append(
            f"[{music_input_idx}:a]atrim=0:{total:.3f},"
            f"volume={vol:.3f}[mraw]"
        )
        # duck the music under the narration (sidechain = narr_sc copy)
        parts.append("[mraw][narr_sc]sidechaincompress="
                     "threshold=0.05:ratio=12:attack=20:release=350:makeup=1[mduck]")
        parts.append("[narr][mduck]amix=inputs=2:duration=first:normalize=0,"
                     f"afade=t=in:st=0:d=0.4,afade=t=out:st={max(0.0, total - 0.5):.3f}:d=0.5,"
                     "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[afinal]")
    else:
        parts.append(f"[{narr_label}]afade=t=in:st=0:d=0.3,"
                     f"afade=t=out:st={max(0.0, total - 0.4):.3f}:d=0.4,"
                     "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[afinal]")
    return ";".join(parts), narr_count


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    script = load_json(run_dir / "script.json") or {}
    assets = load_json(run_dir / "assets.json") or {}
    audio = load_json(run_dir / "audio.json") or {}
    run_id = script.get("request_id", run_dir.name)

    if not assets.get("clips"):
        print("RESULT: " + json.dumps({"ok": False, "error": "assets.json missing clips"}))
        return 1

    log_event(run_id, "assemble_start")
    durations = seg_durations(script, audio)
    # total visual duration (xfade chain) = sum(durations) - XFADE, capped
    total = (sum(durations) - XFADE) if len(durations) >= 2 else (durations[0] if durations else 30.0)
    total = min(max(total, 28.0), float(env_int("MAX_DURATION_S", 60)))

    # subtitles (regenerate if missing)
    subs = run_dir / "subs.ass"
    if not subs.exists():
        subs.write_text(build_ass(script, audio), encoding="utf-8")

    vf, total_v, vlabel = build_video_filter(assets, durations)
    total = min(total, total_v)

    # hook overlay (new chain starting from the current video label)
    hook = str(script.get("hook") or "").strip()
    font = find_font()
    if hook and env_bool("DRAW_HOOK_TEXT", True) and font:
        hook_file = run_dir / "assets" / "hook.txt"
        hook_file.write_text(hook, encoding="utf-8")
        vf += (f";[{vlabel}]drawtext=fontfile={font}:textfile={hook_file}:"
               f"fontsize={env_int('HOOK_TEXT_SIZE', 84)}:fontcolor={env('HOOK_TEXT_COLOR', 'white')}:"
               f"borderw=10:bordercolor=black:"
               f"x=(w-text_w)/2:y=h*0.14:"
               f"enable='between(t,0.3,{min(3.4, durations[0] - 0.2):.2f})'[dt]")
        vlabel = "dt"
    vf += f";[{vlabel}]ass={subs},format=yuv420p[vfinal]"

    af, narr_count = build_audio_filter(assets, audio, script, durations, total)

    # build input list — every clip is looped (clips must outlast the xfade
    # chain; the output is cut with -t total, so looping is harmless)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for clip in assets["clips"]:
        cmd += ["-stream_loop", "-1", "-i", clip["path"]]
    # narration inputs
    for s in audio.get("narration", {}).get("segments", []):
        if Path(s["path"]).exists():
            cmd += ["-i", s["path"]]
    # music input
    music = audio.get("music", {})
    if music.get("enabled") and music.get("path") and Path(music["path"]).exists():
        src_dur = probe_duration(music["path"])
        if src_dur and src_dur < total - 1:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", music["path"]]

    cmd += [
        "-filter_complex", f"{vf};{af}",
        "-map", "[vfinal]", "-map", "[afinal]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        "-t", f"{total:.3f}",
        str(run_dir / "video.mp4"),
    ]
    log_event(run_id, "assemble_cmd", cmd=" ".join(str(c) for c in cmd)[:1200])
    try:
        run_cmd(cmd, timeout=2400)
    except RuntimeError as exc:
        log_event(run_id, "assemble_failed", reason=str(exc)[-800:])
        print("RESULT: " + json.dumps({"ok": False, "error": str(exc)[-500:]}))
        return 1

    out = run_dir / "video.mp4"
    dur = probe_duration(out)
    size_mb = round(out.stat().st_size / 1e6, 2)
    log_event(run_id, "assemble_done", duration_s=dur, size_mb=size_mb)
    print("RESULT: " + json.dumps({"ok": True, "video": str(out), "duration_s": dur,
                                   "size_mb": size_mb, "resolution": "1080x1920"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
