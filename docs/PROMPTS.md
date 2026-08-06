# PROMPTS — Every AI Prompt Template in the Pipeline

All LLM calls live in `worker/llm.py` and are invoked from the module scripts
(04 trend research, 05 script, 09 captions). Every prompt is a **system prompt +
user payload**, asks for **strict JSON**, and is validated/normalized before use
(`chat_json()`). If the LLM is unreachable, each module falls back to a
rule-based template so the pipeline never hard-fails.

---

## Provider configuration

| Env | Values | Notes |
|---|---|---|
| `LLM_PROVIDER` | `gemini` (default) · `openrouter` · `ollama` · `openai_compatible` · `none` | `none` = template-only mode |
| `LLM_MODEL` | e.g. `gemini-2.5-flash`, `deepseek/deepseek-chat-v3-0324:free`, `llama3.1` | |
| `GEMINI_API_KEY` / `OPENROUTER_API_KEY` / `LLM_BASE_URL` + `LLM_API_KEY` | | per provider |

Guarantees:
- **Retries**: every call retries 3× with exponential backoff + jitter on
  429/5xx (`with_retry`).
- **JSON repair**: if the reply isn't valid JSON, a repair pass asks the model
  to fix its own JSON; `extract_json()` also strips code fences and finds the
  first balanced JSON object.
- **Disk cache**: identical prompts are cached in `data/cache/llm/<hash>.json`,
  so a retried run never pays twice.

---

## 1. Trend Research prompt (module 04 → `brief.json`)

**System:**
```
You are a YouTube Shorts trend researcher. You analyze real data and produce a
concise creative brief. You NEVER copy content — you extract patterns (hooks,
pacing, captions, hashtags) and invent an original angle.
Analyze pacing (cuts per second, energy), captions style (full-screen word
highlights vs lower-third), typical video length, and the hashtags they use.
Be concrete and data-driven; cite the observed titles.
```

**User payload** (built from real API data — never hallucinated):
```json
{
  "topic": "<your topic>",
  "notes_from_user": "<notes>",
  "detected_niche": "gaming|animals|facts|motivation|movie|food|fitness|travel|tech|default",
  "top_youtube_videos": [
    {"title": "...", "views": 123456, "duration_s": 45.2,
     "tags": ["..."], "description": "..."}
  ],
  "google_trends_related": ["..."],
  "reddit_related": ["..."],
  "reference_short": {"title": "...", "duration_s": 32.0, "view_count": 100000,
                      "description": "...", "tags": ["..."], "url": "..."},
  "youtube_research_errors": null
}
```

**JSON schema demanded:**
```json
{
  "niche": "string",
  "angle": "string (1 sentence original angle)",
  "trending_keywords": ["5 strings"],
  "hooks": ["5 short hook lines < 10 words"],
  "title_ideas": ["3 strings <= 100 chars"],
  "format_analysis": {
    "avg_length_s": "number",
    "style": "string", "pacing": "string", "captions": "string",
    "voiceover": "string", "hashtags": ["8 strings starting with #"]
  },
  "reference_analysis": "null or {hook, pacing, editing, captions, voice,
                         what_to_borrow, what_to_avoid}",
  "sources": [{"title": "string", "url": "string", "why": "string"}]
}
```

**Hard rules appended:** titles ≤ 100 chars; hashtags start with `#`;
`reference_analysis` MUST be `null` when no reference short was provided.

**Fallback** (`build_fallback_brief`): rule-based niche detection → hooks from a
curated pool → top titles from the YouTube results → niche hashtag map.

---

## 2. Script prompt (module 05 → `script.json`)

**System:**
```
You are a top YouTube Shorts scriptwriter. You write ORIGINAL scripts only.
Rules:
- Hook in the first 3 seconds: curiosity gap, bold claim, or pattern interrupt.
- 6-10 short segments; each segment is ONE spoken line (<= 280 chars) that
  matches ONE visual scene.
- Add a story arc: hook -> build-up -> payoff -> CTA.
- CTA at the end (follow / comment / like), short and natural.
- Total spoken time must be between 30 and 60 seconds.
- No copyrighted material, no claims you can't verify, no clickbait lies.
- For each segment give a visual_hint for stock-video search
  (e.g. 'person gaming at night with RGB lights').
- duration_s per segment: hook <= 3.5 s, others 3-8 s.
- Return STRICT JSON.
```

**User payload:** the compact brief (topic, angle, notes, niche, trending
keywords, working hooks, format analysis, reference analysis).

**JSON schema demanded:**
```json
{
  "hook": "string (exact opening line, <= 60 chars)",
  "segments": [{"text": "string", "visual_hint": "string", "duration_s": "number"}],
  "cta": "string",
  "voice_style": "narration|music|narration+music",
  "title_candidates": ["3 strings <= 100 chars"],
  "description_draft": "string (2-3 lines)",
  "hashtags": ["8 strings starting with #"]
}
```

**Post-processing** (`normalize_script`): dedupe/trim segments, force the hook
as segment 0 (≤ 3.5 s), append the CTA as the final segment, and **scale all
durations** so the total lands in [30, 60] s.

**Voice style decision** (rule-based per niche, overridable by the LLM):

| Niche | Default voice style |
|---|---|
| gaming, animals, fitness, travel | narration + music |
| facts, food, tech | narration |
| motivation | narration + music (dramatic) |
| movie | music only (cinematic) |

---

## 3. Captions/SEO prompt (module 09 → `captions.json`)

**System:**
```
You are a YouTube Shorts SEO specialist. Write metadata for ONE new Short.
Rules:
- Title: under 100 chars, curiosity + keyword, no ALL CAPS, no emoji spam.
- Description: 2-3 lines, first line hooks, include the main keyword
  naturally; do NOT stuff keywords.
- Hashtags: exactly 8, start with #, include #shorts and niche tags;
  pick 2-3 from the trending keywords if they fit.
- Tags: 10-15 lowercase keywords, comma separated, under 500 chars total.
- thumbnail_text: 1-3 punchy words for the cover frame (or empty string).
- Never invent facts. Never reference other creators' content.
- Return STRICT JSON.
```

**User payload:** topic, angle, niche, hook line, title candidates, description
draft, script hashtags, trending keywords/hashtags from the brief.

**JSON schema demanded:**
```json
{
  "title": "string <= 100 chars",
  "description": "string <= 500 chars (3 lines max)",
  "hashtags": ["8 strings starting with #"],
  "tags": ["10-15 strings"],
  "thumbnail_text": "string"
}
```

**Post-processing:** title cleaned/truncated; tags joined to a comma string ≤
500 chars; hashtags deduped and capped at 8.

---

## 4. JSON repair prompt (automatic)

```
You are a JSON repair bot. Fix the JSON below and reply with only the
corrected JSON.
```

Used automatically when `extract_json()` fails.

---

## Prompt-engineering notes

1. **Always demand JSON + validate in code.** Free models occasionally return
   prose or wrap JSON in fences — `chat_json()` handles both.
2. **Ground the LLM with real data.** The trend brief feeds *actual* YouTube
   results into the script prompt, so hooks/titles reflect what's working now
   instead of the model's training cutoff.
3. **Originality is enforced in the prompt AND in the pipeline.** Assets come
   only from licensed/AI/public-domain sources; the reference short is analyzed
   for structure, never copied.
4. **Temperature:** research 0.6, script 0.8 (creativity), captions 0.5
   (consistency), repair 0.1 (deterministic).
5. **Cache everything.** Identical prompts hit disk cache, so re-runs and
   retries cost $0 extra.
