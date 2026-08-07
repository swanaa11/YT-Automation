# 🎬 YT-Automation — Fully Automated YouTube Shorts Pipeline (n8n + Free Stack)

Generate and upload **original YouTube Shorts, twice a day, automatically** — topics
chosen by **you** via a simple email reply, everything else fully automated, on a
**~$0/month** stack of lifetime-free / generous-free-tier services.

```
┌────────────────────────────────────────────────────────────────────────┐
│                         n8n (Community Edition, self-hosted)           │
│                                                                        │
│  01 Daily Scheduler ──► email you: "Topic required"                    │
│  02 Gmail Intake    ◄── you reply:  Topic / Reference / Notes          │
│        │  (dedupe: message + topic already seen? → skip)               │
│        ▼                                                               │
│  03 Orchestrator ── runs 8 swappable module sub-workflows:             │
│       04 Trend Research   (YouTube API + Trends RSS + Reddit + LLM)    │
│       05 Script Generator (hook ≤3s + story arc + CTA, 30–60s)         │
│       06 Asset Collection (Pexels/Pixabay → AI-gradient fallback)      │
│       07 Voice Generation (Edge TTS — free, no key; per-niche voices)  │
│       07b Subtitles       (karaoke .ass, burned in)                    │
│       08 Video Assembly   (ffmpeg: 1080×1920, xfade, zoom, ducking)    │
│       09 Captions/SEO     (title, description, hashtags, tags)         │
│       10 YouTube Upload   (native n8n YouTube node, OAuth)             │
│       11 Completion report ──► email you: link, title, warnings        │
└────────────────────────────────────────────────────────────────────────┘
```

## ✨ What you get

| Requirement | How it's solved |
|---|---|
| Two triggers | **Schedule Trigger** (cron, default 07:00 & 19:00) + **Gmail Trigger** (anytime you email a topic) |
| "Wait for my reply" | The scheduler emails you a template; your reply is auto-detected by the Gmail trigger and starts the pipeline (no fragile long-lived webhooks) |
| Email parsing | Regex section parser (`Topic:` / `Reference Short:` / `Additional Notes:`), strips quoted history & HTML |
| Duplicate detection | SQLite state DB: message-id dedupe + topic-hash dedupe (14-day window) |
| Trend research | YouTube Data API v3 search + stats, Google Trends RSS, Reddit JSON, LLM synthesis (hook/keyword/title/format analysis); reference-short analysis when provided |
| Originality | LLM instructed to borrow *patterns*, never footage/audio; assets are only Pexels/Pixabay/AI-generated/public-domain |
| Script | Viral hook (≤3 s), story arc, CTA; scaled to 30–60 s |
| Voice | Microsoft **Edge TTS (free, no key)** with per-niche voices; music-mode decisions per niche; graceful fallback |
| Video | 1080×1920, 30 fps; Ken Burns zoom, xfade transitions, karaoke captions, hook text overlay, sidechain music ducking, loudnorm −14 LUFS |
| SEO captions | LLM-optimized title ≤100 chars, description, hashtags, tags |
| Upload | Native **n8n YouTube node** (OAuth2), starts **unlisted** for your review → flip to public |
| Completion email | Video link, title, description, hashtags, timestamp, warnings/errors |
| Cost | **≈ $0/month** — see [docs/INSTALL.md](docs/INSTALL.md#cost) for the full free-tier breakdown |

## 🗂 Repository layout

```
├── workflows/                  ← n8n workflows (import these!)
│   ├── yt-scheduler.json       ← 01 daily topic-request email
│   ├── yt-gmail-intake.json    ← 02 reply watcher + parser + dedupe
│   ├── yt-orchestrator.json    ← 03 pipeline runner (calls the modules)
│   ├── yt-mod-*.json           ← 04–10 one workflow per module (swappable)
│   └── yt-error-handler.json   ← 99 failure notifications
├── worker/                     ← Python worker scripts (the real engine)
│   ├── lib.py                  ← shared helpers (env, json, retry, ffmpeg)
│   ├── llm.py                  ← Gemini / OpenRouter / Ollama / any-OpenAI
│   ├── trend_research.py       ← module 04
│   ├── script_gen.py           ← module 05
│   ├── asset_fetch.py          ← module 06
│   ├── tts.py                  ← module 07 (Edge TTS)
│   ├── subtitles.py            ← module 07b (karaoke .ass)
│   ├── assemble.py             ← module 08 (ffmpeg renderer)
│   ├── captions_seo.py         ← module 09
│   ├── upload_youtube.py       ← module 10 *alternative* (OAuth via file)
│   ├── report.py               ← module 11 (completion report)
│   ├── dedupe.py               ← SQLite duplicate prevention
│   └── test_pipeline.py        ← offline end-to-end smoke test
├── tools/build_workflows.py    ← regenerates workflows/*.json
├── scripts/setup.sh            ← VPS one-shot provisioning
├── Dockerfile                  ← n8n + python + ffmpeg + fonts
├── docker-compose.yml          ← single-command deployment
├── .env.example                ← every configuration knob, documented
├── data/                       ← runtime data (runs, state, logs, cache)
└── docs/                       ← the full manual
```

## 🚀 Quick start

**Best free hosting: Oracle Cloud Always Free VM** (free forever, enough power
for n8n + ffmpeg). Full guide: **[docs/DEPLOY-ORACLE.md](docs/DEPLOY-ORACLE.md)**.

```bash
# On your always-on machine (VPS / old PC / Raspberry Pi):
git clone https://github.com/swanaa11/YT-Automation.git
cd YT-Automation
cp .env.example .env        # edit: EMAIL_TO, GEMINI_API_KEY, YOUTUBE_API_KEY, …
docker compose up -d --build
# open http://<host>:5678 → create Gmail & YouTube OAuth credentials → import workflows/
```

> ⚠️ **Not on Vercel/Render-free:** n8n needs an always-on process, shell +
> ffmpeg, and persistent storage — serverless platforms can't provide them
> (see docs/DEPLOY-ORACLE.md §0). Render free instances also sleep on idle,
> which breaks the scheduler.

**Offline smoke test first (no keys needed, 2 min):**

```bash
pip install -r requirements.txt        # + install ffmpeg + DejaVu fonts
python3 worker/test_pipeline.py        # renders a real 1080×1920 Short
```

Then follow **[docs/INSTALL.md](docs/INSTALL.md)** end-to-end (credentials, import,
first run, cron tuning).

## 📖 Documentation

| File | Contents |
|---|---|
| [docs/DEPLOY-ORACLE.md](docs/DEPLOY-ORACLE.md) | **Free-forever deployment on Oracle Cloud Always Free** (recommended) |
| [docs/INSTALL.md](docs/INSTALL.md) | Generic deployment: VPS, Docker, credentials (Gmail/YouTube OAuth, Gemini, Pexels/Pixabay), import, first run, env vars, folder structure, cost table |
| [docs/WORKFLOWS.md](docs/WORKFLOWS.md) | Node-by-node explanation of every workflow, the data contracts between modules, how to re-run / swap modules |
| [docs/PROMPTS.md](docs/PROMPTS.md) | Every AI prompt template (trend brief, script, SEO captions) + prompt engineering notes |
| [docs/FFMPEG.md](docs/FFMPEG.md) | The ffmpeg recipes: zoompan, xfade chain math, karaoke .ass, sidechain ducking, loudnorm |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Error handling, retries, rate limits, dedupe, logging, backup, troubleshooting, scalability |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design rationale, module contracts, how to swap any module, roadmap (ComfyUI, ElevenLabs, Whisper…) |

## ✅ Compliance notes

- **Only original content.** The pipeline never downloads or reuses videos, clips,
  audio or artwork from other creators. Reference shorts are *analyzed* (patterns,
  pacing, hooks) — never copied.
- **Royalty-free assets only**: Pexels License, Pixabay License, SoundHelix
  (public-domain MP3s), or AI-generated gradient visuals.
- **YouTube ToS/API policy**: uploads start **unlisted** so you review before they
  go public; two uploads/day stay far inside API quota (10,000 units/day).
- The LLM is instructed to refuse copyrighted material and unverifiable claims.

## ⚠️ Before you run it

This is a **personal automation**, not a content farm. Posting 2×/day of any
content without human review can violate YouTube's *repetitious content* and
*inauthentic content* policies. The default privacy (`unlisted`) + completion
email give you a review gate. Keep topics original and add your own voice where
possible — see [docs/OPERATIONS.md](docs/OPERATIONS.md#youtube-policy-notes).
