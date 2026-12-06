#!/bin/bash
# The hosted version in its container, as CI checks it: start the image with PUBLIC_MODE=1
# (read-only root, as deployed), time `docker start` to /healthz answering 200, then run
# the stand-in from question to report through the API, with the session's cookie. The stand-in answers only its
# sample question (demo.SAMPLE_QUESTION), so that is the question asked here; another gets a 400.
#   .github/public-smoke.sh IMAGE [PORT]
set -euo pipefail
image="$1"
port="${2:-8001}"
base="http://127.0.0.1:$port"
jar="$(mktemp)"
name="dr-public-smoke"

docker rm -f "$name" >/dev/null 2>&1 || true
docker create --name "$name" -p "127.0.0.1:$port:8000" -e PUBLIC_MODE=1 \
  --read-only --tmpfs /tmp --memory 600m "$image" >/dev/null
start=$(date +%s.%N)
docker start "$name" >/dev/null
for _ in $(seq 1 600); do curl -sf -o /dev/null "$base/healthz" && break; sleep 0.1; done
end=$(date +%s.%N)
echo "cold start, docker start to /healthz 200: $(python3 -c "print(round($end - $start, 2))") s ($(uname -m))"
curl -fsS "$base/healthz" | tee /dev/stderr | grep -q '"mode":"public"'
echo

status() { curl -fsS -b "$jar" "$base/api/runs/$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])'; }
wait_for() {
  for _ in $(seq 1 300); do
    s=$(status "$1"); [[ " $2 " == *" $s "* ]] && { echo "$s"; return 0; }; sleep 0.2
  done
  echo "stuck at $s" >&2; return 1
}

run=$(curl -fsS -c "$jar" -b "$jar" -X POST "$base/api/runs" -H 'Content-Type: application/json' \
  -d '{"question": "Are the nesting birds of the northern lake declining, and has the new marina harmed them?", "standin": true}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
wait_for "$run" "awaiting_plan"
plan=$(curl -fsS -b "$jar" "$base/api/runs/$run" | python3 -c 'import json,sys; print(json.dumps({"plan": json.load(sys.stdin)["plan"]}))')
curl -fsS -b "$jar" -X POST "$base/api/runs/$run/plan" -H 'Content-Type: application/json' -d "$plan" >/dev/null
test "$(wait_for "$run" "done failed stopped")" = done
curl -fsS -b "$jar" "$base/runs/$run/report.md" | grep -q "Made with the demo"
curl -fsS -b "$jar" "$base/runs/$run" | grep -q "Stand-in: scripted models on an invented sample"
test "$(curl -s -o /dev/null -w '%{http_code}' "$base/runs/$run")" = 404  # not from another session
echo "stand-in run $run: done, report served, not visible to another session"
docker stats --no-stream --format 'memory after the run: {{.MemUsage}}' "$name"
docker rm -f "$name" >/dev/null
rm -f "$jar"
