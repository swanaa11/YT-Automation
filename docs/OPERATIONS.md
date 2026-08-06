# OPERATIONS — Errors, Retries, Rate Limits, Dedupe, Logging, Troubleshooting

---

## 1. Error handling — three layers

| Layer | Mechanism | Catches |
|---|---|---|
| 1. Worker scripts | `try/except` per module → fallback logic (template brief/script/captions, generated clips, silence narration) | LLM down, stock API down, no keys |
| 2. Execute Command nodes | `retryOnFail: 3, waitBetweenTries: 60000` on every module call | transient shell/API failures |
| 3. n8n error workflow | **YT — 99 Error Handler** emails you workflow/execution/node/error + run dir | anything that still fails |

Every module prints `RESULT: {json}` — the `ok` field tells n8n (and you)
whether the step succeeded. Run dirs + `data/logs/run_<id>.jsonl` keep full
context for post-mortems.

**Module-level fallbacks (pipeline never fully dies):**
- Trend research: rule-based brief from live YouTube API results (needs only
  `YOUTUBE_API_KEY`; without any keys it still produces a topic-based brief).
- Script: 7-segment template script (original text, scaled to 30–60 s).
- Assets: PIL gradient clips; SoundHelix public-domain music; generated pad.
- Voice: timed-silence narration (video still renders with music + captions;
  `degraded: true` is reported in the completion email).
- Captions: deterministic title/description/hashtags from the script.

---

## 2. Retry & rate-limit handling

**Inside the Python workers** (`lib.py`):
```python
with_retry(fn, attempts=3, base=2.0, cap=60.0)   # exponential backoff + jitter
```
- HTTP **429** and **5xx** raise `RateLimitedError` → retried with backoff.
- LLM calls retry 3×; YouTube API calls retry 3×; asset downloads retry 3×.
- LLM replies are disk-cached, so retries never double-spend quota.

**Rate limit budget per day (2 Shorts):**

| API | Daily budget | Pipeline usage | Headroom |
|---|---|---|---|
| Gemini free | 1,500 req | ~20 | 98% |
| YouTube Data API | 10,000 units | ~300–600 | 94% |
| YouTube upload | 1,600 units/upload | 3,200 | 68% |
| Pexels | 200 req/hr | ~20 | 90% |
| Gmail | ~1,000,000 | ~10 | ~100% |

If you ever hit a limit, the pipeline **pauses via backoff**, and if it still
fails, the error workflow emails you — nothing silently drops.

---

## 3. Duplicate-content prevention

`worker/dedupe.py` owns a SQLite DB (`data/state/yt_state.db`, WAL mode):

```
runs:      request_id, topic, topic_hash, status, title, video_id, video_url, created_at, updated_at
messages:  msg_id, processed_at, request_id
```

| Check | When | Effect |
|---|---|---|
| `is-seen-msg` | Gmail intake, before starting | same email never processed twice (exit 1 → stop) |
| `check-topic` | Orchestrator, before modules | same topic within `DEDUPE_WINDOW_DAYS` (default 14) → "duplicate skipped" email, no video |
| `mark-msg` / `record-run` | intake / start | idempotency + run ledger |
| `update-run` | after upload | status `uploaded` + `video_url` persisted |

Topic matching uses a **SHA-256 of the lowercased topic**, so "GTA V funny
moments" ≠ "GTA V funny moments!" — edit `dedupe.py` if you want fuzzy matching
(e.g. normalized tokens).

CLI:
```bash
python3 worker/dedupe.py recent-runs --limit 10
python3 worker/dedupe.py check-topic --topic "GTA V" 
```

---

## 4. Logging

- `data/logs/run_<run_id>.jsonl` — one JSON line per event:
  `{"ts":…, "run_id":…, "event":"trend_done", "niche":"gaming", …}`
- The orchestrator logs start/finish per module; failures log the reason.
- n8n itself keeps execution history (`EXECUTIONS_DATA_PRUNE=true`,
  `EXECUTIONS_DATA_MAX_AGE=336` h).

```bash
tail -f data/logs/run_<id>.jsonl | jq .
# summary of a run:
jq -r '.event' data/logs/run_<id>.jsonl | sort | uniq -c
```

---

## 5. Troubleshooting quick reference

| Symptom | Likely cause | Fix |
|---|---|---|
| Gmail trigger sees nothing | Search filter too strict / wrong sender | Check `EMAIL_TO`; test search `from:you@gmail.com` in Gmail UI; Trigger → readStatus `unread` |
| "Credential not found" | Imported workflows can't carry credential ids | Re-select the Gmail/YouTube credential on each node once |
| Upload fails "quota" | YouTube quota exhausted | Wait 24 h; upload is ~1,600 units of 10,000 |
| `video.mp4` missing | module 08 failed | Check `assemble_cmd` log event; run `python3 worker/assemble.py --dir <run>` manually |
| Captions not in video | `libass` missing | Docker image includes it; on bare metal: `apt install ffmpeg` from Debian 12+/Ubuntu 22.04+ |
| "matches no streams" ffmpeg error | label fan-out without asplit | Already fixed in code — don't remove `asplit` (see FFMPEG.md §5) |
| Empty/short video (only ~4 s) | xfade offset math regression | See FFMPEG.md §2; re-run `test_pipeline.py` and check `nb_read_frames` ≈ 30×duration |
| Edge TTS silent | network blocked / Microsoft endpoint | Check `edge_tts_error` logs; video degrades to music+captions and reports it |
| LLM fallback always used | `GEMINI_API_KEY` unset / wrong provider | `python3 -c "from worker.llm import is_configured; print(is_configured())"` |
| Execution fails in a module | check `data/logs/run_<id>.jsonl` for the module's `*_failed` event | Re-run the module manually with the same `--dir` |

---

## 6. Re-running a failed run

```bash
RUN=<run_id>
# restart from any module (each is idempotent — files are overwritten):
python3 worker/trend_research.py --dir data/runs/$RUN   # if research failed
python3 worker/assemble.py       --dir data/runs/$RUN   # if render failed
# then in n8n: execute module 10 with input {"run_dir": "/data/runs/<id>", ...}
```
Because every module writes only its own file, partial runs are safe to resume.

---

## 7. Backups

```bash
# everything that matters (state DB + logs; videos are reproducible):
tar czf backup-$(date +%F).tgz data/state data/logs .env
# keep cache? it saves API quota — include data/cache if you want zero re-downloads
```
Add `0 3 * * * tar …` to cron or a `docker compose exec` cron job.

---

## 8. Scalability notes

- **More uploads/day**: raise cron frequency; quotas have huge headroom
  (Gemini 1,500 req/day ≈ 100+ Shorts; YouTube quota ≈ 6 uploads/day).
- **Multiple channels**: clone module 10, point the YouTube node at another
  credential, add a `CHANNEL` env; the run dir contract is unchanged.
- **Queue mode**: n8n supports queue mode (Redis) when you outgrow one process;
  the Execute Command nodes run on workers, so pin `EXECUTIONS_MODE=queue`
  + worker affinity if you need it.
- **Heavier visuals**: swap module 06 for a ComfyUI/SD HTTP call — the
  `assets.json` contract is the only interface (see ARCHITECTURE.md).

---

## 9. YouTube policy notes (read this)

- The pipeline generates **original scripts and edits**; it never re-uploads or
  transforms third-party footage. Reference shorts are analyzed for *patterns*
  only.
- Uploads default to **unlisted** — review each video before making it public.
  Repeated identical formats may still be flagged as *repetitious content*;
  vary your topics and scripts (the LLM temperature + trend research help).
- Keep the channel's **self-declared made-for-kids** setting accurate
  (currently `false` — if your content targets kids, change it).
- Don't use this to spam; organic growth beats volume. Two quality Shorts/day
  is a reasonable ceiling.
