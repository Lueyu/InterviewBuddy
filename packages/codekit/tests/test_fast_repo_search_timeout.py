"""Regression tests for fast_repo search deadline, skip-dir pathspecs, windowed redaction, and timeout headroom."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from codekit import fast_repo
from codekit.fast_repo import DEFAULT_TOOL_TIMEOUT_S, fast_grep_repo
from codekit.fast_repo_files import _ALL_SKIP_DIRS
from codekit.sources import LocalRepoSourceProvider


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")


def test_fast_grep_repo_excludes_skip_dirs_in_git_grep(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "skip_repo"
    _init_git_repo(repo)
    files = {
        "src/app.py": "ENGINE = 'ORM-free'\n",
        "src/dist.py": "FLAG = 'ORM-free'\n",
        "dist/bundle.py": "PACKED = 'ORM-free'\n",
        "node_modules/pkg/index.py": "DEP = 'ORM-free'\n",
        "PKG/DIST/nested.py": "NESTED = 'ORM-free'\n",
        "data/dump.json": '{"mode": "ORM-free"}\n',
    }
    for rel, body in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    captured_cmds: list[list[str]] = []
    real_run = subprocess.run

    def _spy_run(cmd: Any, *args: Any, **kwargs: Any):
        if isinstance(cmd, list) and "grep" in cmd:
            captured_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(fast_repo.subprocess, "run", _spy_run)
    res = fast_grep_repo(repo, "ORM-free")
    assert res["ok"] is True
    assert {m["path"] for m in res["matches"]} == {"src/app.py", "src/dist.py"}
    assert len(captured_cmds) == 1
    cmd_args = captured_cmds[0]
    for skip_dir in ("dist", "node_modules", "data", ".agent-runs"):
        assert skip_dir in _ALL_SKIP_DIRS
        assert any("exclude" in arg and f"/{skip_dir}/" in arg for arg in cmd_args), (
            f"missing exclude pathspec for {skip_dir} in {cmd_args}"
        )


def test_fast_grep_repo_respects_deadline_and_avoids_full_file_redaction(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "deadline_repo"
    _init_git_repo(repo)
    for idx in range(6):
        p = repo / "src" / f"mod_{idx}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"MODE = 'ORM-free-{idx}'\n", encoding="utf-8")

    clock = [100.0]
    checked_files: list[str] = []

    def _fake_monotonic() -> float:
        return clock[0]

    def _slow_allowed(path: Path) -> bool:
        checked_files.append(path.name)
        clock[0] += 5.0
        return True

    monkeypatch.setattr(fast_repo.time, "monotonic", _fake_monotonic)
    res = fast_grep_repo(repo, "ORM-free", timeout=2.0, allowed=_slow_allowed)
    assert res["ok"] is False
    assert res["error_code"] == "GREP_TIMEOUT"
    assert res["matches"] == []
    assert 1 <= len(checked_files) < 6

    # Large matched file must NOT run full-file redact_source on all 400KB just to verify line 1.
    big_repo = tmp_path / "big_repo"
    _init_git_repo(big_repo)
    big_body = (
        "MODE = 'ORM-free'\n"
        + ("def noop(x):\n    return x + 1\n" * 14000)
        + 'API_KEY = "sk-1234567890abcdefghijklmnop"\n'
    )
    (big_repo / "src").mkdir()
    (big_repo / "src" / "large.py").write_text(big_body, encoding="utf-8")

    redacted_lengths: list[int] = []
    real_redact = fast_repo.redact_source

    def _spy_redact(text: str) -> str:
        redacted_lengths.append(len(text))
        return real_redact(text)

    monkeypatch.setattr(fast_repo.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(fast_repo, "redact_source", _spy_redact)
    big_res = fast_grep_repo(big_repo, "ORM-free")
    assert big_res["ok"] is True
    assert len(big_res["matches"]) == 1
    assert big_res["matches"][0]["path"] == "src/large.py"
    assert big_res["matches"][0]["line"] == 1
    assert redacted_lengths and max(redacted_lengths) < 4096


def test_local_repo_source_provider_timeout_headroom_and_error_propagation(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "provider_repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 'ORM-free'\n", encoding="utf-8")

    captured: dict[str, Any] = {}

    def _fake_grep(root: Any, query: str, **kwargs: Any) -> dict[str, Any]:
        captured["root"] = root
        captured["query"] = query
        captured.update(kwargs)
        return {"ok": False, "error_code": "GREP_TIMEOUT", "message": "search timed out", "matches": []}

    monkeypatch.setattr(fast_repo, "fast_grep_repo", _fake_grep)

    def _pred(p: Path) -> bool:
        return p.name != "secret.py"

    res = LocalRepoSourceProvider(repo).search_text(query="ORM-free", allowed=_pred)
    assert captured["timeout"] <= DEFAULT_TOOL_TIMEOUT_S == 15.0
    assert captured["allowed"] is _pred
    assert res["ok"] is False
    assert res["error_code"] == "GREP_TIMEOUT"
    assert res["matches"] == []


def test_windowed_redaction_catches_multiline_secrets_and_non_git_timeout(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "sec_repo"
    _init_git_repo(repo)
    pem_lines = ["-----BEGIN RSA PRIVATE KEY-----"]
    pem_lines.extend(f"MIIELongPemSecretBody{i:04d}AAAA" for i in range(68))
    pem_lines.append("-----END RSA PRIVATE KEY-----")
    (repo / "pem_mod.py").write_text(
        "\n".join(pem_lines) + "\nMODE = 'ORM-free'\n",
        encoding="utf-8",
    )
    (repo / "cfg.yaml").write_text(
        "service: demo\napi_key:\n  yaml_win_secret_888\n",
        encoding="utf-8",
    )
    (repo / "auth.py").write_text(
        'API_KEY = "sk-11112222333344445555"\n'
        'password =\n\n"blank_gap_secret_999"\n'
        "header = '''Bearer\n  bearer_tok_1234567890abcdef'''\n",
        encoding="utf-8",
    )

    for leaked_needle in (
        "MIIELongPemSecretBody0035",
        "-----END RSA PRIVATE KEY-----",
        "yaml_win_secret_888",
        "blank_gap_secret_999",
        "bearer_tok_1234567890abcdef",
        "sk-11112222333344445555",
    ):
        assert fast_grep_repo(repo, leaked_needle)["matches"] == [], f"leaked {leaked_needle}"

    ok_hits = fast_grep_repo(repo, "ORM-free")["matches"]
    assert len(ok_hits) == 1 and ok_hits[0]["path"] == "pem_mod.py"

    key_hits = fast_grep_repo(repo, "API_KEY")["matches"]
    assert any(m["path"] == "auth.py" and "[REDACTED]" in m["snippet"] and "sk-1111" not in m["snippet"] for m in key_hits)

    # Non-git python_scan timeout must return explicit GREP_TIMEOUT, never ok=True with [].
    nongit = tmp_path / "nongit_repo"
    nongit.mkdir()
    (nongit / "a.py").write_text("x = 1\n", encoding="utf-8")
    (nongit / "b.py").write_text("x = 2\n", encoding="utf-8")
    tick = [10.0]

    def _expiring_monotonic() -> float:
        val = tick[0]
        tick[0] += 5.0
        return val

    monkeypatch.setattr(fast_repo.time, "monotonic", _expiring_monotonic)
    ng_res = fast_grep_repo(nongit, "x", timeout=1.0)
    assert ng_res["ok"] is False
    assert ng_res["error_code"] == "GREP_TIMEOUT"
    assert ng_res["matches"] == []
