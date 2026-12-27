#!/usr/bin/env bash
# Run on the Docker host; only selected public metadata leaves this script.
set -euo pipefail
cd /opt/archivebox.status
# shellcheck source=/dev/null
source .env
# Sourced assignments are otherwise invisible to the Node collectors.
export GH_TOKEN
mkdir -p public data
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

# The two public nodes have independent updaters. Their private readiness
# endpoints check both ArchiveBox and its tunnel, but only the public response
# identifies which revision actually served the request. Never infer either
# revision from the registry or from the local standby container.
nodes=$(jq -n --arg deployed "$deployed" --arg version "$version" --arg health "$health" --argjson now "$now" \
    '{lime:{},lemon:{},cabbage:{deployed:$deployed,version:$version,health:$health,observed_at:$now}}')
for host in lime lemon; do
    state=unknown
    if code=$(curl -sS --max-time 3 -o /dev/null -w '%{http_code}' "http://$host:5799/health/"); then
        if [[ $code == 200 ]]; then state=healthy; else state=unhealthy; fi
    fi
    # Load balancing may miss a node in one collection. Keep its timestamp so
    # the page can distinguish a recent observation from stale information.
    previous='{}'
    if [[ -f public/deployment.json ]]; then
        previous=$(jq -c --arg host "$host" '.nodes[$host] // {}' public/deployment.json)
    fi
    nodes=$(jq --arg host "$host" --arg state "$state" --argjson prev "$previous" '.[$host]=$prev+{health:$state}' <<< "$nodes")
done
headers=$(mktemp)
trap 'rm -f "$headers"' EXIT
for attempt in {1..6}; do
    page=$(curl -fsS --compressed --max-time 4 -D "$headers" https://web.archivebox.io/public/) || break
    host=$(awk 'tolower($1)=="x-archivebox-node:" {gsub(/\r/,"",$2); print $2}' "$headers")
    [[ $host == lime || $host == lemon ]] || continue
    sha=$(sed -nE 's|.*github.com/ArchiveBox/ArchiveBox/commit/([0-9a-f]{40})".*|\1|p' <<< "$page" | head -1)
    release=$(sed -nE 's|.*github.com/ArchiveBox/ArchiveBox/releases/tag/v([0-9.rc]+)".*|\1|p' <<< "$page" | head -1)
    [[ $sha =~ ^[0-9a-f]{40}$ && -n $release ]] || continue
    nodes=$(jq --arg host "$host" --arg sha "$sha" --arg release "$release" --argjson now "$now" \
        '.[$host]+={deployed:$sha,version:$release,observed_at:$now}' <<< "$nodes")
    if jq -e --argjson now "$now" '.lime.observed_at==$now and .lemon.observed_at==$now' <<< "$nodes" >/dev/null; then break; fi
done

# Brussel runs maintenance and storage workers without a web server. The
# runner updates its own row, even when idle. Other nodes enqueue refreshes
# for it while it is offline, so those writes cannot establish liveness.
# Keep the worker visible if either monitoring source is unavailable.
worker='{}'
if sample=$(timeout 6 docker exec -i -e PGOPTIONS='-c statement_timeout=2000 -c default_transaction_read_only=on' \
    archivebox-postgres-postgres-1 psql -XAt -v ON_ERROR_STOP=1 -U postgres -d archivebox <<'SQL'
SELECT json_build_object(
    'version', m.stats->>'archivebox_version',
    'observed_at', extract(epoch FROM runner.modified_at)::bigint,
    'queued', (SELECT count(*) FROM public.machine_process
               WHERE machine_id=m.id AND status='queued' AND worker_type='storage-refresh')
)
FROM public.machine_machine m
LEFT JOIN public.machine_process runner ON runner.machine_id=m.id
    AND runner.process_type='orchestrator' AND runner.worker_type='worker_runner' AND runner.status='running'
WHERE m.hostname='brussel' AND m.stats->>'node'='brussel'
ORDER BY runner.modified_at DESC NULLS LAST LIMIT 1;
SQL
) && [[ -n $sample ]]; then
    worker=$sample
fi
online=$(timeout 4 tailscale status --json | jq -r 'select(.Self.Online) | .Peer[] | select(.HostName=="brussel") | .Online') || online=''
nodes=$(jq --argjson worker "$worker" --arg online "$online" --argjson now "$now" '
    .brussel = ($worker + {health:
        (if $online == "false" then "offline"
         elif $worker.observed_at == null then "unknown"
         elif $now - $worker.observed_at > 180 then "unhealthy"
         else "healthy" end)})' <<< "$nodes")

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
jq -n --argjson now "$now" --arg deployed "$deployed" --arg version "$version" --arg image "$image" --arg image_ref "$image_ref" \
  --arg health "$health" --arg started_at "$started_at" --argjson health_interval "$health_interval" \
  --argjson nodes "$nodes" --argjson total "$total" --argjson available "$available" --argjson branches "$branches" --slurpfile builds <(printf '%s\n' "$builds") \
  --slurpfile repo_ci <(printf '%s\n' "$repos") \
  '{updated_at:$now,host:"cabbage",nodes:$nodes,deployed:$deployed,version:$version,image:$image,image_ref:$image_ref,health:$health,started_at:$started_at,health_interval:$health_interval,branches:$branches,builds:$builds[0],
    repos:[($repo_ci[0].repos // [])[] | del(.history, .job_history)],
    disk:{path:"/",total_bytes:$total,available_bytes:$available,
          available_gib:(($available/1073741824*10|floor)/10),free_percent:(($available/$total*1000|floor)/10),
          free_percent_above_10:($available*10>$total)}}' > public/deployment.json.tmp
chmod 644 public/deployment.json.tmp
mv public/deployment.json.tmp public/deployment.json
# A missed heartbeat is marked failed by Gatus after three minutes.
printf 'header = "Authorization: Bearer %s"\n' "$COLLECTOR_TOKEN" |
    curl --config - -fsS --max-time 15 -X POST \
    'http://127.0.0.1:18081/api/v1/endpoints/cabbage_deployment-collector/external?success=true' >/dev/null
