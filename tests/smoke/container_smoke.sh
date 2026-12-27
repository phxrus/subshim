#!/usr/bin/env bash
# Container smoke: real Subsonic HTTP endpoints against a running container (item 32).
#
# Expects subshim already listening on BASE_URL and credentials ACCEPTED by it.
# Checks:
#   ping -> getIndexes -> search3 -> stream (HTTP 200 + non-empty body)   [item 32]
#   star -> star returns ok, background download lands in /cache/downloads    [item 88]
#           (or is promoted to /cache/persisted when the star is applied
#           after the download landed) [item 147]
#   setRating -> rating hits threshold, file promotes to /cache/persisted [item 88]
#
# Env: BASE_URL (default http://localhost:18080), U/P (credentials), CONTAINER (log name),
# CONTAINER_MODE (true when running against a real container, false in local-server mode).
set -u

BASE_URL="${BASE_URL:-http://localhost:18080}"
U="${U:-admin}"
P="${P:-smokepass}"
CONTAINER="${CONTAINER:-subshim-ci}"
CONTAINER_MODE="${CONTAINER_MODE:-false}"
# Host bind dirs mounted into the container at /cache/downloads and
# /cache/persisted (option b). Assertion checks files on-host too.
HOST_DOWNLOADS_DIR="${HOST_DOWNLOADS_DIR:-build/downloads}"
HOST_PERSISTED_DIR="${HOST_PERSISTED_DIR:-build/persisted}"

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

common=(
  --get --silent --show-error
  --data-urlencode "u=${U}" --data-urlencode "p=${P}"
  --data-urlencode "v=1.16.1" --data-urlencode "c=ci-smoke" --data-urlencode "f=json"
)
fail() { echo "SMOKE FAIL: $*" >&2; exit 1; }

# --- 1. ping ---
echo "== 1. ping =="
curl "${common[@]}" "${BASE_URL}/rest/ping.view" || fail "ping HTTP error"

# --- 2. getIndexes ---
echo "== 2. getIndexes =="
curl "${common[@]}" "${BASE_URL}/rest/getIndexes.view" -o "${tmp}/index.json" || fail "getIndexes HTTP error"
[ "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['subsonic-response']['status'])" "${tmp}/index.json")" = "ok" ] || fail "getIndexes status != ok"
echo "getIndexes status=ok"

# --- 3. search3 ---
echo "== 3. search3 =="
curl "${common[@]}" "${BASE_URL}/rest/search3.view" \
  --data-urlencode "query=Fake Song" -o "${tmp}/search.json" || fail "search3 HTTP error"
[ "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['subsonic-response']['status'])" "${tmp}/search.json")" = "ok" ] || fail "search3 status != ok"
echo "search3 status=ok"

TRACK_ID="fake:track-1"
FLAC_PATH="Fake Artist/Fake Song.mp3"
# Container mode uses the local provider, whose track ids are
# local:<relative path of the fixture file> — i.e.
# local:Fake Artist/Fake Album/01 - Fake Song.flac. download_track renders
# {artist}/{title} + .mp3 → Fake Artist/Fake Song.mp3, which is what FLAC_PATH
# checks. All API calls (star, setRating) must use the real track id.
# Local-server (pytest) mode uses the fake provider, whose track id is
# fake:track-1.
if [ "${CONTAINER_MODE}" = true ]; then
    TRACK_ID="local:Fake Artist/Fake Album/01 - Fake Song.flac"
fi

echo "search3: TRACK_ID=${TRACK_ID}"

# --- 4. stream ---
echo "== 4. stream =="
status="$(curl "${common[@]}" -o "${tmp}/stream.bin" -w "%{http_code}" \
  --data-urlencode "id=${TRACK_ID}" \
  "${BASE_URL}/rest/stream.view")"
size="$(wc -c < "${tmp}/stream.bin" | tr -d ' ')"
echo "stream http_status=${status} bytes=${size}"
[ "${status}" = "200" ] || fail "stream HTTP status ${status} != 200"
[ "${size}" -gt 0 ] || fail "stream body empty"

# --- 5. star ---
echo "== 5. star =="
curl "${common[@]}" "${BASE_URL}/rest/star.view" \
  --data-urlencode "id=${TRACK_ID}" -o "${tmp}/star.json" || fail "star HTTP error"
[ "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['subsonic-response']['status'])" "${tmp}/star.json")" = "ok" ] || fail "star status != ok"
echo "star status=ok"

# --- 6. wait for background download to land (/cache/downloads or persisted) ---
echo "== 6. wait for download (container mode only) =="
if [ "${CONTAINER_MODE}" = true ]; then
  landed=""
  promoted_by_star=false
  for i in $(seq 1 30); do
    if docker exec "${CONTAINER}" test -f "/cache/downloads/${FLAC_PATH}"; then
      landed="/cache/downloads/${FLAC_PATH}"
      break
    fi
    if docker exec "${CONTAINER}" test -f "/cache/persisted/${FLAC_PATH}"; then
      landed="/cache/persisted/${FLAC_PATH}"
      promoted_by_star=true
      break
    fi
    sleep 2
  done
  if [ -z "${landed}" ]; then
    fail "download did not land in /cache/downloads/${FLAC_PATH} or /cache/persisted/${FLAC_PATH}"
  fi
  echo "download landed: ${landed}"
  if [ "${promoted_by_star}" = true ]; then
    echo "star promoted the cached download to persisted_dir"
    host_dir="${HOST_PERSISTED_DIR}"
  else
    host_dir="${HOST_DOWNLOADS_DIR}"
  fi
  # Assert on-host via bind mount (option b).
  [ -f "${host_dir}/${FLAC_PATH}" ] || fail "download not on host at ${host_dir}/${FLAC_PATH}"
  echo "download on host: ${host_dir}/${FLAC_PATH}"
  # Give the background download task time to finish writing the storage
  # record (done after tagging, post file-write). Without this, setRating
  # → promote_if_needed runs before the record exists and promotion never fires.
  sleep 3
else
  echo "skipping (local-server mode)"
fi

# --- 7. setRating ---
echo "== 7. setRating =="
curl "${common[@]}" "${BASE_URL}/rest/setRating.view" \
  --data-urlencode "id=${TRACK_ID}" --data-urlencode "rating=5" \
  -o "${tmp}/rating.json" || fail "setRating HTTP error"
[ "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['subsonic-response']['status'])" "${tmp}/rating.json")" = "ok" ] || fail "setRating status != ok"
echo "setRating status=ok"

# --- 8. wait for promotion to /cache/persisted ---
echo "== 8. wait for promotion (container mode only) =="
if [ "${CONTAINER_MODE}" = true ]; then
  promoted=false
  for i in $(seq 1 30); do
    if docker exec "${CONTAINER}" test -f "/cache/persisted/${FLAC_PATH}"; then
      promoted=true
      break
    fi
    sleep 2
  done
  [ "${promoted}" = true ] || fail "promotion did not land in /cache/persisted/${FLAC_PATH}"
  echo "promoted: /cache/persisted/${FLAC_PATH}"
  # Assert on-host via bind mount (option b).
  [ -f "${HOST_PERSISTED_DIR}/${FLAC_PATH}" ] || fail "promotion not on host at ${HOST_PERSISTED_DIR}/${FLAC_PATH}"
  echo "promotion on host: ${HOST_PERSISTED_DIR}/${FLAC_PATH}"
  # State volume /data must contain only SQLite state, never media.
  if ! stray="$(docker exec "${CONTAINER}" find /data -type f ! -name 'library.db*')"; then
    fail "could not inspect /data in container"
  fi
  [ -z "${stray}" ] || fail "/data contains non-state files: ${stray}"
  echo "/data contains only library.db state"
else
  echo "skipping (local-server mode)"
fi

echo "SMOKE OK: ping/search3/stream/star/download/promote passed against ${BASE_URL}"
