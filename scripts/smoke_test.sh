#!/usr/bin/env bash
# Post-deploy smoke test:  BASE_URL=https://agent.example.ch API_KEY=... scripts/smoke_test.sh
set -euo pipefail
: "${BASE_URL:?}" "${API_KEY:?}"
curl -fsS "$BASE_URL/health" >/dev/null && echo "health ok"
curl -fsS "$BASE_URL/ready" | grep -q '"ready":true' && echo "ready ok"
out=$(curl -fsS -X POST "$BASE_URL/v1/ask" -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' \
      -d '{"question":"What is the deadline to file a claim?"}')
echo "$out" | grep -q '"grounded":true' && echo "grounded answer ok" || { echo "FAILED: $out"; exit 1; }
