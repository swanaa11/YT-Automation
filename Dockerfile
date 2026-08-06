# ─────────────────────────────────────────────────────────────────────────────
# YT-Automation — n8n + worker runtime image
#
# Built on the official n8n image, adding the Python worker toolchain:
#   python3, ffmpeg (with libass + libx264), DejaVu fonts (for burned captions),
#   and the Python packages used by /data/worker scripts.
#
# The worker scripts are mounted read-only at /data/worker and executed with the
# Execute Command node. /data (runs/state/logs/cache) is a persistent volume.
# ─────────────────────────────────────────────────────────────────────────────
FROM docker.n8n.io/n8nio/n8n:latest

USER root

# Python + ffmpeg + fonts (Alpine)
RUN apk add --no-cache \
        python3 py3-pip ffmpeg fontconfig ttf-dejavu \
    && python3 -m pip install --no-cache-dir --break-system-packages \
        requests \
        python-dotenv \
        edge-tts \
        feedparser \
        Pillow \
        google-api-python-client \
        google-auth-oauthlib \
        google-auth

# Worker scripts + data volumes
RUN mkdir -p /data/worker /data/runs /data/state /data/logs /data/cache \
    && chown -R node:node /data

# Font cache (so libass finds DejaVu immediately)
RUN fc-cache -f >/dev/null 2>&1 || true

USER node

ENV N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS=true

EXPOSE 5678
