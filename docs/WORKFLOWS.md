# WORKFLOWS — Node-by-Node Reference

This is the complete node-by-node guide for every workflow in `workflows/`.
The system is deliberately split into **tiny single-purpose workflows** so any
module can be swapped, re-run, or debugged in isolation.

---

## Architecture in one picture

```
01 Scheduler ──email──► you (topic request)
                            │ (you reply)
                            ▼
02 Gmail Intake ──► 03 Orchestrator ──► 04 Trend ─► 05 Script ─► 06 Assets
    (poll 1 min)       (runs modules,             │
     parse + dedupe)    retries, reports)         ▼
                                         07 Voice ─► 07b Subs ─► 08 Assemble
                                                              │
                                                              ▼
                                              09 Captions ─► 10 Upload ─► 11 Report
                                                                              │
                                                        completion email ◄───┘
```

**Key design decisions**
- Worker scripts (Python) do all heavy lifting; n8n Code nodes only reshape JSON
  (the Code sandbox has no network/filesystem access, by design).
- Files are exchanged through the run directory (`/data/runs/<run_id>/`); n8n
  reads them via base64 stdout of Execute Command, never via direct writes from
  Code nodes.
- The Gmail trigger polls every minute — your email reply is detected within
  ~1 minute, no webhooks required.

---

## Workflow 01 — YT Daily Scheduler (`yt-scheduler.json`)

| # | Node | Type | What it does |
|---|---|---|---|
| 1 | **Twice Daily** | Schedule Trigger (cron) | Fires at `0 7,19 * * *` (env `SCHEDULE_CRON`). Edit in UI or `.env`. |
| 2 | **Send Topic Request Email** | Gmail → Message → Send | Sends the topic template to `EMAIL_TO` with subject `EMAIL_TOPIC_SUBJECT`. `retryOnFail: 3` handles transient Gmail API errors. |

**Why there is no Wait node:** a long-running "wait for reply" execution would
need a resume webhook shared across workflows — fragile and invisible. Instead
the reply itself *is* the trigger (workflow 02). Functionally identical from
your side: nothing happens until you reply, and the pipeline starts the moment
you do.

---

## Workflow 02 — YT Gmail Intake (`yt-gmail-intake.json`)

| # | Node | Type | What it does |
|---|---|---|---|
| 1 | **Gmail Trigger (reply watcher)** | Gmail Trigger | Polls every 60 s (`pollTimes.custom` cron `*/1 * * * *`), `simple: true`, **unread only**, search: `from:<EMAIL_TO> AND (subject:"Topic" OR subject:"Short")`. Returns lightweight metadata only. |
| 2 | **Get Full Email** | Gmail → Message → Get | `simple: false` → returns the parsed body in `.text` (needed for parsing; only one email per poll). |
| 3 | **Parse Topic / Reference / Notes** | Code (JS) | Section parser: splits body on `Topic:` / `Reference Short:` / `Additional Notes:` headers, strips quoted history (`On … wrote:`), strips HTML entities. Extracts the first URL as `reference_url`. Builds `request` JSON + `request_b64` (base64 for the shell), generates `run_id`. |
| 4 | **Check Email Already Processed** | Execute Command | `python3 /data/worker/dedupe.py is-seen-msg --msg-id '…'` → exit code 1 = already processed (idempotency guard against double-triggering). |
| 5 | **Already Seen?** | IF | `$json.exitCode == 1` → branch 1 (stop) / branch 2 (continue). |
| 6 | **Stop (already processed)** | NoOp | Ends the branch quietly. |
| 7 | **Write request.json** | Execute Command | `mkdir -p <run_dir> && echo <b64> | base64 -d > request.json`. Creates the run folder and hands the parsed email to the pipeline. |
| 8 | **Mark Email Processed** | Execute Command | `dedupe.py mark-msg` — records the Gmail message id so it never re-triggers. |
| 9 | **Run Orchestrator** | Execute Sub-workflow | Calls workflow `yt-orchestrator`, passes the whole item through, waits for completion (`waitForSubWorkflow: true`). |

> **Retry/error policy:** nodes 2, 4, 7, 8 use `retryOnFail: 3` (60 s apart).
> If anything throws, n8n's error workflow (99) emails you.

---

## Workflow 03 — YT Orchestrator (`yt-orchestrator.json`)

The conductor. It receives the parsed request, prepares the run dir, guards
against duplicate topics, then calls the eight module workflows in order.

| # | Node | What it does |
|---|---|---|
| 1 | **When Executed by Another Workflow** | Execute Workflow Trigger, `inputSource: passthrough` — receives the request item from workflow 02. |
| 2 | **Prepare Run** (Code) | Normalizes the payload: `run_id`, `run_dir = $env.RUNS_DIR + '/' + run_id`, re-serializes `request.json` → `request_b64`. |
| 3 | **Write request.json** | Execute Command — same base64 trick (idempotent: only writes if missing, so manual test runs work too). |
| 4 | **Duplicate Topic Check** | Execute Command → `dedupe.py check-topic --topic '…'` (14-day window via `DEDUPE_WINDOW_DAYS`). |
| 5 | **Is Duplicate?** | IF on exit code. |
| 6a | **Notify Duplicate Skipped** → **Stop (duplicate)** | Gmail send + NoOp — you get an email instead of a duplicate Short. |
| 6b | **Record Run (started)** | Execute Command → `dedupe.py record-run` (status `started`). |
| 7–14 | **Module Trend/Script/Assets/Voice/Subtitles/Assemble/Captions** | Execute Sub-workflow × 7 → each `yt-mod-*` workflow with the run dir passed through. |
| 15 | **Read captions.json** | Execute Command → base64 of `captions.json` (title/description/tags for the upload). |
| 16 | **Decode Captions** | Code — decodes into `json.decoded`. |
| 17 | **Module YouTube Upload (with captions)** | Execute Sub-workflow → `yt-mod-upload` (now has title/description/tags). |
| 18–19 | **Read/Decode upload.json** | Same base64 pattern → `json.decoded.video_url`. |
| 20 | **Build Completion Report** | Execute Command → `report.py` reads every module output and writes `report.json` (warnings/errors collection). |
| 21–22 | **Read/Decode report.json** | → `json.decoded` = full report. |
| 23 | **Compose Completion Email** | Code — builds the human-readable email (title, link, timestamp, hashtags, warnings, errors). |
| 24 | **Send Completion Email** | Gmail Send to `EMAIL_TO`. |
| 25 | **Record Run (uploaded)** | Execute Command → `dedupe.py update-run` (status `uploaded` + `video_url`). |

**If a module fails:** its `retryOnFail` handles transient errors; if it still
fails, the whole execution fails → error workflow emails you, and the run stays
in `yt_state.db` with its last status (see OPERATIONS.md → Re-running a run).

---

## Module workflows (04–10)

Each is 2–6 nodes and shares the same skeleton:

```
[When Executed by Another Workflow] ──► [Execute Command: python3 worker/<mod>.py --dir <run_dir>]
```

The Execute Command nodes carry `retryOnFail: 3, waitBetweenTries: 60000`.
Their `RESULT:` stdout line is the module's contract (always parseable JSON).

| Workflow | Script | Reads | Writes |
|---|---|---|---|
| 04 Trend Research | `trend_research.py` | `request.json` | `brief.json` |
| 05 Script | `script_gen.py` | `brief.json` | `script.json` |
| 06 Assets | `asset_fetch.py` | `script.json` | `assets.json` |
| 07 Voice | `tts.py` | `script.json`, `assets.json` | `audio.json` |
| 07b Subtitles | `subtitles.py` | `script.json`, `audio.json` | `subs.ass` |
| 08 Assemble | `assemble.py` | `script.json`, `assets.json`, `audio.json`, `subs.ass` | `video.mp4` |
| 09 Captions | `captions_seo.py` | `brief.json`, `script.json` | `captions.json` |
| 10 Upload | (see below) | `captions.json`, `video.mp4` | `upload.json` |

### Workflow 10 — Upload (special, 6 nodes)

| # | Node | What it does |
|---|---|---|
| 1 | **When Executed by Another Workflow** | Passthrough — receives run dir + captions fields. |
| 2 | **Validate Video File** | Execute Command — `test -s video.mp4 && ffprobe duration` (fails fast if the render is missing/broken). |
| 3 | **Load Video Binary** | Read Binary File → binary property `data`. |
| 4 | **Upload to YouTube** | YouTube node: `resource: video, operation: upload`, title/description/tags from the payload, `privacyStatus` from env (`unlisted` default), category 24, made-for-kids false. Uses the **YouTube OAuth2 credential**. |
| 5 | **Build upload.json Payload** | Code — `{video_id, url, uploaded_at, …}` → base64. |
| 6 | **Write upload.json** | Execute Command — base64 → file (so the orchestrator + dedupe can read it). |

> The upload node's `tags` field is a comma-separated string — the captions
> module provides exactly that in `tags`.

---

## Workflow 99 — Error Handler (`yt-error-handler.json`)

| # | Node | What it does |
|---|---|---|
| 1 | **Error Trigger** | Fires when any workflow (set as its error workflow) fails. |
| 2 | **Email Execution Error** | Gmail send: workflow name, execution id, failing node, error message, run dir. |

**To enable:** n8n → Settings → Error Workflows → set **YT — 99 Error Handler**
as the instance-wide error workflow. Failures then email you automatically with
the run id so you can inspect `data/logs/run_<id>.jsonl`.

---

## Data contracts (the module swap interface)

Every module communicates only through JSON files in the run dir. To replace a
module (e.g. swap trend research for your own service), keep the file contract:

```
request.json:   {request_id, topic, reference_url, notes, source_email, received_at}
brief.json:     {niche, angle, trending_keywords[], hooks[], title_ideas[],
                 format_analysis{…}, reference_analysis|null, sources[]}
script.json:    {topic, niche, angle, hook, voice_style,
                 segments[{text, visual_hint, duration_s, emotion}], cta,
                 total_duration_s, title_candidates[], description_draft, hashtags[]}
assets.json:    {clips[{path, duration_s, source, license, query}],
                 music{path, volume, source, license, title}}
audio.json:     {mode, narration{enabled, voice, segments[{index,path,duration_s,text}]},
                 music{enabled, path, volume}, degraded}
subs.ass:       ASS-formatted karaoke captions (libass)
captions.json:  {title, description, hashtags[], tags, thumbnail_text}
upload.json:    {ok, video_id, url, title, privacy, uploaded_at}
report.json:    {ok, video_url, title, description, hashtags, uploaded_at,
                 privacy, duration_s, size_mb, warnings[], errors[]}
```

---

## How to re-run / debug a single module

```bash
# 1) replay a request into a fresh run dir
RUN=$(date +%s); mkdir -p data/runs/$RUN
cp data/fixtures/request.sample.json data/runs/$RUN/request.json

# 2) run just the modules you want
python3 worker/trend_research.py --dir data/runs/$RUN
python3 worker/script_gen.py      --dir data/runs/$RUN
python3 worker/assemble.py        --dir data/runs/$RUN

# 3) watch the log
tail -f data/logs/run_$RUN.jsonl
```

Or in n8n: open any module workflow → **Execute workflow** with a pinned test
input (`{ "run_dir": "/data/runs/<id>" }`).
