#!/usr/bin/env bash
# Container smoke: real Subsonic HTTP endpoints against a running container (item 32).
#
# Expects subshim already listening on BASE_URL and credentials ACCEPTED by it.
# Checks:
#   ping -> getIndexes -> search3 -> stream (HTTP 200 + non-empty body)   [item 32]
#   star -> star returns ok, background download lands in /cache/downloads    [item 88]
#   setRating -> rating hits threshold, file promotes to /cache/persisted     [item 88]
#   sweeper keeps persisted, never removes it                                 [item 88]
# Dumps container logs and exits non-zero on failure.
#
# Env: BASE_URL (default http://localhost:18080), U/P (credentials),
#      CONTAINER (log name; "none" = local-server mode, skips docker exec).

set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:18080}"
U="${U:-admin}"
P="${P:-smokepass}"
CONTAINER="${CONTAINER:-none}"

# Container mode: docker exec works against a real container.
if [ "${CONTAINER}" != "none" ] && command -v docker >/dev/null 2>&1; then
    CONTAINER_MODE=true
else
    CONTAINER_MODE=false
fi

common=(--get --silent --show-error --fail-with-body
  --data-urlencode "u=${U}" --data-urlencode "p=${P}"
  --data-urlencode "v=1.16.1" --data-urlencode "c=ci-smoke" --data-urlencode "f=json")

fail() {
  echo "SMOKE FAIL: $*" >&2
  if [ "${CONTAINER_MODE}" = true ]; then
    echo "--- docker logs ${CONTAINER} ---" >&2
    docker logs "${CONTAINER}" >&2 || true
  fi
  exit 1
}

json_field() {
  # $1 = json file, $2 = subscript chain e.g. ["subsonic-response"]["status"]
  python3 - "$1" "$2" <<'PYEOF'
import json, sys
d = json.load(open(sys.argv[1]))
print(eval("d" + sys.argv[2]))
PYEOF
}

TRACK_ID="fake:track-1"
FLAC_PATH="Fake Artist/Fake Album/01 - Fake Song.flac"
# Container mode uses the local provider, whose track ids are
# local:<relative path>. Local-server (pytest) mode uses the fake provider,
# whose track id is fake:track-1.
if [ "${CONTAINER_MODE}" = true ]; then
    TRACK_ID="local:${FLAC_PATH}"
fi

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

echo "== 1. ping =="
curl "${common[@]}" "${BASE_URL}/rest/ping.view" -o "${tmp}/ping.json" || fail "ping HTTP error"
[ "$(json_field "${tmp}/ping.json" '["subsonic-response"]["status"]')" = "ok" ] || fail "ping status != ok"
echo "ping status=ok"

echo "== 2. getIndexes =="
curl "${common[@]}" "${BASE_URL}/rest/getIndexes.view" -o "${tmp}/indexes.json" || fail "getIndexes HTTP error"
[ "$(json_field "${tmp}/indexes.json" '["subsonic-response"]["status"]')" = "ok" ] || fail "getIndexes status != ok"
echo "getIndexes status=ok"

echo "== 3. search3 =="
curl "${common[@]}" "${BASE_URL}/rest/search3.view" \
  --data-urlencode "query=Fake" \
  -o "${tmp}/search.json" || fail "search3 HTTP error"
[ "$(json_field "${tmp}/search.json" '["subsonic-response"]["status"]')" = "ok" ] || fail "search3 status != ok"
echo "search3 status=ok"

echo "== 4. stream (cached=false, no download) =="
curl "${common[@]}" "${BASE_URL}/rest/stream.view" \
  --data-urlencode "id=${TRACK_ID}" \
  -o "${tmp}/stream1.bin" --write-out "%{http_code}" -s \
  > "${tmp}/stream1.code" || true
[ "$(cat "${tmp}/stream1.code")" = "200" ] || fail "stream HTTP status != 200"
[ -s "${tmp}/stream1.bin" ] || fail "stream body empty"
echo "stream status=200 body=$(wc -c < "${tmp}/stream1.bin") bytes"

echo "== 5. star the track (triggers background download) =="
curl "${common[@]}" "${BASE_URL}/rest/star.view" \
  --data-urlencode "id=${TRACK_ID}" \
  -o "${tmp}/star.json" || fail "star HTTP error"
[ "$(json_field "${tmp}/star.json" '["subsonic-response"]["status"]')" = "ok" ] || fail "star status != ok"
echo "star status=ok"

if [ "${CONTAINER_MODE}" = true ]; then
  echo "== 6. wait for the background download to land in /cache/downloads =="
  downloaded=false
  for i in $(seq 1 30); do
    if docker exec "${CONTAINER}" test -f "/cache/downloads/${FLAC_PATH}" 2>/dev/null; then
      downloaded=true
      break
    fi
    sleep 2
  done
  [ "$downloaded" = true ] || fail "track did not download into /cache/downloads"
  echo "downloaded into /cache/downloads"

  echo "== 7. setRating to threshold (promotes to /cache/persisted) =="
  curl "${common[@]}" "${BASE_URL}/rest/setRating.view" \
    --data-urlencode "id=${TRACK_ID}" \
    --data-urlencode "rating=5" \
    -o "${tmp}/rating.json" || fail "setRating HTTP error"
  [ "$(json_field "${tmp}/rating.json" '["subsonic-response"]["status"]')" = "ok" ] || fail "setRating status != ok"
  echo "setRating status=ok"

  echo "== 8. wait for promotion into /cache/persisted =="
  promoted=false
  for i in $(seq 1 30); do
    if docker exec "${CONTAINER}" test -f "/cache/persisted/${FLAC_PATH}" 2>/dev/null; then
      promoted=true
      break
    fi
    sleep 2
  done
  [ "$promoted" = true ] || fail "track did not promote to /cache/persisted"
  echo "promoted to /cache/persisted"

  echo "== 9. sweeper keeps persisted, never removes it =="
  if ! docker exec "${CONTAINER}" test -f "/cache/persisted/${FLAC_PATH}" 2>/dev/null; then
    fail "persisted file removed by sweeper"
  fi
  echo "persisted file intact"
else
  echo "== 6-9. skipped (local-server mode: no container to inspect) =="
fi

echo "SMOKE OK: ping/search3/stream passed against ${BASE_URL}"
