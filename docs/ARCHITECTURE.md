# ARCHITECTURE — Design Rationale, Contracts & Extension Guide

---

## 1. Why this shape?

```
n8n (orchestration/triggers/email/upload)
   │  Execute Command (one call per module)
   ▼
Python workers (the engine: APIs, LLM, ffmpeg)
   │  JSON file contract in /data/runs/<run_id>/
   ▼
YouTube (uploaded Short)
```

Three principles drove every decision:

1. **Everything swappable.** Each module is a *pure function of the run
   directory*: read your input files, write your output files. Replace any
   module with any implementation (Python, Node, bash, a remote API) as long as
   the file contract holds. You never touch the rest of the pipeline.
2. **Free-first.** Every dependency has a lifetime-free or generous-free tier,
   and each has a zero-API fallback so the pipeline works even with **no keys
   at all** (proven by `test_pipeline.py`).
3. **Fault-tolerant by construction.** Backoff + retries, module fallbacks,
   idempotent re-runs, message/topic dedupe, structured logs, and an email
   error handler.

Why Python workers instead of pure n8n? The heavy steps (ffmpeg graph
generation, multi-provider LLM calls with retry/cache, HTML email parsing) are
much more maintainable and testable as Python; n8n stays the *glue* (triggers,
credentials, email, orchestration, retry policy). The Code nodes in the
workflows only reshape JSON — n8n's Code sandbox has no network or filesystem,
so that boundary is enforced by the platform itself.

---

## 2. Module contract (the swap interface)

Each module: `python3 worker/<module>.py --dir <run_dir>` → reads inputs →
writes outputs → prints `RESULT: {json}`.

| Module | Input files | Output files | Can be swapped for |
|---|---|---|---|
| 04 trend_research | request.json | brief.json | Any research service (your own scraper, a paid API, human research) |
| 05 script_gen | brief.json | script.json | GPT/Claude/any LLM, a template library, a human writer |
| 06 asset_fetch | script.json | assets.json | ComfyUI/SD/Leonardo generation, your own footage library, Storyblocks |
| 07 tts | script.json, assets.json | audio.json | ElevenLabs, Coqui, Piper, real voiceover |
| 07b subtitles | script.json, audio.json | subs.ass | Whisper word-timestamps, SRT→ASS converters |
| 08 assemble | script.json, assets.json, audio.json, subs.ass | video.mp4 | MoviePy/Remotion renderers, CapCut-style services |
| 09 captions_seo | brief.json, script.json | captions.json | Any SEO tool / human-written metadata |
| 10 upload | captions.json, video.mp4 | upload.json | n8n YouTube node (default) or `upload_youtube.py` (OAuth file) |
| 11 report | everything | report.json | any notifier (Telegram, Slack, webhook) |

To swap a module:
1. Write a new script that honors the input/output contract (see
   `docs/WORKFLOWS.md` → data contracts).
2. Either replace the file in `worker/` (drop-in) or change the Execute Command
   in that module's workflow (e.g. `curl -X POST https://my-api/generate --data @request.json`).
3. Re-run the module on an existing run dir to test before the next scheduled run.

---

## 3. The run directory (everything about one Short)

```
data/runs/<run_id>/
├── request.json   ← what you emailed
├── brief.json     ← trend research
├── script.json    ← script/segments/voice style
├── assets.json    ← clips + music manifest (with license fields!)
├── audio.json     ← narration/music plan + degraded flag
├── subs.ass       ← karaoke captions
├── video.mp4      ← final render
├── captions.json  ← SEO metadata
├── upload.json    ← upload result
└── report.json    ← completion report (email source)
```

**Why license fields in assets.json?** Every clip/music entry carries
`source` + `license` so you can always prove the asset chain is royalty-free —
important for Content ID claims and peace of mind.

---

## 4. Cost architecture

- **LLM**: Gemini free tier (1,500 req/day) — one provider line in `llm.py`;
  swap to OpenRouter `:free` models or local Ollama via env only.
- **Voice**: Edge TTS — zero cost, zero key, decent quality; upgrade path to
  ElevenLabs free tier via `EDGE_TTS_VOICE` or a small change in `tts.py`.
- **Video**: ffmpeg on your own VPS — free; the Docker image bundles it.
- **Stock**: Pexels/Pixabay free keys; fallbacks cost nothing.
- **Upload**: YouTube API quota — free within limits.

---

## 5. Concurrency & safety

- Only one run at a time by default (your replies are serialized by the
  message dedupe + topic check). For parallel channels, use separate run dirs
  (the `run_id` is unique per request).
- SQLite uses WAL so the dedupe DB tolerates overlapping reads/writes.
- ffmpeg renders are CPU-heavy (~1–3 min for a 45 s Short on 2 vCPU); schedule
  both daily runs far apart (default 07:00/19:00) or accept queueing.

---

## 6. Roadmap / optional upgrades (still ~free)

| Upgrade | What changes | Cost |
|---|---|---|
| **AI visuals** (ComfyUI/SD) | Replace module 06 internals with a local ComfyUI HTTP call (keep assets.json contract). ComfyUI runs on the same box or a GPU box. | $0 (your hardware) |
| **Whisper word-timing** | `faster-whisper` transcribes the narration for word-exact karaoke timestamps → even tighter caption sync. | $0 |
| **ElevenLabs voices** | Set `LLM…` no — set `EDGE_TTS_VOICE` won't help; small change in `tts.py` to call ElevenLabs free tier (10k chars/mo ≈ 10 Shorts). | $0 |
| **Telegram notifications** | Clone module 11's email step into a Telegram Bot API call (free). | $0 |
| **Multi-channel** | Duplicate module 10 with a second YouTube credential + `CHANNEL` env. | $0 |
| **Analytics loop** | A weekly workflow pulls `videos.list?chart=mostPopular` + your channel stats and feeds the best performers back into the trend prompt as context. | $0 |

---

## 7. Security notes

- `.env` holds all secrets — keep it out of git (already in `.gitignore`).
- The Docker image runs n8n as the `node` user; `worker/` is mounted
  **read-only**; only `data/` is writable.
- The Gmail search filter restricts the trigger to your own sender address;
  the dedupe layer prevents abuse if anything slips through.
- If you expose n8n publicly, put it behind HTTPS with auth (n8n has built-in
  owner login; consider SSO/2FA via the built-in user management).
