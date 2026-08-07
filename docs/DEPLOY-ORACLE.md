# DEPLOY-ORACLE — Free forever deployment on Oracle Cloud Always Free

This guide runs the entire YT-Automation stack on an **Oracle Cloud Always Free**
VM: **$0/month, forever**, with enough power for n8n + ffmpeg (up to 4 ARM CPU /
24 GB RAM). The only thing Oracle asks for is a card for identity verification —
**you are never charged** while staying inside Always Free limits.

> Why not Vercel/Render? Vercel cannot run always-on n8n + ffmpeg + persistent
> storage (see README → "Why not Vercel"). Render free instances sleep after
> 15 min idle, which breaks the in-app schedule. Oracle's always-on VM is the
> best genuinely free home for this stack.

---

## 1. Create the Oracle Cloud account (10 min)

1. Go to **https://signup.cloud.oracle.com** and sign up (any email).
2. Enter your card — used only for identity verification, **never charged**
   while you stay within Always Free limits.
3. Pick a **home region** — this is permanent, choose one close to you
   (e.g. Mumbai `ap-mumbai-1` for India, Singapore, Frankfurt…).

> ⚠️ Choose your home region carefully — you can't change it later, and Always
> Free capacity lives in that region.

## 2. Create the VM (15 min)

1. Console → **Compute → Instances → Create instance**.
2. **Name**: `yt-automation`.
3. **Placement** → check **"Always Free eligible"** (usually automatic).
4. **Image**: **Canonical Ubuntu 22.04** (or 24.04) — default is fine.
5. **Shape**: **VM.Standard.A1.Flex (Arm)** — Always Free eligible.
   - OCPUs: **2** (of 4 free) — plenty; you can scale later.
   - Memory: **12 GB** (of 24 free) — comfortable for ffmpeg renders.
6. **Networking**: default VCN is fine. You'll open port 5678 later.
7. **Add SSH keys**: either paste an existing public key, or *Save private key*
   (`.pem`) — you'll need it to log in. **Keep it safe.**
8. Click **Create**.

> If "Always Free eligible" is grayed out: you're over the free quota in your
> region, or capacity is temporarily full — retry later or try another shape.

## 3. Open port 5678 (n8n web UI)

1. Console → **Networking → Virtual cloud networks** → your VCN →
   **Security Lists** → *Default Security List* → **Add Ingress Rules**.
2. Add:
   - Source CIDR: `0.0.0.0/0`
   - IP protocol: **TCP**
   - Destination port: **5678**
   - Description: `n8n web UI`

(You can restrict this to your own IP instead of `0.0.0.0/0` for extra safety.)

## 4. Log in and install everything (10 min)

```bash
ssh -i your-key.pem ubuntu@<PUBLIC_IP>
# on the VM:
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/swanaa11/YT-Automation.git
cd YT-Automation
cp .env.example .env
nano .env        # ← fill EMAIL_TO + your API keys (below)
sudo bash scripts/setup.sh
```

**The setup script** installs Docker, generates n8n encryption secrets, builds
the image (n8n + python + ffmpeg + fonts — the Dockerfile is ARM-compatible),
and starts everything with `docker compose up -d`.

### 4.1 `.env` — the essentials

```ini
EMAIL_TO=you@gmail.com          # your inbox (topic requests + results)
GEMINI_API_KEY=AIza...          # aistudio.google.com/apikey (free tier)
YOUTUBE_API_KEY=AIza...         # Google Cloud → enable YouTube Data API v3 → key
PEXELS_API_KEY=...              # pexels.com/api (free)
PIXABAY_API_KEY=...             # pixabay.com/api/docs (free)
GENERIC_TIMEZONE=Asia/Kolkata   # your timezone — schedule fires in this TZ
WEBHOOK_URL=http://<PUBLIC_IP>:5678/   # needed for the OAuth login redirect
```

> **N8N_ENCRYPTION_KEY and N8N_USER_MANAGEMENT_JWT_SECRET are generated
> automatically** by setup.sh (openssl rand -hex 32) and appended to `.env`.

## 5. Access n8n + set up credentials (20 min)

1. Browser → **http://<PUBLIC_IP>:5678** → create the n8n owner account
   (email + password).
2. Create the **Gmail OAuth credential**:
   - Google Cloud Console → project → enable **Gmail API** → OAuth consent
     screen (External, test mode) → add your primary email as test user →
     OAuth client ID (Web application) → redirect URI
     `http://<PUBLIC_IP>:5678/rest/oauth2-credential/callback`
   - n8n → Credentials → **Google Account OAuth2** → Client ID/Secret →
     **Sign in with Google** → authorize with the **bot** Gmail
     (e.g. `ytbot@gmail.com` — a dedicated mailbox for the automation).
3. Create the **YouTube OAuth credential**:
   - Same Google project → enable **YouTube Data API v3** → same OAuth client
   - n8n → Credentials → **YouTube OAuth2 API** → authorize with your
     **channel's** Google account.
4. **Import workflows**: Workflows → ⋮ → Import from File → all 12 files in
   `workflows/`.
5. **Re-attach credentials** on the imported nodes (Gmail nodes + YouTube
   upload node) — imports don't carry credential ids.
6. **Activate** (green toggle): **YT — 01 Daily Scheduler** and
   **YT — 02 Gmail Intake**.
7. Optional: Settings → Error Workflows → set **YT — 99 Error Handler** as
   instance error workflow.

## 6. Test end to end

```bash
# on the VM (smoke test the engine — no keys needed):
cd YT-Automation && python3 worker/test_pipeline.py
```
Then send a test email to the bot mailbox:
```
To: ytbot@gmail.com
Subject: Topic
Topic: Funny cat fails
Additional Notes: fast paced
```
Within ~1 minute the pipeline starts; ~3–5 min later you get the completion
email with the unlisted YouTube link. Review it → set public.

---

## 7. Keep it alive & secure

- **Updates**: `cd YT-Automation && git pull && docker compose up -d --build`
- **Restart after reboot**: `setup.sh` doesn't install auto-start — add it once:
  ```bash
  sudo docker update --restart unless-stopped yt-automation
  ```
  (or install docker's systemd unit — `sudo systemctl enable docker`).
- **Backups**: `tar czf backup.tgz data/state data/logs .env` — add to cron.
- **HTTPS (recommended)**: install **Caddy** for automatic TLS:
  ```bash
  sudo apt install -y caddy
  sudo tee /etc/caddy/Caddyfile >/dev/null <<'EOF'
  n8n.example.com {
      reverse_proxy localhost:5678
  }
  EOF
  sudo systemctl reload caddy
  ```
  Then set `N8N_PROTOCOL=https`, `WEBHOOK_URL=https://n8n.example.com/` in
  `.env` and `docker compose restart n8n`. (You need a domain name for this.)

## 8. OAuth token expiration note

Test-mode Google OAuth tokens expire after **7 days**; after that the workflow
fails until you re-authorize (Credentials → re-run "Sign in with Google").
Options:
- Publish the OAuth app (Google review — fine for personal use), or
- Set the consent screen to **Internal** if you use Google Workspace, or
- Re-authorize weekly (a 30-second click).

## 9. Free-tier limits at a glance

| Resource | Always Free | This stack uses |
|---|---|---|
| ARM OCPU | 4 total | 2 |
| RAM | 24 GB total | 12 GB |
| Block volume | 200 GB | ~5–10 GB |
| Outbound data | 10 TB/mo | tiny |
| n8n + ffmpeg + python | — | all in the Docker image |

**Total monthly cost: ₹0 / $0.**
