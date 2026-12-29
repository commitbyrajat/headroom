#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
docker compose build gateway
docker compose up -d redis state-redis
docker compose run --rm -e HEADROOM_MEMORY_ENABLED=1 model-cache
docker compose run --rm --no-deps --entrypoint python \
  -e HEADROOM_MEMORY_ENABLED=0 -e HEADROOM_CCR_ENABLED=0 \
  -v "$PWD/scripts:/verification:ro" \
  gateway /verification/live_integration.py
docker compose run --rm --no-deps --entrypoint python \
  -v "$PWD/scripts:/verification:ro" \
  gateway /verification/verify_state.py
