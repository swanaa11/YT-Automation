"""
upload_youtube.py — module 10 (OPTIONAL alternative to n8n's YouTube node).

Reads :   captions.json, video.mp4 (in run dir)
Writes:   upload.json  {video_id, url, uploaded_at, privacy}

Why optional: the default pipeline uploads through n8n's native YouTube node
(credentials managed in the n8n UI). Use this script instead if you prefer
OAuth via a client_secret.json file, or want to run the upload outside n8n.

Setup:
  1. pip install google-api-python-client google-auth-oauthlib
  2. Google Cloud → APIs & Services → enable "YouTube Data API v3"
  3. Create OAuth client (Desktop app) → download client_secret.json
  4. Run once interactively:  python3 worker/upload_youtube.py --dir <run_dir>
     (opens a browser; token.json is saved and reused afterwards)

Quota: an upload costs ~1600 units of the daily 10,000 — two uploads/day is fine.
Resumable upload with retries; the script refuses to run when the privacy
setting is invalid or the video is missing.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import env, iso_now, load_json, log_event, probe_duration, save_json  # noqa: E402


def get_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
              "https://www.googleapis.com/auth/youtube.readonly"]
    creds = None
    token = Path(env("TOKEN_PATH", "token.json"))
    secret = Path(env("CLIENT_SECRET_PATH", "client_secret.json"))
    if token.exists():
        creds = Credentials.from_authorized_user_file(str(token), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not secret.exists():
                raise RuntimeError("client_secret.json not found — see upload_youtube.py header")
            flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
            creds = flow.run_local_server(port=0)
        token.write_text(creds.to_json())
    return build("youtube", "v3", credentials=creds)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--dry-run", action="store_true",
                    help="validate everything but do not upload")
    args = ap.parse_args()
    run_dir = Path(args.dir)
    captions = load_json(run_dir / "captions.json") or {}
    video = run_dir / "video.mp4"
    run_id = captions.get("request_id", run_dir.name)

    if not video.exists():
        print("RESULT: " + json.dumps({"ok": False, "error": "video.mp4 missing"}))
        return 1
    dur = probe_duration(video)
    if not (15 <= dur <= 180):
        print("RESULT: " + json.dumps({"ok": False,
                                       "error": f"duration {dur}s not Shorts-compatible"}))
        return 1

    title = (captions.get("title") or "").strip()
    if not title:
        print("RESULT: " + json.dumps({"ok": False, "error": "captions.json has no title"}))
        return 1

    privacy = env("YOUTUBE_UPLOAD_PRIVACY", "unlisted")
    if privacy not in ("private", "public", "unlisted"):
        print("RESULT: " + json.dumps({"ok": False, "error": f"bad privacy {privacy}"}))
        return 1

    desc = (captions.get("description") or "") + "\n\n" + " ".join(captions.get("hashtags") or [])
    tags = [t for t in (captions.get("tags") or "").split(",") if t.strip()]
    body = {
        "snippet": {"title": title, "description": desc[:5000], "tags": tags[:20],
                    "categoryId": env("UPLOAD_CATEGORY_ID", "24")},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }

    log_event(run_id, "upload_start", title=title[:60], privacy=privacy, dry_run=args.dry_run)
    if args.dry_run:
        print("RESULT: " + json.dumps({"ok": True, "dry_run": True, "title": title,
                                       "size_mb": round(video.stat().st_size / 1e6, 2)}))
        return 0

    try:
        from googleapiclient.http import MediaFileUpload
        yt = get_service()
        media = MediaFileUpload(str(video), chunksize=8 * 1024 * 1024, resumable=True)
        req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
        resp = None
        import time
        for attempt in range(5):
            try:
                while resp is None:
                    status, resp = req.next_chunk()
                    if status and attempt == 0:
                        log_event(run_id, "upload_progress", pct=int(status.progress() * 100))
                break
            except Exception as exc:  # noqa: BLE001
                if attempt >= 4:
                    raise
                log_event(run_id, "upload_retry", attempt=attempt, reason=str(exc)[:200])
                time.sleep(2 ** attempt * 5)
        vid = resp["id"]
        result = {"ok": True, "video_id": vid,
                  "url": f"https://youtu.be/{vid}",
                  "title": title, "privacy": privacy,
                  "uploaded_at": iso_now()}
        save_json(run_dir / "upload.json", result)
        log_event(run_id, "upload_done", video_id=vid)
        print("RESULT: " + json.dumps(result))
        return 0
    except Exception as exc:  # noqa: BLE001
        log_event(run_id, "upload_failed", reason=str(exc)[:400])
        print("RESULT: " + json.dumps({"ok": False, "error": str(exc)[:400]}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
