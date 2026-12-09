#!/usr/bin/env bash
# Container smoke: real Subsonic HTTP endpoints against a running container (item 32).
#
# Expects subshim already listening on BASE_URL and credentials ACCEPTED by it.
# Checks: ping -> getIndexes -> search3 -> stream (HTTP 200 + non-empty body).
# Dumps container logs and exits non-zero on failure.
#
# Env: BASE_URL (default http://localhost:18080), U/P (credentials), CONTAINER (log name).

set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:18080}"
U="${U:-admin}"
P="${P:-smokepass}"
CONTAINER="${CONTAINER:-subshim-ci}"

common=(--get --silent --show-error --fail-with-body
  --data-urlencode "u=${U}" --data-urlencode "p=${P}"
  --data-urlencode "v=1.16.1" --data-urlencode "c=ci-smoke" --data-urlencode "f=json")

fail() {
  echo "SMOKE FAIL: $*" >&2
  if command -v docker >/dev/null 2>&1; then
    echo "--- docker logs ${CONTAINER} ---" >&2
    docker logs "${CONTAINER}" >&2 || true
  fi
  exit 1
}

json_field() {
  # json_field <file> <python-expression over `d`>
  python -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8"))["subsonic-response"]; print(eval(sys.argv[2]))' "$1" "$2"
}

tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

echo "== 1. ping =="
curl "${common[@]}" "${BASE_URL}/rest/ping.view" -o "${tmp}/ping.json" || fail "ping HTTP error"
curl "${common[@]}" "${BASE_URL}/rest/ping.view" -o /dev/null -w "ping http_status=%{http_code}\n"
[ "$(json_field "${tmp}/ping.json" 'd["status"]')" = "ok" ] || fail "ping status != ok"
echo "ping status=ok"

echo "== 2. getIndexes =="
curl "${common[@]}" "${BASE_URL}/rest/getIndexes.view" -o "${tmp}/indexes.json" || fail "getIndexes HTTP error"
python -c 'import json,sys; print(open(sys.argv[1]).read()[:300])' "${tmp}/indexes.json" >&2
[ "$(json_field "${tmp}/indexes.json" 'isinstance(d["indexes"]["index"], list)')" = "True" ] \
  || fail "getIndexes: indexes.index missing"
echo "getIndexes indexes.index OK"

echo "== 3. search3?query=Fake =="
curl "${common[@]}" --data-urlencode "query=Fake" \
  "${BASE_URL}/rest/search3.view" -o "${tmp}/search3.json" || fail "search3 HTTP error"
songs="$(json_field "${tmp}/search3.json" 'len(d["searchResult3"].get("song", []))')"
echo "search3 songs=${songs}"
[ "${songs}" -ge 1 ] || fail "search3 returned no songs (fixture not visible to provider?)"
track_id="$(json_field "${tmp}/search3.json" 'd["searchResult3"]["song"][0]["id"]')"
echo "track id=${track_id}"

echo "== 4. stream?id=${track_id} =="
status="$(curl "${common[@]}" --data-urlencode "id=${track_id}" --output "${tmp}/stream.bin" \
  --write-out '%{http_code}' "${BASE_URL}/rest/stream.view")" || fail "stream HTTP error"
size="$(wc -c < "${tmp}/stream.bin" | tr -d ' ')"
echo "stream http_status=${status} bytes=${size}"
[ "${status}" = "200" ] || fail "stream HTTP status ${status} != 200"
[ "${size}" -gt 0 ] || fail "stream body empty"

echo "SMOKE OK: ping/search3/stream passed against ${BASE_URL}"
