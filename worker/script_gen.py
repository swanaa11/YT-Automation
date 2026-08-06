"""
script_gen.py — module 05.

Reads :   brief.json
Writes:   script.json

Produces the narration script split into segments (each becomes one subtitle
line, one voice clip, one visual):
  {
    "topic", "niche", "angle",
    "hook":            first-3-seconds line (≤ 60 chars),
    "voice_style":     "narration" | "music" | "narration+music",
    "segments":        [{"text", "visual_hint", "duration_s", "emotion"}],
    "cta":             ending call-to-action line,
    "total_duration_s",
    "title_candidates", "description_draft", "hashtags"
  }

First segment is the hook (≤ 3 s). Total lands in [30, 60] s (TARGET_DURATION_S).
If the LLM is unavailable the module falls back to a template script so the
pipeline never hard-fails.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import env, env_int, iso_now, load_json, log_event, save_json  # noqa: E402
from llm import LLMUnavailable, chat_json, is_configured  # noqa: E402

MAX_SEG = 300   # chars per subtitle line
TARGET = env_int("TARGET_DURATION_S", 45)
MAX_DUR = env_int("MAX_DURATION_S", 60)

VOICE_STYLE_BY_NICHE = {
    "gaming": "narration+music", "animals": "narration+music",
    "facts": "narration", "motivation": "narration+music",
    "movie": "music", "travel": "narration+music", "food": "narration",
    "fitness": "narration+music", "tech": "narration",
    "default": "narration+music",
}


def system_prompt() -> str:
    return (
        "You are a top YouTube Shorts scriptwriter. You write ORIGINAL scripts only. "
        "Rules:\n"
        "- Hook in the first 3 seconds: curiosity gap, bold claim, or pattern interrupt.\n"
        "- 6-10 short segments; each segment is ONE spoken line (<= 280 chars) that "
        "matches ONE visual scene.\n"
        "- Add a story arc: hook -> build-up -> payoff -> CTA.\n"
        "- CTA at the end (follow / comment / like), short and natural.\n"
        "- Total spoken time must be between 30 and 60 seconds.\n"
        "- No copyrighted material, no claims you can't verify, no clickbait lies.\n"
        "- For each segment give a visual_hint for stock-video search "
        "(e.g. 'person gaming at night with RGB lights').\n"
        "- duration_s per segment: hook <= 3.5 s, others 3-8 s.\n"
        "- Return STRICT JSON."
    )


def build_user_prompt(brief: dict) -> str:
    compact = {
        "topic": brief.get("topic"),
        "angle": brief.get("angle"),
        "notes": brief.get("notes"),
        "detected_niche": brief.get("niche"),
        "trending_keywords": brief.get("trending_keywords", [])[:5],
        "hooks_that_work": brief.get("hooks", [])[:5],
        "format_analysis": brief.get("format_analysis", {}),
        "reference_analysis": brief.get("reference_analysis"),
    }
    schema = (
        "Return JSON:\n"
        "{\n"
        '  "hook": string (the exact opening line, <= 60 chars),\n'
        '  "segments": [{"text": string, "visual_hint": string, "duration_s": number}],\n'
        '  "cta": string,\n'
        '  "voice_style": "' + VOICE_STYLE_BY_NICHE.get(brief.get("niche", "default"), "narration+music") + '",\n'
        '  "title_candidates": [3 strings <= 100 chars],\n'
        '  "description_draft": string (2-3 lines),\n'
        '  "hashtags": [8 strings starting with #]\n'
        "}\n"
        "Total of all duration_s must be 30-60. "
        "First segment must BE the hook with duration_s <= 3.5.\n"
        f"Brief:\n{json.dumps(compact, ensure_ascii=False)[:9000]}"
    )
    return schema


def normalize_script(brief: dict, raw: dict) -> dict:
    """Validate + repair whatever the LLM returned."""
    topic = brief.get("topic", "this topic")
    niche = brief.get("niche", "default")

    segs: list[dict] = []
    for s in (raw.get("segments") or []):
        if not isinstance(s, dict):
            continue
        text = re.sub(r"\s+", " ", str(s.get("text", ""))).strip()
        if not text:
            continue
        vis = str(s.get("visual_hint") or "").strip() or topic
        try:
            d = float(s.get("duration_s") or 4.0)
        except (TypeError, ValueError):
            d = 4.0
        d = max(2.0, min(8.0, round(d, 1)))
        segs.append({"text": text[:MAX_SEG], "visual_hint": vis[:200], "duration_s": d,
                     "emotion": str(s.get("emotion") or "neutral")[:40]})

    hook = re.sub(r"\s+", " ", str(raw.get("hook") or "")).strip()
    if hook and hook != segs[0]["text"]:
        segs.insert(0, {"text": hook[:MAX_SEG],
                        "visual_hint": brief.get("angle", topic)[:200],
                        "duration_s": min(3.5, max(2.0, (segs[0]["duration_s"] if segs else 3.0))),
                        "emotion": "hook"})
    if segs:
        segs[0]["emotion"] = "hook"
        segs[0]["duration_s"] = min(3.5, segs[0]["duration_s"])

    cta = re.sub(r"\s+", " ", str(raw.get("cta") or "")).strip()
    if cta and len(cta) <= MAX_SEG:
        segs.append({"text": cta, "visual_hint": "creator talking to camera, smiling",
                     "duration_s": 4.0, "emotion": "cta"})

    # scale to target duration
    total = sum(s["duration_s"] for s in segs)
    if not segs:
        raise ValueError("script has no usable segments")
    if total < 30:
        factor = TARGET / total
        for s in segs:
            s["duration_s"] = round(min(8.0, s["duration_s"] * factor), 1)
    elif total > MAX_DUR:
        factor = MAX_DUR / total
        for s in segs:
            s["duration_s"] = round(max(2.0, s["duration_s"] * factor), 1)
    total = round(sum(s["duration_s"] for s in segs), 1)

    titles = [str(t)[:100] for t in (raw.get("title_candidates") or []) if str(t).strip()][:3]
    if not titles:
        titles = [f"{topic.title()} — the part they don't show"]
    desc = str(raw.get("description_draft") or "").strip() or (
        f"Quick take on {topic}. Full video ideas welcome in the comments!\n"
        f"#shorts #{niche}")
    tags = [str(h).strip() for h in (raw.get("hashtags") or []) if str(h).strip().startswith("#")]
    tags = (tags + ["#shorts", f"#{re.sub(r'[^a-z0-9]', '', topic.lower())[:20]}"])[:10]

    return {
        "topic": topic,
        "niche": niche,
        "angle": brief.get("angle", topic),
        "hook": segs[0]["text"] if segs else "",
        "voice_style": raw.get("voice_style") or VOICE_STYLE_BY_NICHE.get(niche, "narration+music"),
        "segments": segs,
        "cta": cta or "",
        "total_duration_s": total,
        "title_candidates": titles,
        "description_draft": desc,
        "hashtags": tags,
        "generated_by": raw.get("generated_by", "llm"),
    }


def fallback_script(brief: dict) -> dict:
    """Template script when the LLM is unavailable — still original text."""
    topic = brief.get("topic", "this topic")
    niche = brief.get("niche", "default")
    hooks = brief.get("hooks") or ["Wait for it…", "This changes everything."]
    hook = hooks[0][:60]
    segs = [
        {"text": hook, "visual_hint": brief.get("angle", topic)[:200],
         "duration_s": 3.2, "emotion": "hook"},
        {"text": f"Here's what most people miss about {topic}.",
         "visual_hint": f"{topic} close up", "duration_s": 5.0, "emotion": "build"},
        {"text": "It starts with something tiny — and then it snowballs.",
         "visual_hint": "tiny detail macro shot", "duration_s": 5.0, "emotion": "build"},
        {"text": "The trick? Most people look at it completely backwards.",
         "visual_hint": "person thinking, dramatic lighting", "duration_s": 5.0, "emotion": "build"},
        {"text": "Once you see it, you can't unsee it.",
         "visual_hint": "reveal moment", "duration_s": 5.0, "emotion": "payoff"},
        {"text": "Now imagine applying that to your own day.",
         "visual_hint": "person looking up inspired", "duration_s": 5.0, "emotion": "payoff"},
        {"text": "Follow for part two — and drop your take below.",
         "visual_hint": "creator talking to camera", "duration_s": 4.5, "emotion": "cta"},
    ]
    return normalize_script(brief, {
        "hook": hook,
        "segments": segs[:-1],
        "cta": segs[-1]["text"],
        "voice_style": VOICE_STYLE_BY_NICHE.get(niche, "narration+music"),
        "title_candidates": [f"{topic.title()} — the part they don't show"],
        "description_draft": f"Quick take on {topic}. What should I cover next?",
        "hashtags": ["#shorts", f"#{re.sub(r'[^a-z0-9]', '', topic.lower())[:20]}"],
        "generated_by": "fallback_template",
    })


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.dir)
    brief = load_json(run_dir / "brief.json") or {}
    run_id = (brief.get("request_id") or run_dir.name)
    topic = brief.get("topic", "")

    log_event(run_id, "script_start", topic=topic)
    try:
        if not is_configured():
            raise LLMUnavailable("no LLM configured")
        raw = chat_json(system_prompt(), build_user_prompt(brief),
                        temperature=0.8, max_tokens=2500)
        script = normalize_script(brief, raw)
        script["generated_by"] = "llm"
    except Exception as exc:  # noqa: BLE001
        log_event(run_id, "script_llm_fallback", reason=str(exc)[:300])
        script = fallback_script(brief)

    script["request_id"] = run_id
    script["created_at"] = iso_now()
    save_json(run_dir / "script.json", script)
    log_event(run_id, "script_done", segments=len(script["segments"]),
              total_duration_s=script["total_duration_s"],
              voice_style=script["voice_style"], generated_by=script["generated_by"])
    print("RESULT: " + json.dumps({"ok": True, "segments": len(script["segments"]),
                                   "total_duration_s": script["total_duration_s"],
                                   "voice_style": script["voice_style"],
                                   "generated_by": script["generated_by"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
