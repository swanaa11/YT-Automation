#!/usr/bin/env bash
# setup-oracle.sh — one-shot provisioning for Oracle Cloud Always Free Ubuntu VM
# Run as:  sudo bash scripts/setup-oracle.sh
# Installs Docker, clones the repo (if missing), builds the ARM-compatible
# image (n8n + python + ffmpeg + fonts), generates n8n secrets, starts it.
set -euo pipefail

echo "==> Installing docker + compose"
apt-get update -qq
apt-get install -y -qq ca-certificates curl git \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list \
    && apt-get update -qq \
    && apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

systemctl enable --now docker

REPO="${REPO_DIR:-$HOME/YT-Automation}"
if [ ! -d "$REPO" ]; then
  echo "==> Cloning YT-Automation"
  git clone https://github.com/swanaa11/YT-Automation.git "$REPO"
fi
cd "$REPO"

echo "==> Preparing .env"
if [ ! -f .env ]; then
  cp .env.example .env
  echo "!! .env created — EDIT IT NOW (nano .env) and set EMAIL_TO + API keys."
else
  echo "   .env exists, leaving it alone"
fi

echo "==> Preparing data dirs"
mkdir -p data/runs data/state data/logs data/cache

echo "==> Generating n8n secrets (if missing)"
grep -q '^N8N_ENCRYPTION_KEY=.\+' .env 2>/dev/null \
  || echo "N8N_ENCRYPTION_KEY=$(openssl rand -hex 32)" >> .env
grep -q '^N8N_USER_MANAGEMENT_JWT_SECRET=.\+' .env 2>/dev/null \
  || echo "N8N_USER_MANAGEMENT_JWT_SECRET=$(openssl rand -hex 32)" >> .env

echo "==> Building image (ARM) and starting"
docker compose up -d --build

echo ""
echo "✔ n8n is starting. Open http://<PUBLIC_IP>:5678 in your browser."
echo "  Steps after that:"
echo "   1. nano .env  → set EMAIL_TO, GEMINI_API_KEY, YOUTUBE_API_KEY, PEXELS/PIXABAY keys"
echo "   2. docker compose restart n8n"
echo "   3. Create Gmail + YouTube OAuth credentials in n8n"
echo "   4. Import workflows/*.json and activate 01 + 02"
echo ""
echo "  Full guide: docs/DEPLOY-ORACLE.md"
