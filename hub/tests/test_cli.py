"""Exercise the CLI against installed plugins and the real Compose parser."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "profiles, expected",
    [
        ("archivebox", "archivebox"),
        ("archivebox,watchtower", "archivebox watchtower"),
        ("web", "web"),
        ("archivebox-argo", "archivebox archivebox-argo"),
        ("archivebox-argo-standby", "archivebox archivebox-argo-standby"),
        (
            "archivebox-server,postgres",
            "archivebox archivebox-argo watchtower postgres etcd",
        ),
        ("archivebox-server", "archivebox archivebox-argo watchtower"),
        (
            "archivebox-server-standby,postgres,postgresql-standby",
            "archivebox archivebox-argo-standby watchtower postgres etcd postgresql-standby",
        ),
        (
            "archivebox-server,postgres,hub,tlsnotary-public",
            "archivebox archivebox-argo watchtower postgres etcd hub nginx",
        ),
        ("live", "hub archivebox-live vm-assets archivebox-live-argo watchtower"),
        ("kiwix", "kiwix"),
        ("kiwix-public", "kiwix kiwix-argo"),
        (
            "archivebox-server,postgres,hub,tlsnotary-public,kiwix-public",
            "archivebox archivebox-argo watchtower postgres etcd hub nginx kiwix kiwix-argo",
        ),
        ("hub", "hub nginx"),
        ("hub,gatus,archivebox", "hub nginx archivebox"),
        ("web-only,caddy", "web caddy watchtower"),
        ("web-only,hub", "web watchtower hub nginx"),
        (
            "archivebox-server,postgres,chatbot-public",
            "archivebox watchtower archivebox-argo postgres etcd archivebox-chat-bot archivebox-chat-bot-argo",
        ),
        (
            "archivebox-server-standby,postgres,postgresql-standby,hub,peers,gatus,status,live",
            "archivebox watchtower archivebox-argo-standby postgres etcd postgresql-standby hub nginx gatus-argo archivebox-live vm-assets archivebox-live-argo",
        ),
        ("patroni", "postgres"),
        ("etcd", "etcd"),
        ("chatbot", "archivebox-chat-bot"),
    ],
)
def test_production_profiles(profiles, expected):
    config = json.loads(
        subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                ".env.example",
                "config",
                "--format",
                "json",
            ],
            cwd=ROOT,
            env={**os.environ, "PWD": str(ROOT), "COMPOSE_PROFILES": profiles},
        )
    )
    services = config["services"]
    assert set(services) == set(expected.split())
    for name in {"archivebox", "web"} & services.keys():
        app = services[name]
        assert app["environment"]["PGSERVICEFILE"] == "/etc/pg_service.conf"
        (service_file,) = [
            volume
            for volume in app["volumes"]
            if volume["target"] == "/etc/pg_service.conf"
        ]
        assert service_file["type"] == "bind"
        assert service_file["read_only"] is True
        assert Path(service_file["source"]) == ROOT / "pg_service.conf"
        assert "tcp_user_timeout=15000" in Path(service_file["source"]).read_text()
        assert "PGSSLROOTCERT" not in app["environment"]
    if "kiwix" in services:
        reader = services["kiwix"]
        assert reader["command"] == ["*.zim"]
        assert not reader.get("ports")
        assert any(
            mount["target"] == "/data" and mount["read_only"]
            for mount in reader["volumes"]
        )
    if "archivebox-live" in services:
        # Only Caddy should expose the immutable disk parts. No listener
        # on the host LAN is needed for clients or CI.
        assets = services["vm-assets"]
        assert set(assets["networks"]) == {"live"}
        assert not assets.get("ports")
        assert any(mount.get("read_only") and mount["target"] == "/etc/nginx/conf.d/default.conf" for mount in assets["volumes"])
    if "hub" in services:
        hub = services["hub"]
        assert Path(hub["build"]["context"]) == ROOT / "hub"
        assert hub["environment"]["COMPOSE_PROJECT_NAME"] == config["name"]
        assert hub["environment"]["COMPOSE_PROFILES"] == profiles
        assert "PATRONI_SUPERUSER_PASSWORD" not in hub["environment"]
        assert config["networks"]["hub"]["name"] == config["name"] + "_hub"
        assert any(
            mount["source"] == mount["target"] == str(ROOT / "hub/data")
            for mount in hub["volumes"]
        )
        assert all(
            not Path(mount["source"]).is_relative_to(ROOT / "data")
            for mount in hub["volumes"]
        )


def test_cluster_profiles_select_only_requested_plugins(tmp_path):
    result = generate(
        tmp_path,
        COMPOSE_PROJECT_NAME="archivebox-node",
        COMPOSE_PROFILES="archivebox-server,hub,gatus,favicon",
    )
    assert result.returncode == 0, result.stderr
    assert {e["plugin"] for e in json.loads(result.stdout)} == {"favicon", "gatus"}
    config = json.loads((tmp_path / "hub/data/compose.json").read_text())
    assert config["networks"]["default"]["name"] == "archivebox-node_hub"


@pytest.mark.parametrize(
    "profiles", ["hub,tlsnotary,tlsnotary-public", "hub,tlsnotary-public"]
)
def test_tlsnotary_public_profile(tmp_path, profiles):
    result = generate(tmp_path, COMPOSE_PROFILES="archivebox-server," + profiles)
    assert result.returncode == 0, result.stderr
    services = json.loads((tmp_path / "hub/data/compose.json").read_text())["services"]
    assert set(services) == {"signing-key", "gateway", "verifier", "cloudflared"}
    assert "gateway" in services["cloudflared"]["depends_on"]
    assert "ports" not in services["verifier"]


def generate(tmp_path, **settings):
    env = {
        **os.environ,
        "HUB_ROOT": str(tmp_path),
        "COMPOSE_PROFILES": "",
        "HUB_BASE_URL": "https://hub.archivebox.io",
        "HUB_PLUGINS_ENABLED": "",
        "HUB_SERVICE_URLS": "{}",
        **settings,
    }
    result = subprocess.run(
        [sys.executable, "-m", "archivebox_hub.cli", "generate"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result


def test_default_services_and_url_changes_preserve_state(tmp_path):
    result = generate(tmp_path)
    assert result.returncode == 0, result.stderr
    endpoints = json.loads(result.stdout)
    assert {e["plugin"] for e in endpoints} == {
        "favicon",
        "gatus",
        "tlsnotary",
        "localai",
        "proxy",
        "search_backend_sonic",
        "tailscale",
    }
    state = tmp_path / "hub/data/gatus/history"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("persisted service history\n")
    result = generate(
        tmp_path,
        HUB_BASE_URL="https://archivebox.hub.sweeting.me",
        HUB_SERVICE_URLS='{"tlsnotary":"https://tlsnotary.sweeting.me"}',
    )
    assert result.returncode == 0, result.stderr
    assert state.read_text() == "persisted service history\n"
    html = (tmp_path / "hub/data/static/index.html").read_text()
    assert "https://archivebox.hub.sweeting.me:5780" in html
    assert "https://tlsnotary.sweeting.me" in html
    assert "https://hub.archivebox.io" not in html
    assert (
        '<iframe title="Service status" src="https://archivebox.hub.sweeting.me:5780"'
        in html
    )
    # Exercise the actual monitoring plugin against discovery output.
    output = tmp_path / "hub/data/gatus/config.yaml"
    subprocess.run(
        [sys.executable, str(tmp_path / "hub/data/plugins/gatus/hub/configure.py")],
        env={
            **os.environ,
            "HUB_BASE_URL": "https://archivebox.hub.sweeting.me",
            "HUB_SERVICES": str(tmp_path / "hub/data/services.json"),
            "GATUS_CONFIG_PATH": str(output),
        },
        check=True,
    )
    checks = yaml.safe_load(output.read_text())
    assert any(e["url"] == "https://tlsnotary.sweeting.me" for e in checks["endpoints"])
    assert not any("wireguard://" in e["url"] for e in checks["endpoints"])
    subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(tmp_path / "hub/data/compose.json"),
            "config",
            "--quiet",
        ],
        check=True,
    )
    config = json.loads((tmp_path / "hub/data/compose.json").read_text())
    assert config["services"]["verifier"]["ulimits"]["core"] == {"soft": 0, "hard": 0}
    assert config["networks"]["private"]["internal"] is True
    assert set(config["services"]["verifier"]["networks"]) == {"private"}
    gateway = config["services"]["gateway"]
    assert gateway["user"] == "911:911"
    assert gateway["environment"]["SIGNING_KEY"] == "/data/signing.pem"
    assert any(
        mount["source"] == str(tmp_path / "hub/data/tlsnotary")
        and mount["target"] == "/data"
        and mount["read_only"]
        for mount in gateway["volumes"]
    )


def test_plugins_preserve_their_own_bindings(tmp_path):
    result = generate(
        tmp_path,
        HUB_PLUGINS_ENABLED="gatus,tlsnotary,favicon,proxy,tailscale,localai,search_backend_sonic",
    )
    assert result.returncode == 0, result.stderr
    subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(tmp_path / "hub/data/compose.json"),
            "config",
            "--quiet",
        ],
        check=True,
    )
    config = json.loads((tmp_path / "hub/data/compose.json").read_text())
    assert config["services"]["proxy"]["ports"][0]["host_ip"] == "127.0.0.1"
    assert "proxy-wireguard" in config["services"]
    assert "ports" not in config["services"]["tailscale"]
    assert "ports" not in config["services"]["localai"]
    assert (
        next(e for e in json.loads(result.stdout) if e["plugin"] == "proxy")["url"]
        == "tcp://127.0.0.1:5785"
    )
    assert (tmp_path / "hub/data/compose.json").stat().st_mode & 0o777 == 0o600


def test_wireguard_udp_listener_and_advertised_endpoint(tmp_path):
    result = generate(
        tmp_path,
        HUB_PLUGINS_ENABLED="proxy,tailscale",
        PROXY_WIREGUARD_ENDPOINT="vpn.archivebox.io:5787",
        HUB_SERVICE_URLS='{"proxy-wireguard":"wireguard://vpn.archivebox.io:5787"}',
    )
    assert result.returncode == 0, result.stderr
    config = json.loads((tmp_path / "hub/data/compose.json").read_text())
    wireguard = config["services"]["proxy-wireguard"]
    assert wireguard["ports"][0]["protocol"] == "udp"
    assert wireguard["ports"][0]["published"] == "5787"
    assert (
        wireguard["environment"]["PROXY_WIREGUARD_ENDPOINT"] == "vpn.archivebox.io:5787"
    )
    endpoints = {e["name"]: e for e in json.loads(result.stdout)}
    assert endpoints["proxy-wireguard"]["url"] == "wireguard://vpn.archivebox.io:5787"
    assert endpoints["proxy"]["url"] == "tcp://127.0.0.1:5785"
    assert (
        "wireguard://vpn.archivebox.io:5787"
        in (tmp_path / "hub/data/static/index.html").read_text()
    )
    assert "5787" not in (tmp_path / "hub/data/nginx/default.conf").read_text()


@pytest.mark.parametrize(
    "settings,error",
    [
        ({"HUB_BASE_URL": "https://hub.archivebox.io/path"}, "without a path or port"),
        ({"HUB_PLUGINS_ENABLED": "absent-plugin"}, "Unknown hub plugins"),
    ],
)
def test_invalid_configuration_fails_before_startup(tmp_path, settings, error):
    result = generate(tmp_path, **settings)
    assert result.returncode != 0
    assert error in result.stderr


def test_domains_keep_port_routes_and_valid_nginx(tmp_path):
    result = generate(
        tmp_path,
        HUB_SERVICE_URLS='{"tlsnotary":"https://tlsnotary.archivebox.io","favicon":"https://favicon.archivebox.io"}',
    )
    assert result.returncode == 0, result.stderr
    config = (tmp_path / "hub/data/nginx/default.conf").read_text()
    assert "listen 5781;" in config
    assert "server_name tlsnotary.archivebox.io;" in config
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{tmp_path}/hub/data/nginx:/etc/nginx/conf.d:ro",
            "nginx:1.28-alpine",
            "nginx",
            "-t",
        ],
        check=True,
    )


def test_explicit_plugin_selection_skips_other_deployments(tmp_path):
    result = generate(
        tmp_path,
        HUB_PLUGINS_ENABLED=" favicon, gatus ",
        LOCALAI_API_KEY="",
        SONIC_CHANNEL__AUTH_PASSWORD="",
    )
    assert result.returncode == 0, result.stderr
    assert {e["plugin"] for e in json.loads(result.stdout)} == {"favicon", "gatus"}
    services = json.loads((tmp_path / "hub/data/compose.json").read_text())["services"]
    assert set(services) == {"besticon", "favicon", "gatus", "gatus-config"}


@pytest.mark.parametrize("old_name", ["HUB_PROFILES", "HUB_PLUGINS"])
def test_replaced_selection_settings_fail_with_migration_message(tmp_path, old_name):
    result = generate(tmp_path, **{old_name: "proxy"})
    assert result.returncode != 0
    assert "HUB_PLUGINS_ENABLED" in result.stderr


@pytest.mark.parametrize("plugin", ["tailscale", "proxy"])
def test_network_plugins_run_independently(tmp_path, plugin):
    result = generate(tmp_path, HUB_PLUGINS_ENABLED=plugin)
    assert result.returncode == 0, result.stderr
    assert {e["plugin"] for e in json.loads(result.stdout)} == {plugin}
    services = json.loads((tmp_path / "hub/data/compose.json").read_text())["services"]
    assert set(services) == (
        {"tailscale"} if plugin == "tailscale" else {"proxy", "proxy-wireguard"}
    )
    if plugin == "tailscale":
        assert "TS_SERVE_CONFIG" not in services["tailscale"]["environment"]


def test_public_files_are_scoped_to_the_service(tmp_path):
    public = tmp_path / "hub/data/public/gatus"
    public.mkdir(parents=True)
    result = generate(tmp_path, HUB_PLUGINS_ENABLED="gatus,favicon")
    assert result.returncode == 0, result.stderr
    config = (tmp_path / "hub/data/nginx/default.conf").read_text()
    assert config.count("root /usr/share/nginx/public/gatus;") == 1
    assert "root /usr/share/nginx/public/favicon;" not in config
    assert "try_files $uri $uri.html @upstream;" in config
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{tmp_path}/hub/data/nginx:/etc/nginx/conf.d:ro",
            "nginx:1.28-alpine",
            "nginx",
            "-t",
        ],
        check=True,
    )
