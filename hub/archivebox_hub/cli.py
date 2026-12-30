"""Discover installed plugin deployments and run them through Docker Compose."""

from __future__ import annotations

import argparse
import html
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import threading
from urllib.parse import urlsplit
from urllib.request import urlopen

import yaml
from abx_plugins import get_plugins_dir

from archivebox_hub import __version__


def run(args: list[str], *, capture: bool = False) -> str:
    result = subprocess.run(
        args, check=True, text=True, stdout=subprocess.PIPE if capture else None
    )
    return result.stdout or ""


def write(path: Path, content: str, *, mode: int = 0o644) -> None:
    """Replace generated files atomically so nginx and browsers never read partial data."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    # Apply permissions before writing: resolved Compose files contain secrets.
    os.fchmod(descriptor, mode)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(content)
    temporary.replace(path)


def settings() -> tuple[Path, Path, str, str]:
    root = Path(os.environ.get("HUB_ROOT", Path.cwd())).resolve()
    data = root / "hub/data"
    project = os.environ.get("COMPOSE_PROJECT_NAME", "archivebox-hub")
    base = os.environ.get("HUB_BASE_URL", "").rstrip("/")
    url = urlsplit(base)
    # The hostname enters nginx configuration and certbot argv. Restrict it to
    # DNS syntax rather than trying to escape arbitrary config directives.
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or not re.fullmatch(r"[a-zA-Z0-9.-]+", url.hostname)
        or url.username
        or url.password
        or url.path
        or url.query
        or url.fragment
        or url.port
    ):
        raise ValueError(
            "HUB_BASE_URL must be an http(s) hostname without a path or port"
        )
    os.environ["HUB_DATA_DIR"] = str(data)
    return root, data, project, base


def compose(root: Path, project: str, *, plugins: bool = False) -> list[str]:
    path = root / ("hub/data/compose.json" if plugins else "docker-compose.hub.yml")
    return [
        "docker",
        "compose",
        "--project-name",
        project + ("-plugins" if plugins else ""),
        "--file",
        str(path),
    ]


def copy_plugin(source: Path, target: Path) -> None:
    """Refresh packaged code, preserving deployment keys, caches and databases."""
    # A removed packaged embed must disappear on upgrades as well.
    if not (source / "index.html").exists():
        (target / "index.html").unlink(missing_ok=True)
    shutil.copytree(
        source,
        target,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            "data",
            "state",
            "node_modules",
            "__pycache__",
            ".env",
            "credentials.json",
            "cloudflared",
        ),
    )


def prepare_data(source: Path, directory: Path) -> None:
    """Prepare a plugin's persistent bind mount for the shared container identity."""
    # Code/config mounts remain untouched. Data binds use the plugin's own
    # directory, including nested mounts such as a second listener's key store.
    if not source.is_relative_to(directory) or source.is_symlink():
        return
    if not source.exists():
        source.mkdir(parents=True, exist_ok=True)
    # Ownership migration runs only for a directory still owned by an older
    # deployment. Preserve modes and bytes, especially existing private keys.
    for path in reversed((source, *source.parents)):
        if not path.is_relative_to(directory) or path.is_symlink():
            continue
        owner = path.stat()
        if (owner.st_uid, owner.st_gid) == (911, 911):
            continue
        entries = [path, *path.rglob("*")] if path.is_dir() else [path]
        for entry in entries:
            if not entry.is_symlink():
                os.chown(entry, 911, 911)


def discover(
    data: Path, project: str, base: str, *, prepare: bool = False
) -> list[dict]:
    for old_name in ("HUB_PROFILES", "HUB_PLUGINS"):
        if os.environ.get(old_name):
            raise ValueError(f"Replace {old_name} with HUB_PLUGINS_ENABLED")
    available = {
        p.parent.parent.name: (p, yaml.safe_load(p.read_text()))
        for p in get_plugins_dir().glob("*/hub/docker-compose.yml")
    }
    # Compose starts the controller. Match only installed plugin names so
    # cluster roles on the same host never become plugin requests.
    profiles = {p.strip() for p in os.environ.get("COMPOSE_PROFILES", "").split(",")}
    selected = (
        {
            name.strip()
            for name in os.environ.get("HUB_PLUGINS_ENABLED", "").split(",")
            if name.strip()
        }
        or {
            plugin
            for plugin, (_, config) in available.items()
            if plugin in profiles
            or any(
                f"{plugin}-{profile}" in profiles
                for service in config["services"].values()
                for profile in service.get("profiles", [])
            )
        }
        or set(available)
    )
    if selected - available.keys():
        raise ValueError(
            f"Unknown hub plugins: {', '.join(sorted(selected - available.keys()))}"
        )
    combined: dict = {
        "services": {},
        "networks": {"default": {"external": True, "name": project + "_hub"}},
    }
    endpoints = []
    used_ports = {(80, "tcp"), (443, "tcp")}
    http_ports = {*range(5780, 5785), *range(5790, 5797)}
    overrides = json.loads(os.environ.get("HUB_SERVICE_URLS", "{}"))
    for plugin, (source, raw) in sorted(available.items()):
        if plugin not in selected:
            continue
        # Select plugins before Compose interpolates required credentials.
        # Scope optional profiles to their plugin so publishing a single
        # tunnel never enables every plugin's "public" services.
        enabled = {plugin} | {
            p.removeprefix(plugin + "-") for p in profiles if p.startswith(plugin + "-")
        }
        if not any(
            not s.get("profiles") or enabled.intersection(s["profiles"])
            for s in raw["services"].values()
        ):
            continue
        target = data / "plugins" / plugin / "hub"
        copy_plugin(source.parent, target)
        config = yaml.safe_load(
            run(
                [
                    "docker",
                    "compose",
                    "--project-directory",
                    str(target),
                    "--file",
                    str(target / "docker-compose.yml"),
                    "--profile",
                    "*",
                    "config",
                ],
                capture=True,
            )
        )
        for kind in ("networks", "volumes", "configs", "secrets"):
            for name, value in config.get(kind, {}).items():
                if kind == "networks" and name == "default":
                    continue
                # Compose config fills in project-specific names. Let the
                # combined project assign them, keeping multiple hubs isolated.
                if kind in {"networks", "volumes"} and not value.get("external"):
                    value.pop("name", None)
                if (
                    name in combined.setdefault(kind, {})
                    and combined[kind][name] != value
                ):
                    raise ValueError(f"Duplicate {kind} name: {name}")
                combined[kind][name] = value
        for name, service in config["services"].items():
            if service.get("profiles") and not enabled.intersection(
                service["profiles"]
            ):
                continue
            service.pop("profiles", None)
            if prepare:
                for mount in service.get("volumes", []):
                    if mount.get("type") == "bind":
                        prepare_data(Path(mount["source"]), data / plugin)
            if name in combined["services"]:
                raise ValueError(f"Duplicate service name: {name}")
            retained_ports = []
            for port in service.pop("ports", []):
                published = int(port["published"])
                if (published, port.get("protocol", "tcp")) in used_ports:
                    raise ValueError(f"Duplicate hub port: {published}")
                used_ports.add((published, port.get("protocol", "tcp")))
                if port.get("app_protocol") == "https":
                    raise ValueError("Use HTTP upstreams behind the hub TLS gateway")
                http = port.get("app_protocol") == "http"
                protocol = port.get("protocol", "tcp")
                if http and protocol != "tcp":
                    raise ValueError(f"HTTP service {name} must use TCP")
                if http:
                    if published not in http_ports:
                        raise ValueError(
                            f"HTTP port {published} is outside nginx's published port ranges"
                        )
                    service.setdefault("networks", {})["default"] = None
                else:
                    # Native listeners terminate in their plugin containers;
                    # preserve the plugin's transport and binding unchanged.
                    # nginx publishes its whole HTTP range even when a port
                    # has no route; native TCP listeners cannot bind it again.
                    if protocol == "tcp" and published in http_ports:
                        raise ValueError(
                            f"TCP port {published} is reserved for HTTP ingress"
                        )
                    retained_ports.append(port)
                labels = service.get("labels", {})
                address = port.get("host_ip") or urlsplit(base).hostname
                if address in {"0.0.0.0", "::"}:
                    address = urlsplit(base).hostname
                if ":" in address:
                    address = f"[{address}]"
                default_url = (
                    f"{base}:{published}"
                    if http
                    else f"{port.get('app_protocol', protocol)}://{address}:{published}"
                )
                url = overrides.get(
                    name, overrides.get(plugin, default_url) if http else default_url
                )
                parsed = urlsplit(url)
                if (
                    not re.fullmatch(r"[a-z][a-z0-9+.-]*", parsed.scheme)
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                ):
                    raise ValueError(f"Invalid service URL for {name}: {url}")
                endpoints.append(
                    {
                        "name": name,
                        "plugin": plugin,
                        "title": labels.get("org.opencontainers.image.title", plugin),
                        "source": labels.get(
                            "org.opencontainers.image.source",
                            f"https://github.com/ArchiveBox/abx-plugins/tree/main/abx_plugins/plugins/{plugin}/hub",
                        ),
                        "url": url,
                        "port": published,
                        "target": int(port["target"]),
                        "http": http,
                        "protocol": port.get("protocol", "tcp"),
                    }
                )
            labels = service.get("labels", {})
            if not any(e["name"] == name for e in endpoints) and labels.get(
                "org.opencontainers.image.url"
            ):
                endpoints.append(
                    {
                        "name": name,
                        "plugin": plugin,
                        "title": labels.get("org.opencontainers.image.title", plugin),
                        "source": labels.get(
                            "org.opencontainers.image.source",
                            f"https://github.com/ArchiveBox/abx-plugins/tree/main/abx_plugins/plugins/{plugin}/hub",
                        ),
                        "url": overrides.get(
                            name, labels["org.opencontainers.image.url"]
                        ),
                        "port": None,
                        "target": None,
                        "http": False,
                        "protocol": None,
                    }
                )
            if retained_ports:
                service["ports"] = retained_ports
            combined["services"][name] = service
    if not combined["services"]:
        raise ValueError("No enabled hub services found in installed abx-plugins")
    write(data / "compose.json", json.dumps(combined, indent=2) + "\n", mode=0o600)
    write(data / "services.json", json.dumps(endpoints, indent=2) + "\n")
    return endpoints


def render(data: Path, base: str, endpoints: list[dict], *, tls: bool) -> None:
    host = urlsplit(base).hostname
    certificate = (
        f"ssl_certificate /etc/letsencrypt/live/{host}/fullchain.pem;\nssl_certificate_key /etc/letsencrypt/live/{host}/privkey.pem;"
        if tls
        else ""
    )
    static = "root /usr/share/nginx/html; try_files $uri $uri/ =404;"
    template = (Path(__file__).parent / "static/gateway.conf.template").read_text()
    config = template.replace("$HUB_HOST", str(host)).replace(
        "$HTTP_LOCATION", f"return 301 https://{host}$request_uri;" if tls else static
    )
    if tls:
        config += f"\nserver {{ listen 443 ssl; server_name {host}; {certificate}\nlocation / {{ {static} }} }}\n"
    for item in endpoints:
        if not item["http"]:
            continue
        # Variable proxy_pass defers Docker DNS resolution to request time;
        # websocket headers preserve TLSNotary's long-running MPC sessions.
        domain = urlsplit(item["url"]).hostname
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", str(domain)):
            raise ValueError("Service URLs must use DNS hostnames")
        server_names = str(host)
        extra_listener = ""
        if domain != host and urlsplit(item["url"]).port is None:
            server_names = str(domain)
            extra_listener = "listen 443 ssl;" if tls else "listen 80;"
            if tls:
                config += f"\nserver {{ listen 80; server_name {domain}; location /.well-known/acme-challenge/ {{ root /var/www/acme; }} location / {{ return 301 https://{domain}$request_uri; }} }}\n"
        # A service can publish files alongside its own UI. Keep them separate
        # from private plugin data and leave other services' routes unchanged.
        location = "location /"
        if (data / "public" / item["name"]).is_dir():
            location = f"""location / {{
        root /usr/share/nginx/public/{item["name"]};
        include /etc/nginx/mime.types;
        types {{ application/javascript mjs; }}
        add_header Cache-Control "no-store";
        try_files $uri $uri.html @upstream;
    }}
    location @upstream"""
        config += f"""\nserver {{
    {extra_listener}
    listen {item["port"]}{" ssl" if tls else ""};
    server_name {server_names};
    {certificate}
    location /.well-known/acme-challenge/ {{ root /var/www/acme; }}
    {location} {{
        set $upstream http://{item["name"]}:{item["target"]};
        proxy_pass $upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        proxy_buffering off;
    }}
}}
"""
    write(data / "nginx/default.conf", config)
    rows = "\n".join(
        f'<li><div class="service"><a class="name" href="{html.escape(e["url"], quote=True)}">{html.escape(e["title"])}</a><a class="url" href="{html.escape(e["url"], quote=True)}">{html.escape(e["url"])}</a></div><a class="source" href="{html.escape(e["source"], quote=True)}">GitHub</a></li>'
        for e in endpoints
    )
    # Plugins may supply a homepage fragment; the controller only substitutes
    # their advertised URL, so embedded UIs belong to the plugin that provides them.
    fragments = []
    for item in endpoints:
        fragment = data / "plugins" / item["plugin"] / "hub/index.html"
        if fragment.is_file():
            fragments.append(
                fragment.read_text().replace(
                    "$SERVICE_URL", html.escape(item["url"], quote=True)
                )
            )
    page = (
        (Path(__file__).parent / "static/index.html")
        .read_text()
        .replace("$SERVICES", rows)
        .replace("$PLUGIN_HTML", "\n".join(fragments))
    )
    write(data / "static/index.html", page)
    shutil.copy2(data / "services.json", data / "static/services.json")


def update_live(data: Path, stop: threading.Event) -> None:
    # Watchtower updates the runtime. Its guest disk is a separate CI
    # artifact, published by digest after the matching dev promotion.
    while not stop.is_set():
        try:
            run(["bash", "/app/update-image.sh", str(data / "archivebox-live")])
        except subprocess.CalledProcessError as error:
            print(f"ArchiveBox Live update failed: {error}", flush=True)
        stop.wait(300)


def start() -> None:
    root, data, project, base = settings()
    (data / "ready").unlink(missing_ok=True)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    profiles = set(os.environ.get("COMPOSE_PROFILES", "").split(","))
    if "live" in profiles:
        # Live has its own tunnel. Starting it alone should never publish
        # the Hub homepage or implicitly start every installed plugin.
        if not profiles.intersection({"hub", "status"}):
            write(data / "ready", "ready\n")
            update_live(data, stop)
            return
        threading.Thread(target=update_live, args=(data, stop), daemon=True).start()
    for directory in ("acme", "letsencrypt", "nginx", "static"):
        (data / directory).mkdir(parents=True, exist_ok=True)
    endpoints = discover(data, project, base, prepare=True)
    mode = os.environ.get(
        "HUB_TLS", "letsencrypt" if base.startswith("https:") else "off"
    )
    if mode not in {"letsencrypt", "off"}:
        raise ValueError("HUB_TLS must be letsencrypt or off")
    if mode == "letsencrypt" and not base.startswith("https:"):
        raise ValueError("Let's Encrypt requires an https HUB_BASE_URL")
    cert = data / "letsencrypt/live" / str(urlsplit(base).hostname) / "fullchain.pem"
    render(data, base, endpoints, tls=mode == "letsencrypt" and cert.exists())
    children = compose(root, project, plugins=True)
    parent = compose(root, project)
    write(data / "acme/.well-known/acme-challenge/hub-ready", "ready\n")
    write(data / "ready", "ready\n")
    try:
        run(children + ["up", "--detach", "--build", "--remove-orphans"])
        # nginx depends on our generated files; ACME then depends on nginx.
        # This is a bounded startup handshake, not a retry of certificate errors.
        for _ in range(60):
            if stop.is_set():
                return
            try:
                with urlopen(
                    "http://nginx/.well-known/acme-challenge/hub-ready", timeout=1
                ):
                    break
            except OSError:
                stop.wait(1)
        else:
            raise RuntimeError("nginx did not start after configuration was generated")
        if mode == "letsencrypt":
            host = str(urlsplit(base).hostname)
            email = os.environ.get("ACME_EMAIL") or "letsencrypt@archivebox.io"
            domains = sorted(
                {host}
                | {str(urlsplit(e["url"]).hostname) for e in endpoints if e["http"]}
            )
            domain_args = [arg for domain in domains for arg in ("--domain", domain)]
            run(
                parent
                + [
                    "run",
                    "--rm",
                    "--no-deps",
                    "certbot",
                    "certonly",
                    "--webroot",
                    "--webroot-path=/var/www/acme",
                    "--non-interactive",
                    "--agree-tos",
                    "--keep-until-expiring",
                    "--expand",
                    "--cert-name",
                    host,
                    *domain_args,
                    "--email",
                    email,
                ]
            )
            render(data, base, endpoints, tls=True)
            run(parent + ["exec", "-T", "nginx", "nginx", "-t"])
            run(parent + ["exec", "-T", "nginx", "nginx", "-s", "reload"])
        print(
            f"[+] Starting ArchiveBox hub server...\n    + Nginx gateway listening on {base}",
            flush=True,
        )
        for item in endpoints:
            verb = "listening on" if item["port"] else "available at"
            print(f"    + {item['title']} {verb} {item['url']}", flush=True)
        while not stop.wait(12 * 60 * 60):
            if mode == "letsencrypt":
                # A failed renewal must not take healthy services offline.
                try:
                    run(
                        parent
                        + [
                            "run",
                            "--rm",
                            "--no-deps",
                            "certbot",
                            "renew",
                            "--webroot",
                            "--webroot-path=/var/www/acme",
                            "--non-interactive",
                        ]
                    )
                    run(parent + ["exec", "-T", "nginx", "nginx", "-s", "reload"])
                except subprocess.CalledProcessError as error:
                    print(
                        f"Certificate renewal failed: {error}; existing services remain running",
                        flush=True,
                    )
    finally:
        (data / "ready").unlink(missing_ok=True)
        run(children + ["down"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version", action="version", version=f"archivebox-hub {__version__}"
    )
    parser.add_argument(
        "command",
        choices=["start", "generate", "ready", "status", "down"],
        nargs="?",
        default="start",
    )
    args = parser.parse_args()
    if args.command == "start":
        start()
        return
    root, data, project, base = settings()
    if args.command == "generate":
        endpoints = discover(data, project, base)
        render(data, base, endpoints, tls=False)
        print(json.dumps(endpoints, indent=2))
    elif args.command == "ready":
        raise SystemExit(0 if (data / "ready").exists() else 1)
    else:
        run(
            compose(root, project, plugins=True)
            + (["ps"] if args.command == "status" else ["down"])
        )


if __name__ == "__main__":
    main()
