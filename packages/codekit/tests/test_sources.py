"""Tests for codekit.sources: CodeSourceProvider, LocalRepoSourceProvider, EphemeralUploadProvider, and redaction."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from codekit.sources import (
    CodeSourceProvider,
    EphemeralUploadProvider,
    LocalRepoSourceProvider,
    is_safe_source_path,
    redact_source,
    redact_value,
)


def test_safe_source_path_and_redaction_preserves_lines():
    assert is_safe_source_path("src/app.py") is True
    assert is_safe_source_path("README.md") is True
    assert is_safe_source_path(".env") is False
    assert is_safe_source_path(".env.production") is False
    assert is_safe_source_path("../escape.py") is False
    assert is_safe_source_path("node_modules/pkg/index.js") is False
    assert is_safe_source_path("secrets/token.txt") is False

    raw = (
        'OPENAI_API_KEY="sk-1234567890abcdefghijklmnop"\n'
        "def ok():\n"
        "    return 42\n"
        'GITHUB_TOKEN="ghp_1234567890abcdefghijklmnop"\n'
    )
    redacted = redact_source(raw)
    assert len(redacted.splitlines()) == len(raw.splitlines())
    assert "sk-1234567890" not in redacted
    assert "ghp_1234567890" not in redacted
    assert "[REDACTED]" in redacted
    assert "def ok():" in redacted

    obj = {"api_key": "raw-val", "nested": ["sk-abcdefghijklmnopqrstuvwxyz1234"]}
    safe_obj = redact_value(obj)
    assert safe_obj["api_key"] == "[REDACTED]"
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in safe_obj["nested"][0]

    # Python type annotations containing `tokens: int` must NOT corrupt subsequent lines or class fields
    py_code = (
        "class BudgetSpec:\n"
        "    tokens: int\n"
        "    api_key: str = 'raw-secret-literal-999'\n"
        "def execute_step(tokens: int) -> str:\n"
        "    if not check_budget(tokens, 4096):\n"
        "        return 'budget_exceeded'\n"
        "    return 'ok'\n"
    )
    redacted_py = redact_source(py_code)
    assert "    tokens: int" in redacted_py
    assert "if not check_budget(tokens, 4096):" in redacted_py
    assert "raw-secret-literal-999" not in redacted_py
    assert len(redacted_py.splitlines()) == len(py_code.splitlines())

    # Inline JS/TS object literals & YAML multiline colon secrets MUST still be redacted
    ts_code = 'const cfg = { api_key: "my-ts-secret-999", auth_token: "tok-999" };\n'
    redacted_ts = redact_source(ts_code)
    assert "my-ts-secret-999" not in redacted_ts
    assert "tok-999" not in redacted_ts
    assert "[REDACTED]" in redacted_ts

    yaml_code = "service:\n  api_key:\n    my-yaml-multiline-secret-999\n  name: demo\n"
    redacted_yaml = redact_source(yaml_code)
    assert "my-yaml-multiline-secret-999" not in redacted_yaml
    assert "name: demo" in redacted_yaml
    assert len(redacted_yaml.splitlines()) == len(yaml_code.splitlines())


def test_redact_source_preserves_token_budget_counters_while_redacting_real_secrets():
    code = (
        "DEFAULT_OUTER_MAX_TOTAL_TOKENS = 256_000\n"
        "@dataclass(frozen=True)\n"
        "class TurnFuse:\n"
        "    max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS\n"
        "    prompt_tokens: int = 4096\n"
        "    token_budget: int = 120_000\n"
        "    fencing_token: int = 7\n"
        "    stats = {'cached_tokens': 9984, 'completion_tokens': 607, 'api_token': 'secret-tok-123'}\n"
        '    access_token = "live-access-secret-999"\n'
        '    max_tokens = "sk-1234567890abcdefghijklmnop"\n'
    )
    redacted = redact_source(code)
    assert "DEFAULT_OUTER_MAX_TOTAL_TOKENS = 256_000" in redacted
    assert "max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS" in redacted
    assert "prompt_tokens: int = 4096" in redacted
    assert "token_budget: int = 120_000" in redacted
    assert "fencing_token: int = 7" in redacted
    assert "'cached_tokens': 9984" in redacted
    assert "'completion_tokens': 607" in redacted
    assert "secret-tok-123" not in redacted
    assert "live-access-secret-999" not in redacted
    assert "sk-1234567890" not in redacted
    assert len(redacted.splitlines()) == len(code.splitlines())

    obj = redact_value({
        "max_total_tokens": 256_000,
        "cached_tokens": 10496,
        "token_delta": 512,
        "api_token": "tok-secret",
        "access_token": "acc-secret",
    })
    assert obj["max_total_tokens"] == 256_000
    assert obj["cached_tokens"] == 10496
    assert obj["token_delta"] == 512
    assert obj["api_token"] == "[REDACTED]"
    assert obj["access_token"] == "[REDACTED]"


def test_redact_source_security_regressions_same_line_plurals_escapes_and_redos():
    import time

    # P0-1: non-secret counter earlier on the same line MUST NOT suppress redacting a real secret later on that line
    same_line_cases = (
        'call_llm(max_tokens=1024, api_key="secret-same-line-1")\n'
        'prompt_tokens = 100; access_token = "secret-same-line-2"\n'
        'max_total_tokens: int = 1000; password = "secret-same-line-3"\n'
        '{"prompt_tokens": 128, "api_key": "secret-same-line-4"}\n'
    )
    redacted_same = redact_source(same_line_cases)
    assert "max_tokens=1024" in redacted_same
    assert "prompt_tokens = 100" in redacted_same
    assert "max_total_tokens: int = 1000" in redacted_same
    assert '"prompt_tokens": 128' in redacted_same
    for i in range(1, 5):
        assert f"secret-same-line-{i}" not in redacted_same
    assert len(redacted_same.splitlines()) == len(same_line_cases.splitlines())

    # P0-2: plural/singular credential names MUST NOT be exempted by token-counter allowlist
    cred_code = (
        'auth_tokens = ["tok-secret-a", "tok-secret-b"]\n'
        'access_tokens = ["acc-secret-c"]\n'
        'api_tokens = ["api-secret-d"]\n'
        'refresh_tokens = ["ref-secret-e"]\n'
        'cached_token = "cached-secret-f"\n'
        'raw_token = "raw-secret-g"\n'
        "auth_tokens:\n"
        "  - yaml-tok-secret-h\n"
    )
    redacted_cred = redact_source(cred_code)
    for marker in ("tok-secret-a", "tok-secret-b", "acc-secret-c", "api-secret-d", "ref-secret-e", "cached-secret-f", "raw-secret-g", "yaml-tok-secret-h"):
        assert marker not in redacted_cred

    cred_dict = redact_value({
        "auth_tokens": ["tok-secret-a"],
        "access_tokens": ["acc-secret-c"],
        "api_tokens": ["api-secret-d"],
        "refresh_tokens": ["ref-secret-e"],
        "cached_token": "cached-secret-f",
        "raw_token": "raw-secret-g",
        "cached_tokens": 4096,
        "completion_tokens": 256,
    })
    for k in ("auth_tokens", "access_tokens", "api_tokens", "refresh_tokens", "cached_token", "raw_token"):
        assert cred_dict[k] == "[REDACTED]"
    assert cred_dict["cached_tokens"] == 4096
    assert cred_dict["completion_tokens"] == 256

    # P1-1: escaped quotes, unquoted commas, string concatenation in colon syntax must be fully redacted
    tricky_colon = (
        '{"api_key": "abc\\"def-secret-esc"}\n'
        "password: foo,bar_secret_comma\n"
        'api_key: "part1_sec" + "part2_sec"\n'
    )
    redacted_tricky = redact_source(tricky_colon)
    for marker in ("def-secret-esc", "bar_secret_comma", "part1_sec", "part2_sec"):
        assert marker not in redacted_tricky
    assert len(redacted_tricky.splitlines()) == len(tricky_colon.splitlines())

    # P2-7: pathological adversarial token-like input must not exhibit quadratic ReDoS
    adversarial = '"' + ("token" * 2000) + "\n"
    t0 = time.perf_counter()
    redact_source(adversarial)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert elapsed_ms < 200, f"redact_source ReDoS regression: {elapsed_ms:.1f}ms"


def test_local_repo_source_provider_primitives_and_symlink_safety(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("secret=1", encoding="utf-8")
    (repo / ".env").write_text("API_KEY=sk-1234567890abcdefghijklmnop", encoding="utf-8")
    (repo / "src" / "main.py").write_text(
        'API_KEY = "sk-1234567890abcdefghijklmnop"\n'
        "class Engine:\n"
        "    def run(self, item: str) -> int:\n"
        "        return len(item)\n\n"
        "def helper(x: int) -> int:\n"
        "    return x + 1\n",
        encoding="utf-8",
    )
    (repo / "src" / "handler.ts").write_text(
        "export async function handleTurn(req: Request): Promise<void> {\n"
        "  return;\n"
        "}\n",
        encoding="utf-8",
    )

    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 'outside'\n", encoding="utf-8")
    link = repo / "src" / "escape.py"
    try:
        os.symlink(outside, link)
    except OSError:
        pass

    provider = LocalRepoSourceProvider(repo)
    assert isinstance(provider, CodeSourceProvider)

    tree = provider.list_tree(limit=50)
    assert tree["ok"] is True
    paths = [e["path"] for e in tree["entries"]]
    assert "src/main.py" in paths
    assert "src/handler.ts" in paths
    assert ".env" not in paths
    assert ".git/config" not in paths
    assert "src/escape.py" not in paths

    skels = provider.read_skeletons(paths=["src/main.py", "src/handler.ts"])
    assert skels["ok"] is True
    py_skel = next(s for s in skels["skeletons"] if s["path"] == "src/main.py")
    assert any(sym["name"] == "Engine" and "run" in sym["methods"] for sym in py_skel["symbols"])
    assert any(sym["name"] == "helper" for sym in py_skel["symbols"])
    ts_skel = next(s for s in skels["skeletons"] if s["path"] == "src/handler.ts")
    assert any(sym["name"] == "handleTurn" for sym in ts_skel["symbols"])

    slices = provider.read_slices(slices=[{"path": "src/main.py", "start_line": 1, "end_line": 4}])
    assert slices["ok"] is True
    sl = slices["slices"][0]
    assert sl["found"] is True
    assert "1: " in sl["content"] and "4: " in sl["content"]
    assert "sk-1234567890" not in sl["content"]
    assert "[REDACTED]" in sl["content"]

    with pytest.raises(ValueError):
        provider.read_slices(slices=[{"path": "src/main.py", "start_line": 1, "end_line": 200}])
    with pytest.raises(ValueError):
        provider.read_slices(slices=[{"path": "../outside.py", "start_line": 1, "end_line": 2}])

    hits = provider.search_text(query="helper")
    assert hits["ok"] is True
    assert any(m["path"] == "src/main.py" and "helper" in m["excerpt"] for m in hits["matches"])

    secret_hits = provider.search_text(query="API_KEY")
    assert secret_hits["ok"] is True
    assert all("sk-1234567890" not in m["excerpt"] for m in secret_hits["matches"])

    # Searching for a raw secret value must never act as a secret oracle.
    raw_secret_hits = provider.search_text(query="sk-1234567890")
    assert raw_secret_hits["ok"] is True
    assert raw_secret_hits["matches"] == []

    # Multi-line PEM private key, multi-line YAML secret, and [REDACTED] oracle resistance (both git & non-git).
    from codekit.fast_repo import fast_grep_repo

    (repo / "src" / "creds_sample.yaml").write_text(
        "service: demo\napi_key:\n  yaml_multiline_secret_xyz\npassword = \"red_secret_value\"\n",
        encoding="utf-8",
    )
    (repo / "src" / "pem_sample.py").write_text(
        "CERT = '''\n-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAsecretbodyline12345\n-----END RSA PRIVATE KEY-----\n'''\n"
        "NOTE = 'documentation mentions [REDACTED] marker'\n",
        encoding="utf-8",
    )
    assert provider.search_text(query="MIIEpAIBAAKCAQEA")["matches"] == []
    assert provider.search_text(query="yaml_multiline_secret_xyz")["matches"] == []
    assert provider.search_text(query="red_secret_value")["matches"] == []
    # Literal substring of "[REDACTED]" must not oracle a secret containing "red" on a redacted line.
    red_hits = [m for m in provider.search_text(query="red")["matches"] if m["path"] == "src/creds_sample.yaml"]
    assert red_hits == []
    # Regex alternation against REDACTED must not oracle sk-1234567890.
    rx_hits = fast_grep_repo(repo, r"REDACTED|sk-1234567890", is_regex=True)["matches"]
    assert all(m["path"] != "src/main.py" for m in rx_hits)
    # Non-secret line literally mentioning [REDACTED] still matches normally.
    assert any(m["path"] == "src/pem_sample.py" and "documentation mentions" in m["snippet"] for m in rx_hits)

    # Also verify Engine 1 (git grep) against multi-line PEM/YAML secrets and [REDACTED] oracle.
    import subprocess

    git_repo = tmp_path / "git_sec_repo"
    git_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(git_repo)], check=True)
    (git_repo / "cfg.yaml").write_text(
        "service: demo\napi_key:\n  yaml_git_secret_999\npassword = \"red_git_secret\"\n",
        encoding="utf-8",
    )
    (git_repo / "key.py").write_text(
        "PEM = '''\n-----BEGIN PRIVATE KEY-----\nMIIEGitSecretBody99999\n-----END PRIVATE KEY-----\n'''\n"
        "API_KEY = 'sk-9876543210abcdef9876'\n",
        encoding="utf-8",
    )
    git_provider = LocalRepoSourceProvider(git_repo)
    assert git_provider.search_text(query="MIIEGitSecretBody99999")["matches"] == []
    assert git_provider.search_text(query="yaml_git_secret_999")["matches"] == []
    assert git_provider.search_text(query="red")["matches"] == []
    assert fast_grep_repo(git_repo, r"REDACTED|sk-9876543210", is_regex=True)["matches"] == []
    assert any(m["path"] == "key.py" and "[REDACTED]" in m["excerpt"] for m in git_provider.search_text(query="API_KEY")["matches"])

    # Temporary pytest-of-* directories must be skipped.
    assert is_safe_source_path("server/pytest-of-97956/pytest-0/app/db.py") is False


def test_ephemeral_upload_provider_implements_four_primitives():
    files = {
        "app/worker.py": "def process_job(job_id: int) -> bool:\n    return job_id > 0\n",
        ".env": "SECRET=abc",
        "docs/readme.md": "# Worker\nHandles background jobs.\n",
    }
    provider = EphemeralUploadProvider(files)
    assert isinstance(provider, CodeSourceProvider)
    tree = provider.list_tree()
    assert [e["path"] for e in tree["entries"]] == ["app/worker.py", "docs/readme.md"]
    skels = provider.read_skeletons(paths=["app/worker.py"])
    assert skels["skeletons"][0]["symbols"][0]["name"] == "process_job"
    slices = provider.read_slices(slices=[{"path": "app/worker.py", "start_line": 1, "end_line": 2}])
    assert "process_job" in slices["slices"][0]["content"]
    hits = provider.search_text(query="background jobs")
    assert hits["matches"][0]["path"] == "docs/readme.md"
