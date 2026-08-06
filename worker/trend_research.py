"""
trend_research.py — module 04.

Reads :   request.json            {topic, reference_url, notes}
Writes:   brief.json              {niche, angle, keywords, hooks, title_ideas,
                                   format_analysis, reference_analysis, sources}

Sources (all free):
  1. YouTube Data API v3  (search.list + videos.list)   — needs YOUTUBE_API_KEY
  2. Google Trends RSS    (trending.rss, no key)
  3. Reddit JSON API      (optional, no key, polite UA)
  4. LLM synthesis        (Gemini/OpenRouter/Ollama)    — optional, with fallback

The output contract (brief.json) is the single input of the script module,
so this module can be replaced with any other research backend later.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import (env, env_bool, env_int, extract_youtube_id, http_download,  # noqa: E402
                 http_get_json, iso_now, load_json, log_event, save_json,
                 with_retry)
from llm import LLMUnavailable, chat_json, niche_to_music_keywords, is_configured  # noqa: E402

# niche keyword map (order matters — first match wins)
NICHE_RULES: list[tuple[str, list[str]]] = [
    ("gaming", ["gta", "gaming", "gameplay", "fortnite", "minecraft", "valorant", "cod ",
                "call of duty", "pubg", "free fire", "roblox", "npc", "speedrun",
                "esports", "fifa", "elden ring", "zelda", "pokemon", "ps5", "xbox"]),
    ("animals", ["cat", "dog", "puppy", "kitten", "animal", "pet", "horse", "bird",
                 "panda", "cute animal", "wildlife", "fish", "turtle", "parrot"]),
    ("facts", ["fact", "history", "science", "space", "physics", "did you know",
               "myth", "psychology", "geography", "invention", "discovery"]),
    ("motivation", ["motivat", "discipline", "success", "mindset", "stoic", "hustle",
                    "grind", "life advice", "confidence", "habits", "wealth"]),
    ("movie", ["movie", "film", "cinema", "marvel", "dc ", "anime", "series",
               "trailer", "hollywood", "bollywood", "edit"]),
    ("food", ["food", "recipe", "cooking", "baking", "street food", "tasty", "dessert"]),
    ("fitness", ["fitness", "workout", "gym", "muscle", "bodybuilding", "yoga", "cardio"]),
    ("travel", ["travel", "tourist", "destination", "hidden gem", "city", "island"]),
    ("tech", ["tech", "ai ", "android", "iphone", "gadget", "software", "coding",
              "programming", "robot", "electric"]),
]

NICHE_HASHTAGS = {
    "gaming": ["#gaming", "#gamer", "#gamingclips", "#gameplay"],
    "animals": ["#animals", "#pets", "#cuteanimals", "#animalsoftiktok"],
    "facts": ["#facts", "#didyouknow", "#funfacts", "#learnontiktok"],
    "motivation": ["#motivation", "#mindset", "#success", "#discipline"],
    "movie": ["#movieedit", "#cinematic", "#film", "#edits"],
    "food": ["#food", "#cooking", "#recipe", "#foodie"],
    "fitness": ["#fitness", "#workout", "#gym", "#fitnessmotivation"],
    "travel": ["#travel", "#travelshorts", "#wanderlust", "#hiddenplaces"],
    "tech": ["#tech", "#technology", "#ai", "#coding"],
    "default": ["#shorts", "#viral", "#trending"],
}

FORMAT_HINTS = """Analyze pacing (cuts per second, energy), captions style (full-screen
word highlights vs lower-third), typical video length, and the hashtags they use.
Be concrete and data-driven; cite the observed titles."""


def detect_niche(topic: str) -> tuple[str, float]:
    t = topic.lower()
    best, best_score = "default", 0.0
    for niche, words in NICHE_RULES:
        hits = sum(1 for w in words if w in t)
        if hits > best_score:
            best, best_score = niche, float(hits)
    if best_score == 0:
        return "default", 0.0
    return best, best_score / 2.0  # rough confidence


def _youtube_key() -> str:
    return env("YOUTUBE_API_KEY", "").strip()


def parse_iso8601_duration(d: str) -> float:
    """PT1M30S → 90.0 (YouTube contentDetails duration)."""
    if not d:
        return 0.0
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", d)
    if not m:
        return 0.0
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def research_youtube(topic: str, reference_url: str) -> dict:
    """YouTube Data API research. Returns {videos:[...], ref:{...}|None}."""
    key = _youtube_key()
    out: dict = {"videos": [], "ref": None, "error": None}
    if not key:
        out["error"] = "no YOUTUBE_API_KEY — skipping YouTube research"
        return out
    try:
        def search(order: str, n: int) -> list[dict]:
            data = http_get_json(
                "https://www.googleapis.com/youtube/v3/search",
                params={"part": "snippet", "q": topic, "type": "video",
                        "order": order, "maxResults": n, "regionCode": env("YOUTUBE_REGION", "US"),
                        "key": key},
            )
            return [{"id": it["id"]["videoId"], "title": it["snippet"]["title"],
                     "channel": it["snippet"]["channelTitle"],
                     "published": it["snippet"].get("publishedAt", "")}
                    for it in data.get("items", [])]

        videos = with_retry(lambda: search("relevance", env_int("TREND_SEARCH_MAX_RESULTS", 10)),
                            label="yt-search-relevance")
        try:
            videos += with_retry(lambda: search("viewCount", 5), label="yt-search-views")
        except Exception:  # noqa: BLE001
            pass
        # dedupe by id
        seen, uniq = set(), []
        for v in videos:
            if v["id"] not in seen:
                seen.add(v["id"])
                uniq.append(v)
        videos = uniq[:15]

        # fetch stats + durations
        ids = [v["id"] for v in videos]
        if ids:
            stats = with_retry(lambda: http_get_json(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "snippet,contentDetails,statistics", "id": ",".join(ids),
                        "key": key}), label="yt-videos")
            meta = {it["id"]: it for it in stats.get("items", [])}
            for v in videos:
                m = meta.get(v["id"], {})
                sn = m.get("snippet", {})
                v["duration_s"] = parse_iso8601_duration(m.get("contentDetails", {}).get("duration"))
                v["view_count"] = int(m.get("statistics", {}).get("viewCount", 0) or 0)
                v["like_count"] = int(m.get("statistics", {}).get("likeCount", 0) or 0)
                v["comment_count"] = int(m.get("statistics", {}).get("commentCount", 0) or 0)
                v["description"] = sn.get("description", "")[:1200]
                v["tags"] = sn.get("tags", [])[:10]
        out["videos"] = videos

        # reference short analysis
        vid = extract_youtube_id(reference_url)
        if vid and env_bool("TREND_REFERENCE_ANALYZE", True):
            try:
                ref = with_retry(lambda: http_get_json(
                    "https://www.googleapis.com/youtube/v3/videos",
                    params={"part": "snippet,contentDetails,statistics", "id": vid, "key": key}),
                    label="yt-ref")
                it = ref.get("items", [{}])[0]
                sn = it.get("snippet", {})
                out["ref"] = {
                    "id": vid,
                    "title": sn.get("title", ""),
                    "channel": sn.get("channelTitle", ""),
                    "duration_s": parse_iso8601_duration(it.get("contentDetails", {}).get("duration")),
                    "view_count": int(it.get("statistics", {}).get("viewCount", 0) or 0),
                    "description": sn.get("description", "")[:1500],
                    "tags": sn.get("tags", [])[:15],
                    "category_id": sn.get("categoryId", ""),
                    "url": f"https://youtu.be/{vid}",
                }
            except Exception as exc:  # noqa: BLE001
                out["ref_error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"YouTube research failed: {exc}"
    return out


def research_trends_rss(topic: str) -> list[str]:
    """Google Trends 'Trending Now' RSS (no key) — geo from YOUTUBE_REGION."""
    try:
        import feedparser  # optional dependency
        geo = env("YOUTUBE_REGION", "US")
        feed = feedparser.parse(f"https://trends.google.com/trending/rss?geo={geo}")
        titles = [e.title for e in feed.entries[:15] if e.get("title")]
        # keep only entries related to the topic (word overlap)
        words = set(re.findall(r"[a-z0-9]{4,}", topic.lower()))
        related = [t for t in titles if words & set(re.findall(r"[a-z0-9]{4,}", t.lower()))]
        return related[:6] or titles[:3]
    except Exception:  # noqa: BLE001
        return []


def research_reddit(topic: str) -> list[str]:
    """Reddit JSON search — no key, polite UA, few requests only."""
    try:
        import requests
        url = "https://www.reddit.com/search.json"
        params = {"q": topic, "sort": "top", "t": "week", "limit": 5}
        headers = {"User-Agent": "yt-automation/1.0 (personal research bot)"}
        r = requests.get(url, params=params, headers=headers, timeout=15)
        if r.status_code != 200:
            return []
        data = r.json()
        out = []
        for child in data.get("data", {}).get("children", [])[:5]:
            d = child.get("data", {})
            title = d.get("title", "")
            score = d.get("score", 0)
            if title:
                out.append(f"{title} (score {score})")
        return out
    except Exception:  # noqa: BLE001
        return []


def build_fallback_brief(topic: str, notes: str, niche: str, yt: dict) -> dict:
    """Rule-based brief — used when LLM is unavailable or fails."""
    videos = yt.get("videos", [])
    durations = [v.get("duration_s", 0) for v in videos if v.get("duration_s", 0) > 0]
    avg_dur = round(sum(durations) / len(durations), 1) if durations else 35.0
    top_titles = [v["title"] for v in videos[:6]]
    hashtags = list(NICHE_HASHTAGS.get(niche, NICHE_HASHTAGS["default"]))
    hashtags.append("#shorts")
    return {
        "niche": niche,
        "angle": f"Fresh take on {topic}" + (f" ({notes})" if notes else ""),
        "trending_keywords": [t.split()[0].lower() for t in top_titles[:5] if t.split()],
        "hooks": [
            f"I can't believe this {topic} moment…",
            f"This {topic} secret changed everything",
            f"Nobody talks about this {topic} hack",
            f"Wait for it — {topic} at its finest",
            f"3 {topic} facts that sound fake but are true",
        ][:5],
        "title_ideas": top_titles[:3] or [f"{topic.title()} #shorts"],
        "format_analysis": {
            "avg_length_s": avg_dur,
            "style": "fast cuts, big captions, loop-friendly ending",
            "pacing": "new visual every 2–4 seconds",
            "captions": "full-screen word highlights",
            "hashtags": hashtags[:5],
            "top_titles": top_titles,
        },
        "reference_analysis": None,
        "sources": [{"type": "youtube", "url": f"https://youtu.be/{v['id']}",
                     "title": v["title"], "views": v.get("view_count", 0)}
                    for v in videos[:6]],
        "generated_by": "fallback_template",
    }


def build_llm_brief(topic: str, notes: str, niche: str, yt: dict,
                    trends: list[str], reddit: list[str], ref: dict | None) -> dict:
    system = (
        "You are a YouTube Shorts trend researcher. You analyze real data and produce "
        "a concise creative brief. You NEVER copy content — you extract patterns "
        "(hooks, pacing, captions, hashtags) and invent an original angle.\n"
        + FORMAT_HINTS
    )
    user = {
        "topic": topic,
        "notes_from_user": notes,
        "detected_niche": niche,
        "top_youtube_videos": [
            {"title": v["title"], "views": v.get("view_count"), "duration_s": v.get("duration_s"),
             "tags": v.get("tags", [])[:5], "description": (v.get("description") or "")[:400]}
            for v in yt.get("videos", [])[:8]
        ],
        "google_trends_related": trends,
        "reddit_related": reddit,
        "reference_short": ref,
        "youtube_research_errors": yt.get("error"),
    }
    out = chat_json(
        system,
        "Return JSON with EXACTLY these keys:\n"
        "{\n"
        '  "niche": string, "angle": string (1 sentence original angle), '
        '"trending_keywords": [5 strings], "hooks": [5 short hook lines < 10 words], '
        '"title_ideas": [3 strings <= 100 chars], '
        '"format_analysis": {"avg_length_s": number, "style": string, "pacing": string, '
        '"captions": string, "voiceover": string, "hashtags": [8 strings]}, '
        '"reference_analysis": null or {"hook": string, "pacing": string, "editing": string, '
        '"captions": string, "voice": string, "what_to_borrow": string, "what_to_avoid": string}, '
        '"sources": [{"title": string, "url": string, "why": string}]'
        "}\n"
        "Rules: title_ideas must be under 100 chars. hashtags must start with #. "
        "reference_analysis MUST be null if no reference short was provided.\n"
        f"Data:\n{json.dumps(user, ensure_ascii=False)[:12000]}",
        temperature=0.6, max_tokens=1800,
    )
    # enforce schema
    out.setdefault("niche", niche)
    out.setdefault("angle", f"Fresh take on {topic}")
    out.setdefault("trending_keywords", [])
    out.setdefault("hooks", [])
    out.setdefault("title_ideas", [])
    fa = out.setdefault("format_analysis", {})
    fa.setdefault("avg_length_s", 35)
    fa.setdefault("style", "fast cuts, big captions")
    fa.setdefault("pacing", "new visual every 2–4 seconds")
    fa.setdefault("captions", "full-screen word highlights")
    fa.setdefault("voiceover", "energetic narration")
    fa.setdefault("hashtags", NICHE_HASHTAGS.get(niche, NICHE_HASHTAGS["default"])[:5])
    if ref is None:
        out["reference_analysis"] = None
    out.setdefault("sources", [])
    out["generated_by"] = "llm"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="run directory (contains request.json)")
    args = ap.parse_args()
    run_dir = Path(args.dir)
    request = load_json(run_dir / "request.json") or {}
    run_id = request.get("request_id", run_dir.name)
    topic = (request.get("topic") or "").strip()
    if not topic:
        print("RESULT: " + json.dumps({"ok": False, "error": "request.json has no topic"}))
        return 1
    notes = (request.get("notes") or "").strip()
    reference_url = (request.get("reference_url") or "").strip()

    log_event(run_id, "trend_start", topic=topic, niche_override=env("NICHE_OVERRIDE", ""))

    niche = env("NICHE_OVERRIDE", "").strip() or detect_niche(topic)[0]

    yt = research_youtube(topic, reference_url)
    trends = research_trends_rss(topic)
    reddit = research_reddit(topic)
    log_event(run_id, "trend_sources", youtube_videos=len(yt.get("videos", [])),
              trends=len(trends), reddit=len(reddit), yt_error=yt.get("error"))

    ref = yt.get("ref")
    try:
        if not is_configured():
            raise LLMUnavailable("no LLM configured")
        brief = build_llm_brief(topic, notes, niche, yt, trends, reddit, ref)
    except Exception as exc:  # noqa: BLE001
        log_event(run_id, "trend_llm_fallback", reason=str(exc)[:300])
        brief = build_fallback_brief(topic, notes, niche, yt)
        if ref:
            brief["reference_analysis"] = {
                "hook": f"Based on '{ref['title'][:80]}'",
                "pacing": f"{ref.get('duration_s', '?')}s runtime",
                "editing": "unknown (LLM unavailable)",
                "captions": "unknown",
                "voice": "unknown",
                "what_to_borrow": "reference video structure only",
                "what_to_avoid": "do not reuse footage or audio",
            }

    brief["topic"] = topic
    brief["notes"] = notes
    brief["reference_url"] = reference_url
    brief["created_at"] = iso_now()
    save_json(run_dir / "brief.json", brief)

    log_event(run_id, "trend_done", niche=brief.get("niche"),
              generated_by=brief.get("generated_by"))
    print("RESULT: " + json.dumps({"ok": True, "niche": brief.get("niche"),
                                   "generated_by": brief.get("generated_by"),
                                   "hook_count": len(brief.get("hooks", []))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
