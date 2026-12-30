#!/usr/bin/env bash
# A switchover is voluntary. Leave an unavailable or paused cluster entirely
# to Patroni, including the initial election after two sites reconnect.
set -euo pipefail
api=${1:?Patroni API URL required}
client=(curl -fsS --connect-timeout 3 --cacert /tls/ca.crt --cert /tls/node.crt --key /tls/node.key)

preferred_replica() {
    "${client[@]}" --max-time 5 "$api/cluster" | jq -cer '
        def priority: .tags.failover_priority // 1;
        select(.pause != true and .scheduled_switchover == null)
        | .members
        | (map(select(.role == "leader" and .state == "running")) | select(length == 1) | .[0]) as $leader
        | map(select(.role == "replica" and .state == "streaming"
                     and .tags.nofailover != true and priority > 0 and priority > ($leader | priority)
                     and .timeline != null and .timeline == $leader.timeline and .lag != null))
        | max_by(priority) | select(. != null)
        | {leader: $leader.name, candidate: .name, timeline: .timeline, lag: .lag}'
}

previous=
since=0
while true; do
    if state=$(preferred_replica); then
        # Ignore small movements of the replay position during normal writes.
        # Any gap in observation or change of leader, replica or timeline
        # restarts the full five-minute stabilization period.
        key=$(jq -c 'del(.lag)' <<<"$state")
        if [[ $key != "$previous" ]]; then
            echo "Waiting for stable replication: $key"
            since=$SECONDS
            previous=$key
        elif (( SECONDS - since >= 300 )) && jq -e '.lag == 0' <<<"$state" >/dev/null; then
            # Require the observed leader to still own the lock. Never force
            # a promotion or retry a stale request if the topology changed.
            echo "Requesting Patroni switchover: $key"
            "${client[@]}" --max-time 60 -H 'Content-Type: application/json' \
                --data "$(jq -c '{leader,candidate}' <<<"$state")" "$api/switchover" || echo "Switchover not confirmed" >&2
            previous=
        fi
    else
        previous=
    fi
    sleep 10
done
