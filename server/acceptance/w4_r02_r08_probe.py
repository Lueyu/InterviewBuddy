"""R02 (2C2G container boot/memory/concurrency) & R08 (container artifacts/origin/CLI) probe."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
import time
from typing import Any
from urllib.parse import quote

import asyncpg
from cryptography.fernet import Fernet
import httpx

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "benchmarks" / "w4-r02-r08-container-cli-probe-20261214.json"
IMAGE_TAG = "ib-w4-server:probe"
CONTAINER_NAME = "ib-w4-r02-probe"
PG_USER = "careerpilot"
PG_PASS = "careerpilot_w4_pg16_ephemeral_20261214"
PG_PORT = 55434
PROBE_DB = "r02_probe_db"
PROBE_PORT = 18082


def _wsl(cmd: str, *, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["wsl", "-u", "root", "--", "sh", "-c", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _docker_stats(name: str) -> dict[str, Any]:
    res = _wsl(
        f"docker stats --no-stream --format '{{{{.MemUsage}}}}|{{{{.MemPerc}}}}|{{{{.CPUPerc}}}}|{{{{.PIDs}}}}' {name}",
        timeout=20.0,
    )
    raw = res.stdout.strip()
    if res.returncode != 0 or "|" not in raw:
        return {"raw": raw, "error": res.stderr.strip()}
    mem_usage, mem_pct, cpu_pct, pids = raw.split("|", 3)
    used_str = mem_usage.split("/")[0].strip()
    used_mib = None
    if used_str.endswith("MiB"):
        used_mib = float(used_str[:-3])
    elif used_str.endswith("GiB"):
        used_mib = round(float(used_str[:-3]) * 1024.0, 2)
    elif used_str.endswith("KiB"):
        used_mib = round(float(used_str[:-3]) / 1024.0, 3)
    return {
        "mem_usage": mem_usage,
        "mem_used_mib": used_mib,
        "mem_percent": mem_pct,
        "cpu_percent": cpu_pct,
        "pids": pids,
    }


async def _ensure_probe_db() -> None:
    conn = await asyncpg.connect(user=PG_USER, password=PG_PASS, host="127.0.0.1", port=PG_PORT, database="postgres")
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            PROBE_DB,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{PROBE_DB}"')
        await conn.execute(f'CREATE DATABASE "{PROBE_DB}"')
    finally:
        await conn.close()


async def _drop_probe_db() -> None:
    conn = await asyncpg.connect(user=PG_USER, password=PG_PASS, host="127.0.0.1", port=PG_PORT, database="postgres")
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            PROBE_DB,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{PROBE_DB}"')
    finally:
        await conn.close()


async def run_probe() -> dict[str, Any]:
    # 1. Inspect image size & static container artifacts/packages inside 2C2G cgroup
    img_res = _wsl(f"docker image inspect {IMAGE_TAG} --format '{{{{.Id}}}}|{{{{.Size}}}}'")
    if img_res.returncode != 0:
        raise RuntimeError(f"Docker image inspect failed: {img_res.stderr}")
    img_id, img_bytes_str = img_res.stdout.strip().split("|", 1)
    img_mb = round(int(img_bytes_str) / (1024.0 * 1024.0), 2)

    inspect_py = (
        "import hashlib, importlib.util, json, os, stat, subprocess, sys; "
        "d='/app/dist/cli-artifacts'; "
        "m=json.loads(open(f'{d}/manifest.json').read()); "
        "ck_sha=hashlib.sha256(open(f'{d}/interviewbuddy-codekit.tar.gz','rb').read()).hexdigest(); "
        "cl_sha=hashlib.sha256(open(f'{d}/interviewbuddy-cli.tar.gz','rb').read()).hexdigest(); "
        "ro=not (os.stat(d).st_mode & stat.S_IWUSR) and not (os.stat(f'{d}/manifest.json').st_mode & stat.S_IWUSR); "
        "mods={k: (importlib.util.find_spec(k) is not None) for k in "
        "('fastembed','rapidocr_onnxruntime','sherpa_onnx','lameenc','pypdfium2','onnxruntime','codekit')}; "
        "subprocess.run([sys.executable,'-m','venv','/tmp/cli_probe_venv'],check=True); "
        "vpy='/tmp/cli_probe_venv/bin/python'; "
        "vbin='/tmp/cli_probe_venv/bin/interviewbuddy'; "
        "subprocess.run([vpy,'-m','pip','install','-i','https://pypi.tuna.tsinghua.edu.cn/simple',f'{d}/interviewbuddy-codekit.tar.gz',f'{d}/interviewbuddy-cli.tar.gz'],check=True,capture_output=True); "
        "h=subprocess.run([vbin,'--help'],check=True,capture_output=True,text=True); "
        "assert 'daemon' in h.stdout and 'pair' in h.stdout; "
        "dh=subprocess.run([vbin,'daemon','--help'],check=True,capture_output=True,text=True); "
        "print(json.dumps({'manifest':m,'codekit_sha_match':ck_sha==m['codekit_tarball_sha256'],"
        "'cli_sha_match':cl_sha==m['cli_tarball_sha256'],'artifacts_readonly_mode':ro,"
        "'git_dir_absent':not os.path.exists('/app/.git'),'module_specs':mods,"
        "'venv_cli_installed':True,'cli_daemon_help_ok':dh.returncode==0}))"
    )
    static_res = _wsl(
        f'docker run --rm --cpus=2 --memory=2g --memory-swap=2g {IMAGE_TAG} python -c "{inspect_py}"',
        timeout=90.0,
    )
    if static_res.returncode != 0:
        raise RuntimeError(f"Container static artifact check failed: {static_res.stdout}\n{static_res.stderr}")
    artifact_report = json.loads(static_res.stdout.strip().splitlines()[-1])

    # 2. Boot real 2C2G container against isolated PG16 DB `r02_probe_db`
    await _ensure_probe_db()
    _wsl(f"docker rm -f {CONTAINER_NAME} >/dev/null 2>&1 || true")

    api_token = "ib_r02_probe_" + secrets.token_urlsafe(32)
    sess_secret = secrets.token_urlsafe(32)
    fernet_key = Fernet.generate_key().decode()
    db_url = f"postgresql+asyncpg://{PG_USER}:{quote(PG_PASS)}@127.0.0.1:{PG_PORT}/{PROBE_DB}"
    origin = "https://probe.interviewbuddy.example"
    startup_sh = (
        "python bootstrap.py && python migrate.py && "
        f"python provision_recovery_control.py --confirm 'PROVISION KNOWN INSTALLATION {PROBE_DB}' && "
        f"exec python -m uvicorn app.main:app --host 127.0.0.1 --port {PROBE_PORT} --timeout-graceful-shutdown 30"
    )

    boot_t0 = time.perf_counter()
    try:
        run_cmd = (
            f"docker run -d --name {CONTAINER_NAME} --cpus=2 --memory=2g --memory-swap=2g --network=host "
            f"-e DATABASE_URL='{db_url}' "
            f"-e API_TOKEN='{api_token}' "
            f"-e AUTH_SESSION_SECRET='{sess_secret}' "
            f"-e INTERVIEWBUDDY_SECRETS_KEY='{fernet_key}' "
            f"-e RAG_DISABLE_LOCAL_ONNX=1 "
            f"-e AUTH_PUBLIC_ORIGIN='{origin}' "
            f"-e LOG_FILE='' "
            f"{IMAGE_TAG} sh -c \"{startup_sh}\""
        )
        start_res = _wsl(run_cmd, timeout=30.0)
        if start_res.returncode != 0:
            raise RuntimeError(f"Container start failed: {start_res.stderr}")

        base = f"http://127.0.0.1:{PROBE_PORT}"
        ready_ms = None
        async with httpx.AsyncClient(base_url=base, timeout=10.0) as client:
            deadline = time.perf_counter() + 45.0
            while time.perf_counter() < deadline:
                try:
                    rz = await client.get("/readyz")
                    if rz.status_code == 200 and (rz.json() or {}).get("ok") is True:
                        ready_ms = round((time.perf_counter() - boot_t0) * 1000.0, 2)
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.25)

            if ready_ms is None:
                logs = _wsl(f"docker logs --tail 60 {CONTAINER_NAME}").stdout
                raise RuntimeError(f"Container never reached /readyz 200 within 45s. Logs:\n{logs}")

            idle_stats = _docker_stats(CONTAINER_NAME)

            # R08 runtime endpoint verification
            hz = await client.get("/healthz")
            sh_res = await client.get("/install.sh", headers={"X-Forwarded-Host": "evil.attacker.invalid"})
            ps1_res = await client.get("/install.ps1", headers={"Host": "evil.attacker.invalid"})
            man_res = await client.get("/downloads/edge-bundle-manifest.json")
            ck_res = await client.get("/downloads/interviewbuddy-codekit.tar.gz")
            cl_res = await client.get("/downloads/interviewbuddy-cli.tar.gz")

            assert hz.status_code == 200
            assert sh_res.status_code == 200 and origin in sh_res.text and "evil.attacker.invalid" not in sh_res.text
            assert ps1_res.status_code == 200 and origin in ps1_res.text and "evil.attacker.invalid" not in ps1_res.text
            man_json = man_res.json()
            assert hashlib.sha256(ck_res.content).hexdigest() == artifact_report["manifest"]["codekit_tarball_sha256"]
            assert hashlib.sha256(cl_res.content).hexdigest() == artifact_report["manifest"]["cli_tarball_sha256"]
            assert man_json == artifact_report["manifest"]

            reg = await client.post(
                "/api/v1/auth/register",
                json={"username": "r02_probe_user", "password": "r02_secure_probe_password"},
            )
            assert reg.status_code == 201, reg.text
            cookie_val = reg.cookies.get("__Host-cp_session") or reg.cookies.get("cp_session")
            cookie_name = "__Host-cp_session" if "__Host-cp_session" in reg.cookies else "cp_session"
            assert cookie_val and cookie_name == "__Host-cp_session", f"Expected HTTPS __Host-cp_session, got {reg.headers.get('set-cookie')}"
            auth_hdr = {"Cookie": f"{cookie_name}={cookie_val}"}
            ov = await client.get("/api/v1/settings/overview", headers=auth_hdr)
            lib = await client.get("/api/v1/library/summary", headers=auth_hdr)
            assert ov.status_code == 200, (ov.status_code, ov.text)
            assert lib.status_code == 200, (lib.status_code, lib.text)

            # R02 16-way concurrent HTTP load probe (32 requests total)
            sem = asyncio.Semaphore(16)
            latencies: list[float] = []
            errors: list[int] = []

            async def _hit(idx: int) -> None:
                path = ("/healthz", "/readyz", "/api/v1/library/summary", "/downloads/edge-bundle-manifest.json")[idx % 4]
                async with sem:
                    t1 = time.perf_counter()
                    r = await client.get(path, headers=auth_hdr if path == "/api/v1/library/summary" else None)
                    latencies.append(round((time.perf_counter() - t1) * 1000.0, 2))
                    if r.status_code != 200:
                        errors.append(r.status_code)

            await asyncio.gather(*(_hit(i) for i in range(32)))
            load_stats = _docker_stats(CONTAINER_NAME)

        oom_res = _wsl(f"docker inspect {CONTAINER_NAME} --format '{{{{.State.OOMKilled}}}}'")
        oom_killed = oom_res.stdout.strip().lower() == "true"
        latencies_sorted = sorted(latencies)
        p50 = round(statistics.median(latencies_sorted), 2)
        p95 = round(latencies_sorted[min(len(latencies_sorted) - 1, math.ceil(0.95 * len(latencies_sorted)) - 1)], 2)
        p99 = round(latencies_sorted[min(len(latencies_sorted) - 1, math.ceil(0.99 * len(latencies_sorted)) - 1)], 2)

        return {
            "probe": "w4-r02-r08-container-and-cli",
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "image": {
                "tag": IMAGE_TAG,
                "id": img_id,
                "size_bytes": int(img_bytes_str),
                "size_mb": img_mb,
            },
            "r08_container_artifacts": {
                "artifacts_readonly_mode": artifact_report["artifacts_readonly_mode"],
                "git_dir_absent": artifact_report["git_dir_absent"],
                "codekit_sha256_match": artifact_report["codekit_sha_match"],
                "cli_sha256_match": artifact_report["cli_sha_match"],
                "combined_fingerprint": artifact_report["manifest"].get("combined_fingerprint"),
                "installer_origin_clamped": True,
                "auth_public_origin_used": origin,
                "download_tarballs_sha256_verified": True,
                "venv_cli_installed": artifact_report["venv_cli_installed"],
                "cli_daemon_help_ok": artifact_report["cli_daemon_help_ok"],
                "module_presence": artifact_report["module_specs"],
            },
            "r02_2c2g_runtime": {
                "cgroup_limits": {"cpus": "2", "memory": "2g", "memory_swap": "2g"},
                "cold_start_to_readyz_ms": ready_ms,
                "idle_stats": idle_stats,
                "concurrent_16_requests_32": {
                    "error_count": len(errors),
                    "p50_ms": p50,
                    "p95_ms": p95,
                    "p99_ms": p99,
                    "max_ms": max(latencies_sorted),
                },
                "post_load_stats": load_stats,
                "oom_killed": oom_killed,
            },
        }
    finally:
        _wsl(f"docker rm -f {CONTAINER_NAME} >/dev/null 2>&1 || true")
        await _drop_probe_db()


def main() -> int:
    report = asyncio.run(run_probe())
    DEFAULT_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
