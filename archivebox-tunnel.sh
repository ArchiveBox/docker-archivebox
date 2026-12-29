#!/bin/sh
set -eu

# All replicas must join the same tunnel. Creating a new named tunnel on
# failover would change DNS and strand clients when the primaries return.
: "${TUNNEL_ID:?Set TUNNEL_ID in .env}"
connect() {
    # Only the account PEM is mounted. Pass the connector token through stdin
    # so it never appears in Compose, process arguments, or a credentials file.
    token=$(cloudflared tunnel --origincert /etc/cloudflared/cert.pem token "$TUNNEL_ID")
    exec cloudflared tunnel --no-autoupdate --protocol http2 --metrics "$metrics" \
        --url "$origin" run --token-file /dev/stdin <<EOF
$token
EOF
}

if [ "$1" = primary ]; then
    metrics=0.0.0.0:20241
    origin=http://archivebox:5797
    connect
fi

: "${TUNNEL_PRIMARY_URLS:?Set the private primary health URLs in .env}"
: "${TUNNEL_PUBLIC_URL:?Set the public ArchiveBox URL in .env}"
metrics=127.0.0.1:20241
origin="http://127.0.0.1:$ARCHIVEBOX_PORT"
probe() {
    body=$(curl -fsS --noproxy '*' --max-time 3 "$@" 2>/dev/null) && [ "$body" = OK ]
}

# Count consecutive observations using uptime. Missed checks during suspend or
# a reboot must never count towards the 60-second takeover or recovery window.
down=0 up=0 last=0 pid='' previous=''
stop_tunnel() {
    if [ -n "$pid" ]; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" || true
        pid=
    fi
}
trap 'stop_tunnel; exit 0' TERM INT
while :; do
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" || true
        pid=
    fi
    healthy=0 total=0
    for url in $TUNNEL_PRIMARY_URLS; do
        total=$((total + 1))
        if probe "$url/health/"; then healthy=$((healthy + 1)); fi
    done
    [ "$total" -gt 0 ] || exit 1

    # A tailnet interruption alone must not divert traffic. After takeover,
    # a public check could reach this node and falsely signal recovery.
    public=0
    if [ "$healthy" = 0 ] && [ -z "$pid" ] && probe "$TUNNEL_PUBLIC_URL/health/"; then
        public=1
    fi
    read -r uptime _ < /proc/uptime
    now=${uptime%.*}
    if [ $((now - last)) -gt 25 ]; then down=0 up=0; fi
    last=$now
    if [ "$healthy:$public" != "$previous" ]; then
        echo "$healthy/$total primaries ready, public fallback check=$public"
        previous=$healthy:$public
    fi
    if [ "$healthy" = 0 ] && [ "$public" = 0 ]; then
        [ "$down" != 0 ] || down=$now
    else
        down=0
    fi
    if [ "$healthy" = "$total" ]; then
        [ "$up" != 0 ] || up=$now
    else
        up=0
    fi
    if [ -z "$pid" ] && [ "$down" != 0 ] && [ $((now - down)) -ge 60 ] &&
        probe -H "Host: $ARCHIVEBOX_ADMIN_HOST" "$origin/ready/"; then
        echo "Starting fallback tunnel"
        connect &
        pid=$!
    elif [ -n "$pid" ] && [ "$up" != 0 ] && [ $((now - up)) -ge 60 ]; then
        echo "All primaries recovered, stopping fallback tunnel"
        stop_tunnel
    fi
    sleep 15
done
