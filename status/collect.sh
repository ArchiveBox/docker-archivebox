#!/usr/bin/env bash
# Run on the Docker host; only selected public metadata leaves this script.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=/dev/null
source .env
# Match the machine IDs in response headers and the existing Gatus heartbeat.
export NODE1=${NODE1:-node1} NODE2=${NODE2:-node2} NODE3=${NODE3:-node3} NODE4=${NODE4:-node4}
# Sourced assignments are otherwise invisible to the Node collectors.
export GH_TOKEN
# Keep the collector credentials and cache outside the directory nginx serves.
public=../hub/data/public/gatus
mkdir -p "$public" data
now=$(date +%s)
container=archivebox-node-archivebox-1
deployed=$(docker inspect "$container" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
[[ "$deployed" =~ ^[0-9a-f]{40}$ ]]
version=$(docker inspect "$container" --format '{{index .Config.Labels "org.opencontainers.image.version"}}')
# JSON retains nanoseconds; Go template formatting renders durations as '30s'.
read -r health started_at health_interval < <(docker inspect "$container" | jq -r '.[0] | [(.State.Health.Status // .State.Status), .State.StartedAt, ((.Config.Healthcheck.Interval // 0) / 1000000000)] | @tsv')
read -r image image_ref < <(docker inspect "$container" --format '{{.Image}} {{.Config.Image}}')
read -r total available < <(df -B1 --output=size,avail / | tail -1)
github=https://api.github.com/repos/ArchiveBox/ArchiveBox
builds_interval=600
repos_interval=180
github_curl_config=''
if [[ -n ${GH_TOKEN:-} ]]; then
    builds_interval=60
    repos_interval=60
    # Keep the credential out of curl's process arguments and collector output.
    printf -v github_curl_config 'header = "Authorization: Bearer %s"\n' "$GH_TOKEN"
fi

builds='{}'
if [[ -f data/builds.json ]]; then builds=$(cat data/builds.json); fi
builds_cached=$(jq -r '.collected_at // .checked_at // 0' <<< "$builds")
if (( now - builds_cached >= builds_interval )); then
    (
        node collect-builds.mjs > data/builds.json.tmp
        mv data/builds.json.tmp data/builds.json
    ) &
    builds_pid=$!
fi

# Anonymous reads rotate across the hour; authenticated reads refresh every repo.
repos='{}'
if [[ -f data/repos.json ]]; then repos=$(cat data/repos.json); fi
repos_cached=$(jq -r '.collected_at // 0' <<< "$repos")
if (( now - repos_cached >= repos_interval )); then
    (
        node collect-repos.mjs > data/repos.json.tmp
        mv data/repos.json.tmp data/repos.json
    ) &
    repos_pid=$!
fi

# Public requests can land on the same replica repeatedly. Preserve the last
# observation for the dashboard's three-minute freshness window.
previous='{}'
if [[ -f "$public"/deployment.json ]]; then
    previous=$(jq -c '.nodes // {}' "$public"/deployment.json)
fi
nodes=$(jq -n --arg deployed "$deployed" --arg version "$version" --arg health "$health" --argjson now "$now" --argjson prev "$previous" '
    def observed: (. // {}) | if $now - (.observed_at // 0) > 180 then .health="unknown" else . end;
    {($ENV.NODE1):($prev[$ENV.NODE1]|observed),($ENV.NODE2):($prev[$ENV.NODE2]|observed),($ENV.NODE3):{deployed:$deployed,version:$version,health:$health,observed_at:$now}}')
headers=$(mktemp)
trap 'rm -f "$headers"' EXIT
# Read the version from the web UI so a proxy error or a response from
# another machine cannot report a successful deployment.
observe_web_node() {
    local page host sha release
    page=$(curl -fsS --compressed --max-time 4 -D "$headers" "$1/public/") || return 1
    host=$(awk 'tolower($1)=="x-archivebox-node:" {gsub(/\r/,"",$2); print $2}' "$headers")
    [[ $host == "$2" || ( -n ${3:-} && $host == "$3" ) ]] || return 1
    sha=$(sed -nE 's|.*github.com/ArchiveBox/ArchiveBox/commit/([0-9a-f]{40})".*|\1|p' <<< "$page" | head -1)
    release=$(sed -nE 's|.*github.com/ArchiveBox/ArchiveBox/releases/tag/v([0-9.rc]+)".*|\1|p' <<< "$page" | head -1)
    [[ $sha =~ ^[0-9a-f]{40}$ && -n $release ]] || return 1
    nodes=$(jq --arg host "$host" --arg sha "$sha" --arg release "$release" --argjson now "$now" \
        '.[$host]+={deployed:$sha,version:$release,health:"healthy",observed_at:$now}' <<< "$nodes")
}
for _ in {1..6}; do
    observe_web_node https://web.archivebox.io "$NODE1" "$NODE2" || continue
    if jq -e --argjson now "$now" '.[$ENV.NODE1].observed_at==$now and .[$ENV.NODE2].observed_at==$now' <<< "$nodes" >/dev/null; then break; fi
done

# Node 4 serves a separate hostname. A web-only server has no runner heartbeat.
state=unhealthy
if [[ $(curl -fsS --max-time 5 https://digestbox.io/ready/) == OK ]] && observe_web_node https://digestbox.io "$NODE4"; then
    state=healthy
fi
nodes=$(jq --arg state "$state" '.[$ENV.NODE4].health=$state' <<< "$nodes")

branches='{}'
if [[ -f data/branches.json ]]; then branches=$(cat data/branches.json); fi
cached=$(jq -r '.checked_at // 0' <<< "$branches")
cached_commit=$(jq -r '.deployed // ""' <<< "$branches")
if (( now - cached >= 600 )) || [[ "$cached_commit" != "$deployed" ]]; then
    branches=$(jq -n --arg deployed "$deployed" --argjson now "$now" '{deployed:$deployed,checked_at:$now}')
    for branch in dev main; do
        # Resolve the head first, then compare exact immutable commits.
        if head_json=$(printf '%s' "$github_curl_config" | curl --config - -fsS --max-time 20 "$github/commits/$branch") &&
           head=$(jq -er '.sha | select(test("^[0-9a-f]{40}$"))' <<< "$head_json") &&
           comparison=$(printf '%s' "$github_curl_config" | curl --config - -fsS --max-time 20 "$github/compare/$deployed...$head"); then
            item=$(jq --arg head "$head" '{head:$head,status:.status,behind:.ahead_by,ahead:.behind_by}' <<< "$comparison")
        else
            item='{"error":"GitHub lookup unavailable; comparison unknown"}'
        fi
        branches=$(jq --arg branch "$branch" --argjson item "$item" '.[$branch]=$item' <<< "$branches")
    done
    printf '%s\n' "$branches" > data/branches.json.tmp
    mv data/branches.json.tmp data/branches.json
fi
if [[ -n ${builds_pid:-} ]] && wait "$builds_pid"; then
    builds=$(cat data/builds.json)
fi
if [[ -n ${repos_pid:-} ]] && wait "$repos_pid"; then
    repos=$(cat data/repos.json)
fi

# Follow the writer with the app's own credentials. Count every database
# sharing its connection limit, excluding the collector's temporary session.
# A saturated server may reject the probe. Never reuse a previous low reading.
connections=$(timeout 10 docker exec -i "$container" uv run --offline --no-project python - <<'PY'
import json, os, psycopg

params = {key: os.environ["ARCHIVEBOX_DATABASE_" + key.upper()] for key in ("host", "port", "user", "password")}
with psycopg.connect(**params, dbname=os.environ["ARCHIVEBOX_DATABASE_NAME"],
                     target_session_attrs="read-write", connect_timeout=2, autocommit=True) as db:
    used, limit = db.execute("SELECT sum(numbackends)::int - 1, current_setting('max_connections')::int FROM pg_stat_database").fetchone()
    print(json.dumps(dict(used=used, limit=limit, percent=used * 100 // limit)))
PY
) || connections=null
# Patroni exposes replay lag without granting the app access to other sessions.
# Only reuse names already published on the dashboard. Omit addresses and URLs.
replicas=$(docker exec archivebox-node-postgres-1 curl -fsS --max-time 5 \
    --cert /tls/node.crt --key /tls/node.key --cacert /tls/ca.crt https://127.0.0.1:8008/cluster |
    jq -ce --argjson nodes "$nodes" '[.members[] | select(.role == "replica") |
      {name: (.name | select(in($nodes)) // "Replica"),
       lag_bytes: (if .state == "streaming" then .replay_lag else null end)}]') || replicas=null
jq -n --argjson now "$now" --arg deployed "$deployed" --arg version "$version" --arg image "$image" --arg image_ref "$image_ref" \
  --argjson connections "$connections" --argjson replicas "$replicas" \
  --arg health "$health" --arg started_at "$started_at" --argjson health_interval "$health_interval" \
  --argjson nodes "$nodes" --argjson total "$total" --argjson available "$available" --argjson branches "$branches" --slurpfile builds <(printf '%s\n' "$builds") \
  --slurpfile repo_ci <(printf '%s\n' "$repos") \
  '{updated_at:$now,host:$ENV.NODE3,nodes:$nodes,deployed:$deployed,version:$version,image:$image,image_ref:$image_ref,health:$health,started_at:$started_at,health_interval:$health_interval,branches:$branches,builds:$builds[0],
    postgres:{connections:$connections,replicas:$replicas,
      max_lag_bytes:(if ($replicas|length)>0 and all($replicas[]; .lag_bytes|type=="number")
                     then [$replicas[].lag_bytes]|max else null end)},
    repos:[($repo_ci[0].repos // [])[] | del(.history, .job_history)],
    disk:{path:"/",total_bytes:$total,available_bytes:$available,
          available_gib:(($available/1073741824*10|floor)/10),free_percent:(($available/$total*1000|floor)/10),
          free_percent_above_10:($available*10>$total)}}' > "$public"/deployment.json.tmp
chmod 644 "$public"/deployment.json.tmp
mv "$public"/deployment.json.tmp "$public"/deployment.json
# Gatus records HTTP latency, so retain a day of the actual readings separately.
# Keep missing samples null so an unreachable database never looks idle.
touch data/postgres.jsonl
jq -c --slurpfile history data/postgres.jsonl '.updated_at as $now |
    ($history[] | select(.updated_at > $now - 86400 and .updated_at < $now)),
    {updated_at, connections: .postgres.connections, max_lag_bytes: .postgres.max_lag_bytes}' \
    "$public"/deployment.json > data/postgres.jsonl.tmp
mv data/postgres.jsonl.tmp data/postgres.jsonl
node collect-postgres.mjs
# A missed heartbeat is marked failed by Gatus after three minutes.
printf 'header = "Authorization: Bearer %s"\n' "$COLLECTOR_TOKEN" |
    curl --config - -fsS --max-time 15 -X POST \
    "http://127.0.0.1:5780/api/v1/endpoints/${NODE3}_deployment-collector/external?success=true" >/dev/null
