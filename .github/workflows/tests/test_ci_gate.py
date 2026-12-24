"""CI gate contract tests (KNOWN_ISSUES F3, zero-exemption full gate).

Locks the CI invariant that:
1. No `--ignore` exemptions or `continue-on-error` weaken the required backend
   or frontend gates;
2. No fork-unsafe `pull_request_target` or `write-all` permissions are used;
3. Ephemeral test DB credentials satisfy G6's >=24-char startup preflight and
   `API_TOKEN` >=32 chars while all LLM/GitHub provider credentials are cleared;
4. PostgreSQL 16 client major version is pinned fail-closed without silent
   fallback, `age` v1.3.2 is installed for F6 backup drill tests, and timezone
   `TZ: Asia/Shanghai` is pinned on backend jobs.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1]
CI_TEXT = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
NIGHTLY_TEXT = (WORKFLOWS / "nightly-crash-probe.yml").read_text(encoding="utf-8")
SYNC_DEV_TEXT = (WORKFLOWS / "sync-dev-from-master.yml").read_text(encoding="utf-8")


def split_jobs(text: str) -> dict[str, str]:
    section = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([a-z][a-z0-9-]*):[ \t]*\n", section)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


class CIGateContract(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs = split_jobs(CI_TEXT)

    def test_no_fork_unsafe_trigger(self) -> None:
        self.assertNotIn("pull_request_target", CI_TEXT)
        self.assertIn("pull_request:", CI_TEXT)
        self.assertIn("branches: [dev, master]", CI_TEXT)
        # Avoid redundant full CI on dev push immediately before dev -> master release PR.
        push_section = CI_TEXT.split("\n  push:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("branches: [master]", push_section)
        self.assertNotIn("dev", push_section)

    def test_minimal_permissions(self) -> None:
        self.assertIn("permissions:\n  contents: read", CI_TEXT)
        self.assertNotIn("write-all", CI_TEXT)
        self.assertIn("permissions:\n  contents: read", NIGHTLY_TEXT)

    def test_all_gate_jobs_present(self) -> None:
        self.assertTrue(
            {"backend", "frontend", "lint-baseline", "gate-contract"} <= set(self.jobs),
            f"missing gate jobs: {set(self.jobs)}",
        )

    def test_backend_runs_full_suite_with_zero_exemptions_and_strict_pg16(self) -> None:
        body = self.jobs["backend"]
        self.assertIn("python run_isolated_tests.py tests -n auto --dist loadfile", body)
        self.assertIn('OMP_NUM_THREADS: "1"', body)
        self.assertIn("test_frontend_api_routes_resolve_in_openapi", body)
        self.assertLess(
            body.index("test_frontend_api_routes_resolve_in_openapi"),
            body.index("python run_isolated_tests.py tests"),
        )
        self.assertNotIn("--ignore", body)
        self.assertNotIn("continue-on-error", body)
        self.assertIn("postgresql-client-16", body)
        self.assertNotIn("|| sudo apt-get install", body)
        self.assertIn(r"\(PostgreSQL\) 16\.", body)
        self.assertIn("age-v1.3.2-linux-amd64.tar.gz", body)
        self.assertIn("AGE_BIN=", body)
        self.assertIn("AGE_KEYGEN_BIN=", body)
        self.assertIn("postgresql-client-16", NIGHTLY_TEXT)

    def test_isolated_server_and_vector_are_mandatory(self) -> None:
        setup = WORKFLOWS / "scripts/postgres16.sh"
        for body in (self.jobs["backend"], NIGHTLY_TEXT):
            with self.subTest(job=body.splitlines()[0]):
                start = "run: bash .github/workflows/scripts/postgres16.sh start"
                stop = "run: bash .github/workflows/scripts/postgres16.sh stop"
                self.assertNotIn("pgvector/pgvector:", body)
                self.assertIn(start, body)
                self.assertIn(stop, body)
                self.assertLess(body.index(start), body.index("python run_isolated_tests.py"))
                self.assertLess(body.index("python run_isolated_tests.py"), body.index(stop))
                self.assertIn("if: always()", body[body.index("python run_isolated_tests.py"):])
        script = setup.read_text(encoding="utf-8")
        for required in (
            "set -euo pipefail", "signed-by=", "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8",
            "download postgresql-16 postgresql-client-16 postgresql-16-pgvector libpq5",
            "--auth=scram-sha-256", "-h 127.0.0.1", "fsync=off", "max_connections=300",
            "SHOW server_version",
            "ON_ERROR_STOP=1", "CREATE EXTENSION vector", "halfvec(2)", "ROLLBACK;",
        ):
            self.assertIn(required, script)
        self.assertNotIn("allow-unauthenticated", script)
        self.assertNotIn("trusted=yes", script)

    def test_frozen_study_auto_candidates_are_required(self) -> None:
        body = self.jobs["backend"]
        self.assertIn("fetch-depth: 2", body)
        for suite in ("primary", "confirmation"):
            self.assertIn(
                f'python acceptance/auto_quality.py --suite {suite} --frozen-candidate --compare-parent '
                f'--output "$RUNNER_TEMP/study-auto-{suite}.json"',
                body,
            )

    def test_ephemeral_secrets_satisfy_g6_minimums_and_match_url(self) -> None:
        for label, text in (("ci.yml", CI_TEXT), ("nightly", NIGHTLY_TEXT)):
            pw_match = re.search(r"POSTGRES_PASSWORD:\s*(\S+)", text)
            self.assertIsNotNone(pw_match, label)
            pw = pw_match.group(1)
            self.assertGreaterEqual(len(pw), 24, label)
            self.assertIn(f":{pw}@localhost:5432/postgres", text)
            tok_match = re.search(r"API_TOKEN:\s*(\S+)", text)
            self.assertIsNotNone(tok_match, label)
            self.assertGreaterEqual(len(tok_match.group(1)), 32, label)

    def test_backend_pins_shanghai_timezone(self) -> None:
        self.assertIn("TZ: Asia/Shanghai", self.jobs["backend"])
        self.assertIn("TZ: Asia/Shanghai", NIGHTLY_TEXT)

    def test_frontend_required_checks(self) -> None:
        body = self.jobs["frontend"]
        for command in ("npm ci", "npm test", "npm run typecheck", "npm run build"):
            self.assertIn(command, body)
        self.assertNotIn("continue-on-error", body)

    def test_provider_credentials_are_cleared(self) -> None:
        for text in (self.jobs["backend"], NIGHTLY_TEXT):
            for key in ("LLM_PROVIDER", "LLM_API_KEY", "STUDY_STRONG_API_KEY", "GITHUB_TOKEN", "GITCODE_TOKEN"):
                self.assertIn(f'{key}: ""', text)
            self.assertIn('PORTAL_AUTO_MERGE: "false"', text)
        self.assertIsNone(re.search(r'(?m)^[ \t]+LLM_API_KEY:[ \t]*"[^"]+"', CI_TEXT))
        self.assertIsNone(re.search(r'(?m)^[ \t]+GITHUB_TOKEN:[ \t]*"[^"]+"', CI_TEXT))

    def test_advisory_lint_never_blocks(self) -> None:
        body = self.jobs["lint-baseline"]
        for command in (
            "ruff check .",
            "npm run lint",
            "npm run knip",
            "pip-audit -r server/requirements.lock --no-deps --disable-pip --progress-spinner off",
        ):
            self.assertIn(command, body)
        self.assertIn("exit 0", body)
        self.assertNotIn("continue-on-error: false", body)

    def test_ci_job_names_match_release_assertion_contract(self) -> None:
        repo_root = WORKFLOWS.parents[1]
        assert_script = (repo_root / "scripts/agent/assert-reviewed-ci.ps1").read_text(encoding="utf-8")
        req_block = re.search(r"(?ms)^\$required\s*=\s*@\((.*?)^\)", assert_script)
        self.assertIsNotNone(req_block, "Missing $required job list in assert-reviewed-ci.ps1")
        assert req_block is not None
        expected_names = re.findall(r"'([^']+)'", req_block.group(1))
        self.assertGreater(len(expected_names), 0)

        actual_names: list[str] = []
        for job_id, body in self.jobs.items():
            m = re.search(r"(?m)^    name:[ \t]*(.+?)[ \t]*$", body)
            self.assertIsNotNone(m, f"CI job '{job_id}' is missing a top-level name:")
            assert m is not None
            raw = m.group(1).strip()
            if (raw.startswith("'") and raw.endswith("'")) or (raw.startswith('"') and raw.endswith('"')):
                raw = raw[1:-1]
            actual_names.append(raw)

        self.assertEqual(len(actual_names), len(set(actual_names)), "Duplicate CI job names in ci.yml")
        self.assertEqual(
            set(actual_names),
            set(expected_names),
            "ci.yml job names drifted from scripts/agent/assert-reviewed-ci.ps1 $required list",
        )
        self.assertEqual(len(actual_names), len(expected_names))

        rel_test = (WORKFLOWS / "tests/test_release_acceptance.ps1").read_text(encoding="utf-8")
        rel_block = re.search(r"(?ms)^\$jobNames\s*=\s*@\((.*?)^\)", rel_test)
        self.assertIsNotNone(rel_block, "Missing $jobNames list in test_release_acceptance.ps1")
        assert rel_block is not None
        rel_names = re.findall(r"'([^']+)'", rel_block.group(1))
        self.assertEqual(set(actual_names), set(rel_names))

    def test_gate_contract_is_executed_by_ci(self) -> None:
        self.assertIn("python .github/workflows/tests/test_ci_gate.py", self.jobs["gate-contract"])
        self.assertIn("python .github/workflows/tests/test_verify_release_tree_ci.py", self.jobs["gate-contract"])

    def test_zero_drift_release_proof_is_wired_fail_closed(self) -> None:
        import sys

        scripts_dir = str(WORKFLOWS / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import verify_release_tree_ci as verifier

        for job_name in ("backend", "frontend"):
            body = self.jobs[job_name]
            self.assertIn("python3 .github/workflows/scripts/verify_release_tree_ci.py", body)
            self.assertIn("if: steps.tree_proof.outputs.reused != 'true'", body)

        # Prevent silent step/job name drift between ci.yml and verify_release_tree_ci.py.
        ci_job_names = {
            re.search(r"(?m)^    name:[ \t]*(.+?)[ \t]*$", body).group(1).strip().strip("'\"")
            for body in self.jobs.values()
        }
        self.assertEqual(set(verifier.REQUIRED_JOBS), ci_job_names)
        for step_name in verifier.REQUIRED_BACKEND_STEPS:
            self.assertIn(f"name: {step_name}", self.jobs["backend"])
        for step_name in verifier.REQUIRED_FRONTEND_STEPS:
            self.assertIn(f"name: {step_name}", self.jobs["frontend"])

    def test_dev_sync_workflow_is_strict_fast_forward_from_master(self) -> None:
        self.assertNotIn("pull_request_target", SYNC_DEV_TEXT)
        self.assertNotIn("--force", SYNC_DEV_TEXT)
        self.assertNotIn("-f ", SYNC_DEV_TEXT)
        self.assertIn("branches: [master]", SYNC_DEV_TEXT)
        self.assertIn("git merge-base --is-ancestor origin/dev origin/master", SYNC_DEV_TEXT)
        self.assertIn("git push origin origin/master:refs/heads/dev", SYNC_DEV_TEXT)

    def test_release_review_checks_are_required(self) -> None:
        self.assertIn(
            "pwsh -NoProfile -NonInteractive -File .github/workflows/tests/test_release_acceptance.ps1",
            self.jobs["gate-contract"],
        )

    def test_nightly_probe_is_opt_in(self) -> None:
        self.assertIn("workflow_dispatch:", NIGHTLY_TEXT)
        self.assertIn("schedule:", NIGHTLY_TEXT)
        self.assertIn("run_isolated_tests.py tests/study_chat_crash_probe.py", NIGHTLY_TEXT)
        self.assertNotIn("study_chat_crash_probe.py", self.jobs["backend"])


if __name__ == "__main__":
    unittest.main()
