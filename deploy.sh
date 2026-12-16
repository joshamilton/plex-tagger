#!/usr/bin/env bash
# Build the image on the Synology NAS from this machine's current checkout, and (re)start the container plex-tagger.
# Only the plex-tagger service of docker-compose.yml is built and started. No other container is touched.
set -euo pipefail

CONTEXT="synology"

if ! docker context inspect "$CONTEXT" >/dev/null 2>&1; then
  echo "Docker context '$CONTEXT' not found. See README 'Running in Docker on a Synology NAS' to create it." >&2
  exit 1
fi

if [ ! -f .env ]; then
  echo ".env not found. Copy .env.example to .env and check the three group ids." >&2
  exit 1
fi

docker --context "$CONTEXT" compose build
docker --context "$CONTEXT" compose up -d
