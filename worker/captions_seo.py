"""
captions_seo.py — module 09.

Reads :   brief.json, script.json
Writes:   captions.json  {title, description, hashtags, tags, thumbnail_text}

Everything optimized for YouTube Shorts SEO:
  * title ≤ 100 chars (first ~60 show in the feed) with the hook keyword first
  * description: 2–3 lines, keyword-rich, ends with hashtag line
  * hashtags: #shorts + niche tags + trend keywords (8 max, keep them relevant)
  * tags: 10–15 search terms, ≤ 500 chars total
  * thumbnail_text: optional 1–3 word overlay suggestion for the cover frame

LLM-generated with a deterministic template fallback (no LLM → pipeline still works).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import iso_now, load_json, log_event, save_json  # noqa: E402
from llm import LLMUnavailable, chat_json, is_configured  # noqa: E402

TITLE_MAX = 100
DESC_MAX = 500
TAGS_MAX = 500


def _clean_title(t: str) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    return t[:TITLE_MAX]


def _clean_tags(items: list) -> str:
    out, seen = [], set()
    for t in items:
        t = str(t).strip().strip("#").strip()
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        out.append(t)
        if sum(len(x) + 1 for x in out) >= TAGS_MAX:
            break
    return ",".join(out)[:TAGS_MAX]


def system_prompt() -> str:
    return (
        "You are a YouTube Shorts SEO specialist. Write metadata for ONE new Short.\n"
        "Rules:\n"
        "- Title: under 100 chars, curiosity + keyword, no ALL CAPS, no emoji spam.\n"
        "- Description: 2-3 lines, first line hooks, include the main keyword\n"
        "  naturally; do NOT stuff keywords.\n"
        "- Hashtags: exactly 8, start with #, include #shorts and niche tags;\n"
        "  pick 2-3 from the trending keywords if they fit.\n"
        "- Tags: 10-15 lowercase keywords, comma separated, under 500 chars total.\n"
        "- thumbnail_text: 1-3 punchy words for the cover frame (or empty string).\n"
        "- Never invent facts. Never reference other creators' content.\n"
        "- Return STRICT JSON."
    )


def build_user_prompt(brief: dict, script: dict) -> str:
    data = {
        "topic": script.get("topic"),
        "angle": script.get("angle"),
        "niche": script.get("niche"),
        "hook_line": script.get("hook"),
        "title_candidates": script.get("title_candidates", []),
        "description_draft": script.get("description_draft", ""),
        "script_hashtags": script.get("hashtags", []),
        "trending_keywords": brief.get("trending_keywords", [])[:8],
        "trending_hashtags": (brief.get("format_analysis") or {}).get("hashtags", [])[:8],
    }
    schema = (
        "Return JSON:\n"
        "{\n"
        '  "title": string <= 100 chars,\n'
        '  "description": string <= 500 chars (3 lines max),\n'
        '  "hashtags": [8 strings starting with #],\n'
        '  "tags": [10-15 strings],\n'
        '  "thumbnail_text": string\n'
        "}\n"
        f"Data:\n{json.dumps(data, ensure_ascii=False)[:8000]}"
    )
    return schema


def fallback_captions(brief: dict, script: dict) -> dict:
    topic = script.get("topic", "")
    niche = script.get("niche", "default")
    title = script.get("title_candidates") or [f"{topic.title()} — you won't believe this"]
    title = _clean_title(title[0])
    tags = [topic] + (brief.get("trending_keywords") or [])[:6] + [niche, "shorts", "viral"]
    hashtags = script.get("hashtags") or ["#shorts"]
    desc_lines = [
        script.get("description_draft") or f"A quick take on {topic}.",
        "",
        " ".join(hashtags[:8]),
    ]
    return {
        "title": title,
        "description": "\n".join(desc_lines)[:DESC_MAX],
        "hashtags": hashtags[:8],
        "tags": _clean_tags(tags),
        "thumbnail_text": topic.split()[:3][0][:20] if topic else "",
        "generated_by": "fallback_template",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    brief = load_json(run_dir / "brief.json") or {}
    script = load_json(run_dir / "script.json") or {}
    run_id = script.get("request_id", run_dir.name)

    log_event(run_id, "captions_start")
    try:
        if not is_configured():
            raise LLMUnavailable("no LLM configured")
        raw = chat_json(system_prompt(), build_user_prompt(brief, script),
                        temperature=0.5, max_tokens=1200)
        caps = {
            "title": _clean_title(raw.get("title", "")),
            "description": str(raw.get("description") or "")[:DESC_MAX],
            "hashtags": [h for h in (raw.get("hashtags") or []) if str(h).startswith("#")][:8],
            "tags": _clean_tags(raw.get("tags") or []),
            "thumbnail_text": str(raw.get("thumbnail_text") or "")[:40],
            "generated_by": "llm",
        }
        if not caps["title"]:
            raise ValueError("empty title from LLM")
    except Exception as exc:  # noqa: BLE001
        log_event(run_id, "captions_llm_fallback", reason=str(exc)[:300])
        caps = fallback_captions(brief, script)

    caps["created_at"] = iso_now()
    save_json(run_dir / "captions.json", caps)
    log_event(run_id, "captions_done", title=caps["title"][:60],
              generated_by=caps["generated_by"])
    print("RESULT: " + json.dumps({"ok": True, "title": caps["title"],
                                   "generated_by": caps["generated_by"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
