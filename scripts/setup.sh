#!/usr/bin/env bash
# setup.sh — one-shot provisioning for a fresh VPS (Debian/Ubuntu)
# Run as root:  bash scripts/setup.sh
set -euo pipefail

echo "==> Updating system"
apt-get update -qq
apt-get install -y -qq curl git docker.io docker-compose-v2 >/dev/null

echo "==> Enabling docker"
systemctl enable --now docker || service docker start || true

cd "$(dirname "$0")/.."

echo "==> Preparing .env"
if [ ! -f .env ]; then
  cp .env.example .env
  echo "!! Created .env from .env.example — EDIT IT NOW (nano .env)"
else
  echo "   .env already exists, leaving it alone"
fi

echo "==> Preparing data dirs"
mkdir -p data/runs data/state data/logs data/cache
touch data/runs/.gitkeep data/state/.gitkeep data/logs/.gitkeep data/cache/.gitkeep

echo "==> Generating encryption keys (if missing)"
if ! grep -q "N8N_ENCRYPTION_KEY=.\+" .env; then
  echo "N8N_ENCRYPTION_KEY=$(openssl rand -hex 32)" >> .env
fi
if ! grep -q "N8N_USER_MANAGEMENT_JWT_SECRET=.\+" .env; then
  echo "N8N_USER_MANAGEMENT_JWT_SECRET=$(openssl rand -hex 32)" >> .env
fi

echo "==> Building and starting"
docker compose up -d --build

echo ""
echo "✔ Done. n8n is on http://<your-server-ip>:$(grep N8N_PORT .env | cut -d= -f2 || echo 5678)"
echo "  Next steps:"
echo "   1. nano .env           → set EMAIL_TO, GEMINI_API_KEY, YOUTUBE_API_KEY, keys"
echo "   2. docker compose restart n8n"
echo "   3. Open n8n, create credentials (Gmail + YouTube OAuth), import workflows/"
echo "   4. Run  python3 worker/test_pipeline.py  on any machine with ffmpeg to smoke-test"
