# ArchiveBox Docker deployments

Run [ArchiveBox](https://github.com/ArchiveBox/ArchiveBox) on one server or deploy a cluster with shared Hub services. The image includes the web server, crawl orchestrator, Sonic, and extraction dependencies. One server container manages each collection, including scheduled crawls and jobs submitted through the UI/API.

- [Docker Compose](docker-compose.yml) — recommended single-host deployment
- [Production Setup](https://github.com/ArchiveBox/ArchiveBox/wiki/Production-Setup) — [docker-compose.cluster.yml](docker-compose.cluster.yml) with HTTPS, Chat Bot, remote storage, automatic updates, and disk space monitoring
- [ArchiveBox Hub](#archivebox-hub) — [docker-compose.hub.yml](docker-compose.hub.yml) for services shared by multiple ArchiveBox servers
- [Kubernetes](archivebox.yml) — single-replica example
- [Image Dockerfile](https://github.com/ArchiveBox/ArchiveBox/blob/main/Dockerfile) and [upstream Compose](https://github.com/ArchiveBox/ArchiveBox/blob/main/docker-compose.yml)
- [Docker documentation](https://github.com/ArchiveBox/ArchiveBox/wiki/Docker), [configuration](https://github.com/ArchiveBox/ArchiveBox/wiki/Configuration), and [releases](https://github.com/ArchiveBox/ArchiveBox/releases)

For a production deployment, [clone this repository](#initial-setup), copy [.env.example](.env.example) to `.env`, and set `COMPOSE_PROFILES`. Run `docker compose up -d --build --wait` from the repository root.

| Profiles | Services |
| --- | --- |
| `archivebox`, `web`, `watchtower` | Run ArchiveBox with workers, run just the web UI and API, or enable automatic updates. Choose one server per collection. |
| `archivebox-argo`, `archivebox-argo-standby` | ArchiveBox and its Cloudflare connector, always connected or on standby. Add `watchtower` for automatic updates. |
| `archivebox-server` | ArchiveBox, the shared Cloudflare tunnel, and automatic updates |
| `archivebox-server-standby` | ArchiveBox and automatic updates, with the tunnel active during an outage |
| `web-only` | Web UI, API, and automatic updates. Add `caddy` for HTTPS. |
| `postgres` | [PostgreSQL with Patroni](docker-compose.postgres.yml) and [etcd](docker-compose.etcd.yml). Select `patroni` or `etcd` to run either separately. |
| `postgresql-standby` | Return PostgreSQL leadership to the preferred node. Enable on one host. |
| `chatbot` or `chatbot-public` | Chat Bot alone or with its public tunnel |
| `hub` | All installed Hub plugins. Append names such as `hub,gatus,favicon` to run a subset. |
| `hub,tlsnotary-public` | TLSNotary gateway, private verifier, signing key and the plugin's public tunnel. Use `hub,tlsnotary` for the verifier without the tunnel. |
| `status`, `live` | Add `status` to `hub,gatus` to publish the dashboard. `live` runs ArchiveBox Live with its tunnel, Hub guest updates and Watchtower. |

Choose a row for a fresh installation. Set `COMPOSE_PROFILES` separately on each host. The fourth row includes the optional services we run in production.

| Hosts | Lime | Lemon | Cabbage | Brussel |
| --- | --- | --- | --- | --- |
| 1 | `archivebox,watchtower` | | | |
| 2 | `archivebox-server,postgres` | `archivebox-server` | | |
| 3 | `archivebox-server,postgres` | `archivebox-server,postgres` | `archivebox-server-standby,postgres,postgresql-standby` | |
| 4 | `archivebox-server,postgres,chatbot-public` | `archivebox-server,postgres,hub,tlsnotary-public` | `archivebox-server-standby,postgres,postgresql-standby,hub,peers,gatus,status,live` | `web-only,caddy` |

1. **One host** can use SQLite and local storage. For public access through Cloudflare, replace `archivebox,watchtower` with `archivebox-server` and set up the tunnel below.
2. **On each cluster host**, install [Tailscale](https://tailscale.com/download/linux), run `sudo tailscale up` and set `NODE_IP` to the output of `tailscale ip -4`. Give each host its own `ARCHIVEBOX_MACHINE_ID` and data directory. Use the same PostgreSQL database and shared snapshot storage on every node. Allow clients to reach TCP 15432 on the database hosts. Allow those hosts to reach each other on TCP 2379, 2380, 8008 and 15432.
3. **On database hosts**, set `ETCD_HOSTS`, `ETCD_INITIAL_CLUSTER` and the clients’ `ARCHIVEBOX_DATABASE_HOST` to cover Lime for two hosts, or Lime, Lemon and Cabbage for three or four. Three voters keep [quorum](https://etcd.io/docs/v3.6/faq/) after losing one host. Give each member its own certificate and key in `TLS_DIR`.

   <details>
   <summary>Initialize a new PostgreSQL cluster</summary>

   ```bash
   # Issue one certificate per member on a trusted machine. Keep ca.key offline.
   umask 077
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout ca.key -out ca.crt -days 3650 -subj /CN=ArchiveBox
   # Replace these pairs with ARCHIVEBOX_MACHINE_ID=NODE_IP for each database host.
   for member in lime=100.100.230.102 lemon=100.103.77.18 cabbage=100.66.141.33; do
       name=${member%=*}
       ip=${member#*=}
       mkdir -p "$name/tls"
       cp ca.crt "$name/tls/"
       openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout "$name/tls/node.key" -out "$name/node.csr" -subj "/CN=$name"
       openssl x509 -req -in "$name/node.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 3650 -extfile <(echo "subjectAltName=IP:$ip,IP:127.0.0.1") -out "$name/tls/node.crt"
   done
   ```

   ```bash
   # Copy each member's tls/ directory to that host before starting etcd.
   sudo install -d -m 700 -o 1000 -g 1000 ./postgres
   sudo chown -R 1000:1000 ./tls
   docker compose up -d etcd
   ```

   ```bash
   # Once all voters are up, start PostgreSQL on the preferred leader, then on the replicas.
   docker compose up -d --wait postgres
   docker compose exec postgres patronictl -c /etc/patroni.yml list
   ```

   ```bash
   # Once on the leader. Enter ARCHIVEBOX_DATABASE_PASSWORD at the prompt.
   docker compose exec postgres createuser --pwprompt archivebox
   docker compose exec postgres createdb --owner=archivebox archivebox
   ```

   </details>

4. **For the shared tunnel**, download [cert.pem](https://dash.cloudflare.com/argotunnel) to `./etc/cloudflared/cert.pem` on the setup machine. Use the same [tunnel credential](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/tunnel-permissions/), `TUNNEL_ID` and `TUNNEL_PUBLIC_URL` on every primary and standby.

   <details>
   <summary>Create the tunnel and route wildcard DNS</summary>

   ```bash
   # Once per collection, replace example.org with your BASE_URL hostname.
   domain=example.org
   export TUNNEL_ORIGIN_CERT="$PWD/etc/cloudflared/cert.pem"
   cloudflared tunnel create --credentials-file ./etc/cloudflared/tunnel.json archivebox
   # A wildcard covers admin, web, api and the separate snap-* replay hosts.
   cloudflared tunnel route dns archivebox "$domain"
   cloudflared tunnel route dns archivebox "*.$domain"
   ```

   ```bash
   # On each primary and standby, install the same tunnel.json for cloudflared.
   sudo install -o 65532 -g 65532 -m 600 /path/to/tunnel.json ./etc/cloudflared/tunnel.json
   ```

   </details>

5. **For the optional services**, On Lime, set the [Chat Bot console password](http://127.0.0.1:5798/) with `chatbot` before enabling `chatbot-public`. Give cloudflared (UID 65532) access to `CHATBOT_TUNNEL_DIR/cert.pem` and write access to its directory. Lemon keeps the signing key at `hub/data/tlsnotary/signing.pem` and its tunnel credential at `hub/data/plugins/tlsnotary/hub/cloudflared/credentials.json`. Cabbage uses `GATUS_TUNNEL_CERT` and `ARCHIVEBOX_LIVE_TUNNEL_CERT` for its [Hub tunnels](#hosting-an-archivebox-hub-with-cloudflare). Brussel uses Caddy for public HTTPS. Point its hostname at Brussel and allow inbound TCP 80 and 443.

Check each selection with `docker compose config --services` before starting it. For Caddy and Hub on the same host, set `CADDY_BIND` and `HUB_BIND` to different addresses.

## Quickstart

Requires Docker Engine or Docker Desktop with Docker Compose v2. Images support `linux/amd64` and `linux/arm64` (including Apple Silicon); 32-bit ARM/x86 are unsupported.

```bash
mkdir -p ~/archivebox/data && cd ~/archivebox
curl -fsSL https://raw.githubusercontent.com/ArchiveBox/production-archivebox/main/docker-compose.yml -o docker-compose.yml
docker compose pull
docker compose up -d --wait
```

Open [the admin setup wizard](http://admin.archivebox.localhost:5797/admin/). For a remote server, use its hostname or IP and `/admin/`. The wizard configures the canonical URL and security mode; `BASE_URL` and `SERVER_SECURITY_MODE` can override them. Optional `ADMIN_USERNAME` and `ADMIN_PASSWORD` create an administrator without the interactive wizard.

The image's default command is `archivebox server --init 0.0.0.0:5797`; initialization is automatic. It also supplies the `/health/` healthcheck. Set `ARCHIVEBOX_PORT` in `.env` to change the host port; the container still listens on 5797.

```bash
docker compose exec archivebox archivebox version
docker compose exec archivebox archivebox add --depth=1 'https://example.com'
docker compose exec -T archivebox archivebox add < ~/Downloads/bookmarks.txt
docker compose exec archivebox archivebox status
docker compose logs -f archivebox
```

Use `exec archivebox archivebox ...` with a running server, or `run --rm archivebox ...` for a one-off container. The Compose `tmp` volume shares supervisor sockets between these containers. Only run one server/orchestrator per collection.

Without Compose:

```bash
mkdir -p ~/archivebox/data && cd ~/archivebox
docker run -d --name archivebox --restart unless-stopped \
    --pids-limit 2048 --shm-size 1g --ulimit nofile=8192:8192 \
    -p 5797:5797 -v "$PWD/data:/data" \
    archivebox/archivebox:latest
docker exec -it archivebox archivebox status
```

## Persistent data and configuration

The single `./data:/data` bind mount includes:

| Path | Contents |
| --- | --- |
| `data/index.sqlite3` | Collection database and scheduled crawls |
| `data/ArchiveBox.conf` | Collection configuration |
| `data/archive/` | Saved snapshot files |
| `data/personas/` | Persona configuration, cookies, and browser profiles |
| `data/sonic/` | Local Sonic search index and generated configuration |
| `data/logs/` | Application and worker logs |

The entrypoint uses the collection owner's numeric UID/GID, falling back to 911.
Set `PUID` and `PGID` if the filesystem requires specific IDs.
For remote storage, open [Admin → Machine → Storage setup](https://github.com/ArchiveBox/ArchiveBox/wiki/Setting-Up-Storage) and restart ArchiveBox after saving the connection.

Use the admin Personas UI or `ArchiveBox.conf` for capture configuration.
Environment variables override the collection configuration.

## Scheduling and search

```bash
docker compose exec archivebox archivebox schedule --add --every=day --depth=1 'https://example.com/feed.xml'
docker compose exec archivebox archivebox schedule --show
```

The running server picks up database-backed schedules automatically. There is no separate scheduler container or cron restart step.

Sonic is included and managed inside the main container by default, listening on loopback. No separate Sonic service, published 1491 port, or downloaded `sonic.cfg` is needed. Its current configuration keys are `SEARCH_BACKEND_SONIC_*`; remove old overrides pointing at a `sonic` sidecar. `SEARCH_BACKEND_SONIC_ENABLED` controls the plugin, and `SEARCH_BACKEND_ENGINE` chooses the query backend.

To rebuild indexes from existing saved content:

```bash
docker compose exec archivebox archivebox update --index-only
```

## Optional browser access

Uncomment `novnc` and the matching `depends_on` section in Compose. The image detects `novnc:0.0` and opens the selected persona's browser; `ARCHIVEBOX_VNC_PERSONA` chooses a persona (otherwise `DEFAULT_PERSONA`). Visit [noVNC](http://127.0.0.1:8080/vnc.html) to log into sites or watch captures. The browser profile persists in `data/personas`.

The noVNC port is bound to localhost because it has no authentication. For a remote host, use an SSH tunnel. Without noVNC the browser runs headlessly.

## Upgrading an older deployment

1. Back up the entire collection and your old Compose/config files with ArchiveBox stopped. Keep any separate persona volume until its contents are copied into `data/personas` and verified.
2. Stop the old stack, including its scheduler and Sonic services. Replace the Compose file, retaining your data path, port, and intentional configuration overrides.
3. Remove the old Sonic hostname override (`SEARCH_BACKEND_HOST_NAME=sonic` or `SEARCH_BACKEND_SONIC_HOST_NAME=sonic`) from both environment and saved config. The bundled service uses loopback. Keep the old Sonic index backup; rebuild the current index with `update --index-only` if needed.
4. Pull and start the current image. Check health, login, existing snapshots, and a new capture. Recreate legacy cron schedules using `schedule --add`; inspect `schedule --show` to avoid duplicates.

```bash
docker compose pull
docker compose up -d --wait --remove-orphans
docker compose exec archivebox archivebox version
docker compose exec archivebox archivebox schedule --show
```

Do not use `down -v` during an upgrade. Review [collection upgrade guidance](https://github.com/ArchiveBox/ArchiveBox/wiki/Upgrading-or-Merging-Archives) before upgrading older data; retain a pre-upgrade backup for rollback.

## Image versions and development

Docker Compose defaults to `archivebox/archivebox:latest`, following stable releases. Use `dev` explicitly to test release candidates. Set `ARCHIVEBOX_IMAGE` in `.env` to a compatible published version, `sha-<commit>` tag, or digest to pin deployments. Check the [published tags](https://hub.docker.com/r/archivebox/archivebox/tags); arbitrary branch aliases are not guaranteed. Images are also published to `ghcr.io/archivebox/archivebox`.

The production Dockerfile lives in the main ArchiveBox repository and extends the `abx-dl` runtime image. To customize it, extend the complete image rather than installing only the Python package into a bare Python container:

```dockerfile
FROM archivebox/archivebox:dev
# Add your deployment-specific files/configuration here.
```

To build the server image from its canonical checkout:

```bash
cd ../archivebox
./bin/build_docker.sh dev
```

Image publication is handled by the main repository's release workflow after CI; this repository contains deployment definitions only.

## Kubernetes

[archivebox.yml](archivebox.yml) provides a namespace, PVC, single-replica Deployment with `Recreate`, and a ClusterIP Service. Choose a reliable block-backed storage class and sufficient PVC capacity before applying it. SQLite requires filesystem locking/fsync semantics; do not use an NFS/SMB PVC for all of `/data`. Do not scale replicas against one collection.

```bash
kubectl apply -f archivebox.yml
kubectl -n archivebox rollout status deployment/archivebox
kubectl -n archivebox port-forward service/archivebox 5797:5797
```

Open the admin setup wizard as above. For remote access, configure your own Ingress or change the Service to `LoadBalancer`. The image initializes the collection itself; no init container or scheduler/Sonic sidecar is needed. Kubernetes does not use Docker image healthchecks, so the manifest includes startup and readiness probes and a memory-backed `/dev/shm` for Chromium. This example is not part of ArchiveBox's release acceptance matrix; validate it with your storage class and cluster.

---

<div align="center">

<img src="https://github.com/ArchiveBox/archivebox-proxy/releases/download/v0.1.0/archive.png" width="76" alt="ArchiveBox" />

# ArchiveBox Hub

**Shared services for a fleet of ArchiveBox servers.**

TLSNotary · Favicons · LocalAI · Proxy · Sonic · Gatus · Tailscale · ...

[Get started](#initial-setup) · [Services](#services) · [Tailscale setup](#tailscale) · [Ports & domains](#ingress-and-plugin-discovery)

[![MIT License](https://img.shields.io/badge/license-MIT-92294d)](hub/LICENSE)
[![Docker Compose](https://img.shields.io/badge/deploy-Docker_Compose-2563eb)](docker-compose.hub.yml)
[![abx-plugins](https://img.shields.io/badge/powered_by-abx--plugins-92294d)](https://github.com/ArchiveBox/abx-plugins)

</div>

ArchiveBox users run individual servers that capture and store web pages and provide the UI, API, and CLI for daily use. Some services make more sense to run on a separate server shared by a fleet, for example: the TLSNotary verifier, AI inference, VPN / caching proxy services, centralized search indexes, and others...

ArchiveBox Hub packages these shared components from [abx-plugins](https://github.com/ArchiveBox/abx-plugins) into one deployment. A fleet can use public services where available, or self-host the stack for more privacy and control while each ArchiveBox server keeps its own archives.

[![ArchiveBox Servers A, B, and C connect to one ArchiveBox Hub and its shared plugins.](hub/assets/overview.svg)](hub/assets/overview.svg)

## Initial setup

**Linux · Docker Engine · Compose v2.24+ or v5**

Use `~/archivebox` for a personal installation. For root, shared servers and Docker deployments, use `/opt/archivebox`. Both layouts keep the collection in `data/` and tunnel credentials in `etc/cloudflared/` under the checkout.

```bash
git clone https://github.com/ArchiveBox/production-archivebox /opt/archivebox
cd /opt/archivebox
mkdir -p data etc/cloudflared
cp .env.example .env
# Set COMPOSE_PROFILES and HUB_BASE_URL in .env before starting.
docker compose up -d --build --wait
```

- Set `COMPOSE_PROFILES=hub` to run all installed Hub plugins, or append plugin names to select a subset. For example, `COMPOSE_PROFILES=hub,gatus,favicon` runs the dashboard and favicon service.
- Combine Hub with one ArchiveBox role in the same `.env`. For example, use `COMPOSE_PROFILES=archivebox,hub,gatus` for a local server, or `COMPOSE_PROFILES=archivebox-server,hub,gatus,favicon` for a primary replica. Use `archivebox-server-standby` for a standby or `web-only` for the UI and API.
- Replace `hub.archivebox.io` with the hub's hostname and point DNS at the server.
- Open TCP **80**, **443**, and the enabled service ports; the proxy’s WireGuard listener additionally uses **UDP 5787**.
- Allow at least **4 GiB RAM** for TLSNotary plus the OS; inference models need additional memory and disk.
- First start builds the controller, pulls plugin images, generates signing keys, and obtains HTTPS certificates.
- Use `docker compose up -d` to run in the background; each plugin mounts `hub/data/<plugin>/` at `/data`. The hub prepares these directories for UID/GID `911:911`; Tailscale runs as root to configure its TUN interface and routes.

**Example service summary (all installed plugins are enabled by default):**

```text
[+] Starting ArchiveBox hub server...
    + Nginx gateway listening on https://hub.archivebox.io
    + TLSNotary listening on https://hub.archivebox.io:5781
    + LocalAI listening on https://hub.archivebox.io:5784
    + ArchiveBox Proxy listening on tcp://127.0.0.1:5785
    + ArchiveBox Proxy WireGuard listening on wireguard://hub.archivebox.io:5787
    + Sonic listening on tcp://127.0.0.1:5786
    + Gatus listening on https://hub.archivebox.io:5780
    + Tailscale available at https://login.tailscale.com/admin/machines
    + Favicon listening on https://hub.archivebox.io:5783
    + ...
```

[![Running ArchiveBox Hub homepage and embedded status checks.](hub/assets/screenshots/hub.jpg)](hub/assets/screenshots/hub.jpg)

<sub>Real Docker deployment on `walnut.local`, captured December 3, 2026; plugin deployments are discovered automatically...</sub>

```bash
docker compose exec hub archivebox-hub --version
docker compose exec hub archivebox-hub status
docker compose logs -f hub nginx
# One-off CLI container:
docker compose run --rm --no-deps hub archivebox-hub --version
```

### Configuration

Set hub variables in `/opt/archivebox/.env`, then run `docker compose up -d --force-recreate hub nginx`. Start from [.env.example](.env.example).

#### `HUB_BASE_URL`

- **Required** · HTTP(S) hostname without a path or port, e.g. `https://hub.archivebox.io`; sets the homepage, service URLs, status checks, and certificate hostname.

#### `HUB_PLUGINS_ENABLED`

- **Default:** the plugin names in `COMPOSE_PROFILES`, or all installed plugins when none are listed. Set an explicit comma-separated list to override that selection; see [Services](#services) for names.

#### `HUB_SERVICE_URLS`

- **Default:** `{}` · Set a JSON object such as `{"tlsnotary":"https://tlsnotary.archivebox.io"}` to give a service its own domain while retaining its dedicated port; keys may be plugin or service names.

#### `HUB_TLS`

- **Default:** `letsencrypt` for an HTTPS base URL, `off` for HTTP · Use `off` behind another TLS terminator; nginx then serves plain HTTP internally.

#### `ACME_EMAIL`

- **Default:** `letsencrypt@archivebox.io` · Set another email address in `.env` to receive Let’s Encrypt notices for this hub.

#### `HUB_BIND`

- **Default:** `0.0.0.0` · Set `127.0.0.1` to keep nginx’s published ports on loopback when using Cloudflare Tunnel or another local ingress.

## Services

| Plugin | Endpoint | Selection |
| --- | --- | --- |
| [🔏 `tlsnotary`](#-tlsnotary) | HTTPS `5781` | Default |
| [🧠 `localai`](#-localai) | HTTPS `5784` | Default |
| [⚡ `proxy`](#-proxy) | TCP `5785`; WireGuard UDP `5787` | Default |
| [🔎 `search_backend_sonic`](#-search_backend_sonic) | TCP `5786` | Default |
| [📊 `gatus`](#-gatus) | HTTPS `5780` | Default |
| [🌐 `tailscale`](#tailscale) | Tailnet exit node | Default |
| [🖼️ `favicon`](#favicon) | HTTPS `5783` | Default |
| ... | ... | ... |

## 🔏 `tlsnotary`

[![ArchiveBox captures the website and sends separate attestation requests to the TLSNotary verifier.](hub/assets/tlsnotary.svg)](hub/assets/tlsnotary.svg)

Get signed attestations of page contents from a shared verifier, with a browser UI for inspecting receipts.

[![TLSNotary verification UI running on the hub.](hub/assets/screenshots/tlsnotary.jpg)](hub/assets/screenshots/tlsnotary.jpg)

- **Endpoint:** `https://HOST:5781` · [Plugin source](https://github.com/ArchiveBox/abx-plugins/tree/main/abx_plugins/plugins/tlsnotary/hub).
- Compose mounts `./hub/data/tlsnotary` at `/data`; the gateway runs as `911:911` and retains its signing identity in `/data/signing.pem`.
- The verifier is isolated on its own Docker network and currently requires amd64 or Docker’s amd64 emulation.

### Configuration

#### `TLSNOTARY_MAX_SESSIONS`

- **Default:** `1` · Set a positive integer to admit more simultaneous proofs only after provisioning enough verifier RAM.

#### `TLSNOTARY_MIN_AVAILABLE_MEMORY_MB`

- **Default:** `1024` · Set the minimum free memory (at least `512` MiB) required to admit a proof, preserving headroom for other hub services.

#### `TLSNOTARY_VERIFIER_MAX_AGE`

- **Default:** `4h` · Set a `timeout` duration such as `2h` to recycle the verifier process and bound retained memory.

#### `TLSNOTARY_GATEWAY_IMAGE`

- **Default:** `ghcr.io/archivebox/tlsnotary-gateway:latest` · Set an image tag or digest to pin the signing gateway and key-initialization image.

## 🧠 `localai`

[![OpenCode sends authenticated inference requests to LocalAI.](hub/assets/localai.svg)](hub/assets/localai.svg)

Host inference for AI capture features and share installed models across a fleet.

- **Endpoint:** `https://HOST:5784/v1` · [LocalAI](https://github.com/mudler/LocalAI).
- Install a model through LocalAI; models, backends, and configuration persist under `hub/data/localai/`.
- Configure OpenAI-compatible clients, including supported OpenCode and Stagehand integrations, with the API URL, key, and installed model name.

### Configuration

#### `LOCALAI_API_KEY`

- **Default:** generated by the LocalAI plugin and saved in `hub/data/localai/api_key` · Use this key in inference clients, or set a long random secret in `.env` to replace it.

#### `LOCALAI_IMAGE`

- **Default:** `localai/localai:v5.1.1` · Set a compatible LocalAI image tag or digest when choosing a different release/backend; GPU images also require the corresponding Compose device configuration.

#### `LOCALAI_CPUS`

- **Default:** `2` · Set a positive CPU count, including fractions, to allocate CPU inference capacity without exhausting the hub.

#### `LOCALAI_MEMORY`

- **Default:** `4g` · Set a Docker memory limit such as `8g` large enough for the installed models and their context windows.

## ⚡ `proxy`

[![ArchiveBox routes through a WireGuard sidecar to the proxy plugin running on ArchiveBox Hub, then to upstream websites.](hub/assets/proxy.svg)](hub/assets/proxy.svg)

Share a cache to reduce repeated upstream requests, or route capture traffic through the proxy’s WireGuard listener on the hub.

- **Endpoints:** HTTP CONNECT on loopback `127.0.0.1:5785`; authenticated WireGuard on **UDP 5787** · [ArchiveBox Proxy](https://github.com/ArchiveBox/archivebox-proxy).
- Cache lifetime is **24 hours**, subject to stricter origin policy; recording and archive replay are disabled.
- Cache keys include Cookie, Authorization, and all other end-to-end request headers; `Set-Cookie`, `private`, and `no-store` responses are excluded.
- Use Tailscale or SSH to reach the HTTP listener remotely; install the proxy’s CA on HTTPS clients.
- WireGuard peers receive network access through the proxy container; distribute their configurations only to trusted workers.

### Configuration

#### `PROXY_WIREGUARD_ENDPOINT`

- **Default:** the `HUB_BASE_URL` hostname plus `:5787` · Set a directly reachable `hostname:port` for the proxy’s generated client configuration when using a separate UDP hostname or NAT mapping; set `HUB_SERVICE_URLS["proxy-wireguard"]` to the matching `wireguard://hostname:port` for its homepage link.

### ArchiveBox through WireGuard

The [proxy plugin README](https://github.com/ArchiveBox/abx-plugins/blob/main/abx_plugins/plugins/proxy/hub/README.md) contains the complete worker Compose example, DNS configuration, and CA setup:

```yaml
archivebox:
  network_mode: service:wireguard
  depends_on: {wireguard: {condition: service_healthy}}
```

- All capture tools use the sidecar’s routes through their ordinary sockets.
- Verified with real ArchiveBox captures of Hacker News, including saved HTML and screenshots, with TLS verification enabled; repeated assets and separate cookie sessions exercised the cache.

### HTTP proxy client

```bash
docker compose -p archivebox-node-plugins -f hub/data/compose.json exec -T proxy   archivebox-proxy --data /data --export-ca > proxy-ca.pem
HTTPS_PROXY=http://127.0.0.1:5785 curl --cacert proxy-ca.pem https://news.ycombinator.com/
```

## 🔎 `search_backend_sonic`

[![Sonic client connects through a TCP tunnel to the shared index.](hub/assets/search_backend_sonic.svg)](hub/assets/search_backend_sonic.svg)

Run a shared Sonic full-text index for a fleet of ArchiveBox servers.

- **Endpoint:** `127.0.0.1:5786` · [Sonic](https://github.com/valeriansaliou/sonic).
- The deployment is an infrastructure example; ArchiveBox still needs server ownership/permalinks and remote snapshot URLs/UUIDs before cross-server search can work in the UI, CLI, and API.
- Implementation scope and connection examples: [Sonic plugin README](https://github.com/ArchiveBox/abx-plugins/blob/main/abx_plugins/plugins/search_backend_sonic/hub/README.md).

### Configuration

#### `SONIC_CHANNEL__AUTH_PASSWORD`

- **Default:** generated by the Sonic plugin and saved in `hub/data/search_backend_sonic/password` · Use this password in Sonic clients, or set a long random password in `.env` to replace it; remote clients reach the loopback listener through an SSH/VPN tunnel.

## 📊 `gatus`

[![The browser displays Gatus while Gatus probes hub services and stores history.](hub/assets/gatus.svg)](hub/assets/gatus.svg)

Show hub service availability and response-time history, with checks generated from the enabled plugins and their advertised URLs.

[![Running Gatus dashboard with real hub service checks.](hub/assets/screenshots/status.jpg)](hub/assets/screenshots/status.jpg)

- **Endpoint:** `https://HOST:5780` · [Gatus](https://github.com/TwiN/gatus).
- Public HTTP services are checked through their advertised URLs; LocalAI and native TCP services get reachability checks. Verify WireGuard with an enrolled peer.
- The Gatus plugin generates its own checks in `hub/data/gatus/config.yaml`; SQLite history persists in `hub/data/gatus/`.
- The homepage embeds this plugin’s dashboard in an iframe.

### Configuration

- In [`HUB_SERVICE_URLS`](#hub_service_urls), add `"gatus":"https://status.hub.example.org"` to the shared JSON object to give the status page its own hostname; changes to any service URL automatically update its checks.

<a id="tailscale"></a>

## 🌐 `tailscale`

[![ArchiveBox shares a local Tailscale sidecar network and routes through the exit node to the Internet.](hub/assets/tailscale.svg)](hub/assets/tailscale.svg)

Offer a Tailscale exit node that routes a fleet’s archiving traffic through its host.

- Approve the advertised exit node in the Tailscale admin console and allow intended users in the tailnet policy.
- To also expose a separately installed proxy to tailnet users, configure [optional Tailscale Serve forwarding](https://github.com/ArchiveBox/abx-plugins/blob/main/abx_plugins/plugins/proxy/hub/README.md#-http-proxy).
- Enrollment and worker commands: [Tailscale plugin README](https://github.com/ArchiveBox/abx-plugins/blob/main/abx_plugins/plugins/tailscale/hub/README.md).

### Configuration

#### `TS_AUTHKEY`

- **Default:** empty · Set a Tailscale auth key in the hub’s `.env` for enrollment, or open the login URL printed in container logs; the worker example also requires its own auth key.

#### `TS_HOSTNAME`

- **Default:** `archivebox-hub` · Set the hub’s name in the tailnet so workers can identify its exit node.

### ArchiveBox through the exit node

Use an ArchiveBox image containing the [fix for tunnel interfaces without MAC addresses](https://github.com/ArchiveBox/ArchiveBox/commit/b5be932d9d8b5983a08c2e5fcdff56c530ba5a61). Save this **17-line** `docker-compose.yml`, set `TS_AUTHKEY` and `HUB_EXIT_NODE`, then run `docker compose up -d`:

```yaml
services:
  tailscale:
    image: tailscale/tailscale:v1.106.3
    restart: unless-stopped
    environment: {TS_AUTHKEY: "${TS_AUTHKEY:?Set TS_AUTHKEY}", TS_EXTRA_ARGS: "--exit-node=${HUB_EXIT_NODE:?Set HUB_EXIT_NODE} --exit-node-allow-lan-access=false",
      TS_USERSPACE: "false", TS_ACCEPT_DNS: "true", TS_AUTH_ONCE: "true", TS_STATE_DIR: /var/lib/tailscale}
    volumes: ["./tailscale:/var/lib/tailscale"]
    devices: ["/dev/net/tun:/dev/net/tun"]
    cap_add: [NET_ADMIN]
    ports: ["127.0.0.1:5797:5797"]
    healthcheck: {test: [CMD, tailscale, status], interval: 5s, timeout: 5s, retries: 12}
  archivebox:
    image: archivebox/archivebox:latest
    restart: unless-stopped
    network_mode: service:tailscale
    depends_on: {tailscale: {condition: service_healthy, restart: true}}
    volumes: ["./data:/data"]
```

- Open ArchiveBox at `http://localhost:5797`; publish its port on the sidecar that owns the shared network.
- Tailscale supplies exit-node routing and DNS; explicit HTTP caching uses the proxy configuration above.

<a id="favicon"></a>

## 🖼️ `favicon`

[![The favicon plugin requests an icon through nginx; besticon fetches example.com/favicon.ico.](hub/assets/favicon.svg)](hub/assets/favicon.svg)

Fetch and cache website icons through a self-hosted [besticon](https://github.com/mat/besticon) service.

[![Running besticon service discovering real icons for github.com.](hub/assets/screenshots/favicon.jpg)](hub/assets/screenshots/favicon.jpg)

- **Endpoint:** `https://HOST:5783/icon?url=github.com&size=64`.
- nginx’s persistent cache lives under `hub/data/favicon/`.

### Configuration

- In [`HUB_SERVICE_URLS`](#hub_service_urls), add `"favicon":"https://icons.hub.example.org"` to the shared JSON object to serve icons from a dedicated hostname.

...

## Ingress and plugin discovery

### Dedicated ports and separate domains

```dotenv
HUB_BASE_URL=https://hub.archivebox.io
HUB_SERVICE_URLS={"tlsnotary":"https://tlsnotary.archivebox.io","favicon":"https://favicon.archivebox.io"}
# ... add other service domains to the same JSON object.
```

| Dedicated port | Additional hostname |
| --- | --- |
| `https://hub.archivebox.io:5781` | `https://tlsnotary.archivebox.io` |
| `https://hub.archivebox.io:5783` | `https://favicon.archivebox.io` |
| ... | ... |

- Point all configured hostnames at the hub and allow port 80 for certificate validation.
- nginx retains each dedicated port and adds port 443 for the separate hostname; Let’s Encrypt covers those hostnames in the hub certificate.
- Domain handling reuses the port routes in fewer than 100 added lines.

### Plugin discovery

1. Find `*/hub/docker-compose.yml` through `abx_plugins.get_plugins_dir()`.
2. Copy packaged deployment assets into `hub/data/plugins/<plugin>/hub/`; persistent plugin state lives separately in `hub/data/<plugin>/`.
3. Select plugins with `HUB_PLUGINS_ENABLED`, then resolve their Compose services, ports, volumes, networks, and OCI title/source labels.
4. Generate nginx routes, homepage links, and `services.json`; plugins own their containers, listeners, credentials, and service configuration.

- Internally, services without profiles or with a profile matching the plugin name run together; other profiles remain standalone deployment choices.
- HTTP entrypoints declare long-form `ports` with `app_protocol: http`, `target`, and a stable `published` port; root paths and WebSockets are preserved.
- HTTP ports: **5780–5784** and **5790–5796**; choose a free port in **5790–5796** for new HTTP plugins. Native TCP/UDP listeners retain the bindings declared by their plugin.
- For example, the proxy declares its WireGuard listener with `protocol: udp` and `app_protocol: wireguard`; the controller preserves these Compose settings.
- Duplicate service names or port/transport pairs fail before startup; HTTP entrypoints join the gateway network.
- A plugin can provide `hub/index.html` with `$SERVICE_URL` for an embedded UI; Gatus supplies its own iframe and reads `services.json` to generate checks. Portless services can expose a link with the standard OCI `org.opencontainers.image.url` label.
- Restart regenerates deployment files; make persistent changes in the source plugin or supported `.env` variables, then rebuild with an updated plugin revision.
- Plugins run trusted Compose services through the controller’s Docker socket access. Run Compose from the checkout so host/container bind paths agree.

### Hosting an ArchiveBox Hub with Cloudflare

- Download `cert.pem` from [Cloudflare](https://dash.cloudflare.com/argotunnel) for the tunnel hostname's zone. Save it as `./etc/cloudflared/cert.pem`. Set the path in `.env` if a service needs a different certificate.
- Enable the `status` or `live` profile in [docker-compose.hub.yml](docker-compose.hub.yml). The [example settings](.env.example) cover both.

```dotenv
COMPOSE_PROFILES=hub,gatus,status
HUB_BASE_URL=http://localhost
HUB_TLS=off
HUB_BIND=127.0.0.1
HUB_SERVICE_URLS={"gatus":"https://status.hub.example.org"}
GATUS_TUNNEL_HOSTNAME=status.hub.example.org
GATUS_TUNNEL_CERT=./etc/cloudflared/cert.pem
```

### Local development

- Use `HUB_BASE_URL=http://walnut.local` (substitute a reachable development hostname), `HUB_TLS=off`, and `HUB_BIND=127.0.0.1`.
- Gatus must resolve that hostname to nginx; add the same Docker network alias when using a local name. `.localhost` resolves inside each container.
- The screenshots show this local deployment and its retained check history.

## Upgrades and migration

Back up `.env` and `hub/data/`, especially signing keys, proxy CAs, Tailscale identity, and status history. When moving from the standalone Hub, stop the old deployment, move its `data/` to `hub/data/`, and merge its settings into the root `.env`. Set `GATUS_TUNNEL_VOLUME` and `ARCHIVEBOX_LIVE_TUNNEL_VOLUME` to reuse existing tunnel volumes. The plugin project name is the Compose project name followed by `-plugins`.

```bash
git pull --ff-only
docker compose build --pull hub
docker compose up -d --force-recreate hub nginx
```

- Replace the old `HUB_PLUGINS` / `HUB_PROFILES` settings with one complete `HUB_PLUGINS_ENABLED` list; use `proxy` for both proxy listeners.
- `docker compose stop hub nginx` gracefully stops the controller and removes plugin containers while preserving bind-mounted state.
- Use `docker compose exec hub archivebox-hub down` to remove plugin containers directly.
- After an abrupt controller exit, inspect them with `docker compose -p archivebox-node-plugins -f hub/data/compose.json ps`.
- Before upgrading an existing hub, stop it and move each `hub/data/plugins/<plugin>/hub/data/` directory to `hub/data/<plugin>/`. For LocalAI, also move the contents of its nested `localai/` directory into `hub/data/localai/`; for Gatus, move `config/config.yaml` to `hub/data/gatus/config.yaml`. Keep keys, credentials, cache, and history together.
- When upgrading the original `statuspage` deployment, move its state to `hub/data/gatus/` and change `statuspage` to `gatus` in `.env`.
