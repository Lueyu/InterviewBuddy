"""Authoritative deployment probe and reverse-proxy contracts, without Docker or Git writes."""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "agent"))

import candidate_delivery as delivery  # noqa: E402


def test_personal_compose_health_uses_readiness_before_worker():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    probe = services["server"]["healthcheck"]
    assert probe["test"][-1] == "http://127.0.0.1:8000/readyz"
    assert probe["timeout"] == "3s"
    assert services["worker"]["depends_on"]["server"]["condition"] == "service_healthy"


def test_preview_probes_careerpilot_readiness_and_preserves_squabble():
    assert delivery.PROJECTS["careerpilot"][3] == "/readyz"
    assert delivery.PROJECTS["squabble"] == ("docker-compose.demo.yml", "app", 3000, "/api/health", "Squabble")
    for path in ("/healthz", "/readyz"):
        assert f"location = {path} {{ proxy_pass http://server:8000; }}" in delivery.NGINX


def test_local_web_nginx_exposes_exact_probe_routes():
    nginx = (ROOT / "web/nginx.local.conf").read_text(encoding="utf-8")
    for path in ("/healthz", "/readyz"):
        block = nginx.split(f"location = {path} {{", 1)[1].split("}", 1)[0]
        assert "set $api_backend server:8000;" in block
        assert "proxy_pass http://$api_backend;" in block
        assert "try_files" not in block
