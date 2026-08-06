# INSTALL — Full Deployment Guide

This guide takes you from an empty VPS to a running, self-hosted pipeline.
Estimated time: 45–90 minutes, most of it Google Cloud console clicks.

---

## 1. What you need

| Item | Free? | Where |
|---|---|---|
| VPS (2 vCPU / 2–4 GB RAM, 20 GB disk) | ~$4–6/mo paid, or free tiers (Oracle Cloud Always Free, Google Cloud e2-micro, AWS free tier) | any provider |
| n8n Community Edition | ✅ lifetime free | self-hosted (this repo) |
| Gmail account (the bot's mailbox) | ✅ | you already have one |
| YouTube channel + Google account | ✅ | you already have one |
| Gemini API key (free tier) | ✅ ~1,500 req/day on Flash | aistudio.google.com |
| YouTube Data API v3 key | ✅ 10,000 units/day | Google Cloud Console |
| Pexels API key | ✅ 200 req/hour | pexels.com/api |
| Pixabay API key | ✅ free | pixabay.com/api/docs |
| Edge TTS voices | ✅ free, no key | bundled |

> Nothing here requires a credit card. See the cost table at the end.

---

## 2. Provision the server (Debian/Ubuntu)

```bash
# as root (or sudo)
bash -c "$(curl -fsSL https://raw.githubusercontent.com/swanaa11/YT-Automation/main/scripts/setup.sh)"
```

Or manually:

```bash
apt-get update && apt-get install -y git docker.io docker-compose-v2
git clone https://github.com/swanaa11/YT-Automation.git
cd YT-Automation
cp .env.example .env
# generate secrets
echo "N8N_ENCRYPTION_KEY=$(openssl rand -hex 32)" >> .env
echo "N8N_USER_MANAGEMENT_JWT_SECRET=$(openssl rand -hex 32)" >> .env
docker compose up -d --build
```

The Docker image installs: **n8n + python3 + ffmpeg (libass/libx264) + DejaVu fonts
+ the Python deps**. The `worker/` folder is mounted read-only at `/data/worker`;
`data/` (runs, state, logs, cache) is a persistent volume.

Open `http://<server-ip>:5678` and create your n8n owner account.

> **Reverse proxy (optional but recommended):** put n8n behind Caddy/nginx with
> HTTPS (n8n OAuth redirects need a stable URL). Example Caddyfile:
> `n8n.example.com { reverse_proxy localhost:5678 }` and set
> `N8N_PROTOCOL=https`, `WEBHOOK_URL=https://n8n.example.com/`.

---

## 3. API keys & credentials

### 3.1 Gemini API key (free tier) — powers all AI decisions
1. Go to https://aistudio.google.com/apikey → **Create API key**.
2. Free tier: **Gemini 2.5 Flash** ≈ 1,500 requests/day, 10 RPM — far more than
   this pipeline needs (≈ 10 LLM calls per Short).
3. Add to `.env`: `GEMINI_API_KEY=...` (leave `LLM_PROVIDER=gemini`).

> Alternatives (no Google account): set `LLM_PROVIDER=openrouter` + `OPENROUTER_API_KEY`
> and `LLM_MODEL=deepseek/deepseek-chat-v3-0324:free`, or run local **Ollama**
> (`LLM_PROVIDER=ollama`, `LLM_MODEL=llama3.1`) on the same box.

### 3.2 YouTube Data API v3 key (trend research)
1. Google Cloud Console → create project → **APIs & Services → Library** →
   enable **YouTube Data API v3**.
2. **Credentials → Create credentials → API key** (no OAuth needed for search).
3. `.env`: `YOUTUBE_API_KEY=...`, `YOUTUBE_REGION=IN` (or US/GB…).

### 3.3 Pexels + Pixabay keys (royalty-free footage/music)
1. https://www.pexels.com/api/ → register → key. `.env`: `PEXELS_API_KEY=...`
2. https://pixabay.com/api/docs/ → key. `.env`: `PIXABAY_API_KEY=...`

> If you skip these, the pipeline still works — it renders animated gradient
> clips and uses public-domain SoundHelix music (verified in the offline test).

### 3.4 Gmail OAuth (the bot's mailbox)
The bot account sends the topic-request emails and watches for your replies.
**Use a dedicated Gmail address for the bot** (e.g. `ytbot@gmail.com`), not your
primary account.

In n8n UI: **Credentials → Add → Google Account** (OAuth2):
1. **Google Cloud Console** → project → **Library** → enable:
   - Gmail API
2. **OAuth consent screen** → External → add your primary email as a **Test user**
   (also add the bot's email).
3. **Credentials → Create credentials → OAuth client ID → Web application**,
   add redirect URI `https://<your-n8n-host>/rest/oauth2-credential/callback`.
4. In n8n: Credentials → Google Account OAuth2 → paste Client ID/Secret →
   **Sign in with Google** → authorize with the **bot** account.

### 3.5 YouTube OAuth (uploading)
1. In the **same** Google Cloud project, enable **YouTube Data API v3**
   (if not already).
2. OAuth consent screen: add scope **`.../auth/youtube.upload`** and the
   **channel's Google account** as a test user.
3. n8n → Credentials → **YouTube OAuth2 API** → same client ID/secret flow →
   authorize with the **channel's** Google account.
4. In n8n, test the credential: the picker should list your channel.

> **OAuth gotchas**
> - Test-user OAuth tokens expire every 7 days. Either publish the app
>   (Google review; fine for personal use if scopes are minimal) or re-auth
>   weekly, or set the consent screen to **Internal** if your Google Workspace
>   allows it.
> - YouTube quota: an upload costs ≈ 1,600 units → 2 uploads/day ≈ 3,200 units,
>   well under 10,000/day.

### 3.6 `.env` — the only file you need to edit
Fill in at minimum:

```ini
EMAIL_TO=you@gmail.com            # your inbox (receives requests + results)
GEMINI_API_KEY=AIza...
YOUTUBE_API_KEY=AIza...
PEXELS_API_KEY=...
PIXABAY_API_KEY=...
N8N_ENCRYPTION_KEY=<generated>
N8N_USER_MANAGEMENT_JWT_SECRET=<generated>
```

Then `docker compose restart n8n`.

---

## 4. Import the workflows

```bash
# CLI import (recommended, keeps ids stable):
docker compose exec n8n n8n import:workflow --input=/data/worker/../workflows
# (workflows are mounted under /data — mount point varies; simplest:)
docker compose cp workflows n8n:/tmp/wf
docker compose exec n8n n8n import:workflow --input=/tmp/wf
```

Or via the UI: **Workflows → ⋮ → Import from File** for each file in `workflows/`.

| File | Workflow | Must be active? |
|---|---|---|
| `yt-scheduler.json` | YT — 01 Daily Scheduler | ✅ Active |
| `yt-gmail-intake.json` | YT — 02 Gmail Intake | ✅ Active |
| `yt-orchestrator.json` | YT — 03 Orchestrator | ⏸ (called by 02) |
| `yt-mod-*.json` | modules 04–10 | ⏸ (called by 03) |
| `yt-error-handler.json` | YT — 99 Error Handler | ⏸ (set as error workflow) |

**Post-import checklist**
1. Open **02 Gmail Intake** → Gmail Trigger → pick your **Gmail credential**.
   Also re-pick the credential on every Gmail node (imports can't carry credential
   ids). Same for **YouTube Upload** node in module 10.
2. Set the **error workflow**: Workflows → Settings → *This workflow can be called
   by* / instance settings → **Error workflow = YT — 99 Error Handler** (set it as
   the default error workflow so every workflow reports failures by email).
3. Verify the orchestrator's "Run Orchestrator" node points at workflow id
   `yt-orchestrator`, and each module call at its `yt-mod-*` id (they are
   pre-wired to deterministic ids — only re-point if an import changed them).
4. Activate 01 and 02 (green toggle).

---

## 5. First run

1. **Offline smoke test on your laptop** (proves the whole engine works):
   ```bash
   pip install -r requirements.txt
   sudo apt install ffmpeg fonts-dejavu   # or brew install ffmpeg
   python3 worker/test_pipeline.py --topic "GTA V funny moments"
   # → data/runs/test-*/video.mp4  (open it!)
   ```
2. **n8n manual run:** open **02 Gmail Intake** → "Execute workflow" → wait — it
   polls for a matching unread email; send yourself a test email:
   ```
   To: <bot@gmail.com>
   Subject: Topic
   Topic: Funny cat fails compilation idea
   Reference Short: https://youtube.com/shorts/<id>
   Additional Notes: fast paced, funny sound effects
   ```
   The pipeline should run to completion (watch **03 Orchestrator** executions)
   and you'll get the completion email.
3. **Scheduler test:** open **01 Daily Scheduler** → execute manually → check you
   receive the "YouTube Shorts Topic Required" email.
4. **Review gate:** every upload starts **unlisted**. Check the video on YouTube,
   then flip it to public (or set `YOUTUBE_UPLOAD_PRIVACY=public` once you trust
   the output).

---

## 6. Folder structure (runtime)

```
data/
├── runs/<run_id>/        one folder per Short
│   ├── request.json      what you emailed (topic/reference/notes)
│   ├── brief.json        trend research output
│   ├── script.json       script + segments + voice style
│   ├── assets.json       clip + music manifest (with license info)
│   ├── audio.json        narration/music plan
│   ├── subs.ass          karaoke subtitles
│   ├── video.mp4         final 1080×1920 Short
│   ├── captions.json     title/description/hashtags/tags
│   ├── upload.json       video id + url
│   └── report.json       completion report (email source)
├── state/yt_state.db     SQLite: runs + processed message ids (dedupe)
├── logs/run_<id>.jsonl   structured event log per run
├── cache/assets/         downloaded stock files (hash-named, reused)
└── cache/llm/            LLM response cache (never pays twice for a prompt)
```

---

## 7. Changing the schedule

Open **01 Daily Scheduler** in n8n → Schedule Trigger → **Cron Expression** →
save. Default is `0 7,19 * * *` (07:00 & 19:00).

```text
0 7,19 * * *     # 07:00 and 19:00 daily (default)
0 */6 * * *      # every 6 hours
30 8 * * 1-5     # weekdays 08:30
```

Optional: to drive the schedule from `.env`, set the trigger's expression to
`={{ $env.SCHEDULE_CRON }}` and edit `SCHEDULE_CRON` in `.env` (restart n8n
afterwards: `docker compose restart n8n`).

---

## 8. Cost table (what "free" really means)

| Service | Free tier | Our usage/day | Cost |
|---|---|---|---|
| n8n Community | unlimited | 2 runs | $0 |
| Gemini 2.5 Flash | 1,500 req/day | ~10–14 calls | $0 |
| YouTube Data API | 10,000 units/day | ~300 (research) | $0 |
| YouTube upload | within quota | ~3,200 units | $0 |
| Gmail API | generous | ~4 messages | $0 |
| Pexels | 200 req/hr | ~10 | $0 |
| Pixabay | free key | ~10 | $0 |
| Edge TTS | free | ~10 clips | $0 |
| VPS | — | — | **only real cost** (free tiers exist) |

---

## 9. Upgrade path (optional, still ~free)

- **Better AI visuals**: point module 06 at a local **Stable Diffusion / ComfyUI**
  API (see ARCHITECTURE.md) — module contract unchanged.
- **More natural voices**: ElevenLabs free tier (10k chars/mo) via env override.
- **Better captions timing**: `faster-whisper` local transcription for
  word-level timestamps.

See [docs/ARCHITECTURE.md](ARCHITECTURE.md#roadmap) for details.
