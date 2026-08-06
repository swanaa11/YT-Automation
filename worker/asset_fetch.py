"""
asset_fetch.py — module 06.

Reads :   script.json
Writes:   assets.json  {clips:[{path,duration_s,source,license}], music:{...}}

Asset sources, in priority order (all royalty-free / public domain):
  videos:  Pexels Videos API (free key, 200 req/h)  → Pixabay Videos API (free key)
           → locally generated animated gradient clips (zero-API fallback)
  music:   Pixabay Music API (free key)              → SoundHelix public-domain MP3
           → locally generated ambient pad (zero-API fallback)

All downloaded files are cached in data/cache/assets/<sha> so repeated topics
never re-download the same file (saves API quota and bandwidth).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import (cache_dir, env, env_float, http_download, load_json, log_event,  # noqa: E402
                 probe_duration, run_cmd, save_json, with_retry)
from llm import niche_to_music_keywords  # noqa: E402

W = 1080
H = 1920


def cache_path(kind: str, url: str) -> Path:
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    return cache_dir() / "assets" / kind / f"{h}.mp4" if kind == "video" \
        else cache_dir() / "assets" / kind / f"{h}.mp3"


def pexels_search(query: str, per_page: int = 5) -> list[dict]:
    key = env("PEXELS_API_KEY", "").strip()
    if not key:
        return []
    from lib import http_get_json
    data = with_retry(lambda: http_get_json(
        "https://api.pexels.com/videos/search",
        headers={"Authorization": key},
        params={"query": query, "orientation": "portrait", "per_page": per_page,
                "size": "medium"}),
        attempts=3, label="pexels-search")
    out = []
    for v in data.get("videos", []):
        for f in v.get("video_files", []):
            if f.get("file_type") == "video/mp4" and f.get("quality") in ("hd", "sd") \
                    and f.get("width", 0) >= 720:
                out.append({
                    "url": f["link"],
                    "width": f.get("width"), "height": f.get("height"),
                    "duration_s": v.get("duration", 0),
                    "id": v.get("id"),
                    "source": "pexels",
                    "license": "Pexels License (free to use, no attribution required)",
                })
                break
    return out


def pixabay_search(query: str, per_page: int = 5) -> list[dict]:
    key = env("PIXABAY_API_KEY", "").strip()
    if not key:
        return []
    from lib import http_get_json
    data = with_retry(lambda: http_get_json(
        "https://pixabay.com/api/videos/",
        params={"key": key, "q": query, "video_type": "film", "min_width": 720,
                "per_page": per_page}),
        attempts=3, label="pixabay-search")
    out = []
    for v in data.get("hits", []):
        size = v.get("videos", {}).get("medium") or v.get("videos", {}).get("small")
        if not size:
            continue
        out.append({"url": size.get("url"), "width": size.get("width"),
                    "height": size.get("height"),
                    "duration_s": v.get("duration", 0),
                    "id": v.get("id"), "source": "pixabay",
                    "license": "Pixabay Content License (free, no attribution required)"})
    return out


def make_fallback_clip(run_dir: Path, index: int, duration_s: float,
                       hue: float, label: str) -> Path:
    """Zero-API fallback: vertical gradient image + slow zoom (Ken Burns)."""
    import colorsys
    from PIL import Image, ImageDraw
    out = run_dir / "assets" / f"clip_{index}.mp4"
    img = run_dir / "assets" / f"grad_{index}.png"

    def rgb(h: float) -> tuple[int, int, int]:
        r, g, b = colorsys.hsv_to_rgb((h % 360) / 360.0, 0.65, 0.9)
        return int(r * 255), int(g * 255), int(b * 255)

    top, bottom = rgb(hue), rgb(hue + 40)
    im = Image.new("RGB", (540, 960))
    draw = ImageDraw.Draw(im)
    for y in range(960):
        t = y / 959
        draw.line([(0, y), (540, y)],
                  fill=(int(top[0] + (bottom[0] - top[0]) * t),
                        int(top[1] + (bottom[1] - top[1]) * t),
                        int(top[2] + (bottom[2] - top[2]) * t)))
    im.save(img)

    frames = max(1, int(duration_s * 30))
    vf = (
        f"zoompan=z='min(zoom+0.0006,1.15)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={W}x{H}:fps=30,format=yuv420p"
    )
    run_cmd(["ffmpeg", "-y", "-loop", "1", "-i", str(img), "-vf", vf,
             "-t", f"{duration_s:.3f}", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "26", str(out)])
    return out


def fetch_video_for_segment(run_dir: Path, index: int, query: str,
                            need_duration: float, hue: float) -> dict:
    for searcher in (pexels_search, pixabay_search):
        try:
            cands = searcher(query)
        except Exception as exc:  # noqa: BLE001
            log_event(run_dir.name, "asset_search_fail", source=searcher.__name__,
                      reason=str(exc)[:200])
            continue
        for c in cands:
            if c["duration_s"] and c["duration_s"] < need_duration - 1.5:
                continue  # too short to cover the segment
            dest = cache_path("video", c["url"])
            if not dest.exists():
                try:
                    http_download(c["url"], dest)
                except Exception as exc:  # noqa: BLE001
                    log_event(run_dir.name, "asset_download_fail", reason=str(exc)[:200])
                    continue
            if probe_duration(dest) < 1.0:
                continue
            return {"path": str(dest), "duration_s": c["duration_s"],
                    "source": c["source"], "license": c["license"], "query": query}
    log_event(run_dir.name, "asset_fallback_clip", index=index, query=query)
    p = make_fallback_clip(run_dir, index, need_duration, hue, query)
    return {"path": str(p), "duration_s": need_duration, "source": "generated",
            "license": "AI-generated (public domain)", "query": query}


def fetch_music(run_dir: Path, niche: str) -> dict:
    key = env("PIXABAY_API_KEY", "").strip()
    queries = [niche_to_music_keywords(niche), "upbeat positive", "happy"]
    if key:
        from lib import http_get_json
        for q in queries:
            try:
                data = with_retry(lambda: http_get_json(
                    "https://pixabay.com/api/",
                    params={"key": key, "q": q, "per_page": 10, "min_duration": 30,
                            "max_duration": 90}),
                    attempts=2, label="pixabay-music")
                for hit in data.get("hits", []):
                    url = hit.get("audio")
                    if not url:
                        continue
                    dest = cache_path("music", url)
                    if not dest.exists():
                        try:
                            http_download(url, dest)
                        except Exception:  # noqa: BLE001
                            continue
                    if probe_duration(dest) < 10:
                        continue
                    return {"path": str(dest), "source": "pixabay-music",
                            "license": "Pixabay Content License",
                            "title": hit.get("tags", "")[:100]}
            except Exception as exc:  # noqa: BLE001
                log_event(run_dir.name, "music_search_fail", q=q, reason=str(exc)[:200])
    # SoundHelix public-domain fallback
    for n in range(1, 4):
        url = f"https://www.soundhelix.com/examples/mp3/SoundHelix-Song-{n}.mp3"
        try:
            dest = cache_path("music", url)
            if not dest.exists():
                http_download(url, dest)
            if probe_duration(dest) >= 60:
                return {"path": str(dest), "source": "soundhelix",
                        "license": "SoundHelix free/royalty-free (public domain)",
                        "title": f"SoundHelix Song {n}"}
        except Exception as exc:  # noqa: BLE001
            log_event(run_dir.name, "music_download_fail", reason=str(exc)[:200])
    # zero-API fallback: soft ambient pad
    out = run_dir / "assets" / "bgm.mp3"
    run_cmd(["ffmpeg", "-y", "-f", "lavfi",
             "-i", "sine=frequency=196:duration=70",
             "-af", "tremolo=f=0.4:d=0.7,volume=0.5,afade=t=in:st=0:d=2,afade=t=out:st=66:d=4",
             "-c:a", "libmp3lame", "-q:a", "6", str(out)])
    return {"path": str(out), "source": "generated", "license": "AI-generated (public domain)",
            "title": "generated ambient pad"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "assets").mkdir(parents=True, exist_ok=True)
    script = load_json(run_dir / "script.json") or {}
    run_id = script.get("request_id", run_dir.name)

    log_event(run_id, "assets_start", segments=len(script.get("segments", [])))
    clips = []
    for i, seg in enumerate(script.get("segments", [])):
        need = float(seg.get("duration_s", 4.0))
        hue = (i * 47.0) % 360.0
        clip = fetch_video_for_segment(run_dir, i, seg.get("visual_hint", script.get("topic", "")),
                                       need, hue)
        clips.append(clip)

    music = fetch_music(run_dir, script.get("niche", "default"))
    music["volume"] = env_float("MUSIC_VOLUME", 0.16)

    assets = {"clips": clips, "music": music, "created_at": __import__("lib").iso_now()}
    save_json(run_dir / "assets.json", assets)
    log_event(run_id, "assets_done", clips=len(clips),
              clip_sources=[c["source"] for c in clips], music_source=music["source"])
    print("RESULT: " + json.dumps({"ok": True, "clips": len(clips),
                                   "clip_sources": list({c['source'] for c in clips}),
                                   "music_source": music["source"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
