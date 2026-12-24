"""Offline unit tests for zero-drift dev -> master release tree CI proof."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
import urllib.error

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import verify_release_tree_ci as verifier  # noqa: E402

REPO = "Lueyu/InterviewBuddy"
BASE_SHA = "1" * 40
DEV_HEAD_SHA = "2" * 40
SRC_HEAD_SHA = "3" * 40
SRC_BASE_SHA = "4" * 40
TREE_SHA = "a" * 40
OTHER_TREE_SHA = "b" * 40
NOW = datetime(2026, 12, 24, 15, 0, 0, tzinfo=timezone.utc)


def _make_steps(names: tuple[str, ...], *, conclusion: str = "success") -> list[dict[str, str]]:
    return [{"name": n, "status": "completed", "conclusion": conclusion} for n in names]


def _make_fixture(
    *,
    pull_requests_on_run: list[dict] | None = None,
    head_tree: str = TREE_SHA,
    src_tree: str = TREE_SHA,
    merge_base: str = BASE_SHA,
    src_merge_base: str = SRC_BASE_SHA,
    ahead_by: int = 1,
    src_pr_created_hours_ago: float = 1.0,
    merged_hours_ago: float = 0.5,
    run_hours_ago: float = 0.7,
    run_conclusion: str = "success",
    backend_step_conclusion: str = "success",
    frontend_step_conclusion: str = "success",
    extra_newer_run: dict | None = None,
    drop_last_job: bool = False,
) -> dict[str, object]:
    src_pr_created = (NOW - timedelta(hours=src_pr_created_hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    merged_at = (NOW - timedelta(hours=merged_hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    run_created = (NOW - timedelta(hours=run_hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    run_id = 51595609728
    attempt = 2
    primary_run = {
        "id": run_id,
        "run_attempt": attempt,
        "name": "CI",
        "path": ".github/workflows/ci.yml",
        "event": "pull_request",
        "status": "completed",
        "conclusion": run_conclusion,
        "created_at": run_created,
        "head_sha": SRC_HEAD_SHA,
        "head_branch": "fix/cloud-voice-byok-sync",
        "head_repository": {"full_name": REPO},
        "pull_requests": (
            [{"number": 438, "head": {"sha": SRC_HEAD_SHA}, "base": {"sha": SRC_BASE_SHA}}]
            if pull_requests_on_run is None
            else pull_requests_on_run
        ),
    }
    runs = [primary_run]
    if extra_newer_run is not None:
        runs.append(extra_newer_run)

    jobs = []
    for name in verifier.REQUIRED_JOBS:
        steps = []
        if name == verifier.BACKEND_JOB_NAME:
            steps = _make_steps(verifier.REQUIRED_BACKEND_STEPS, conclusion=backend_step_conclusion)
        elif name == verifier.FRONTEND_JOB_NAME:
            steps = _make_steps(verifier.REQUIRED_FRONTEND_STEPS, conclusion=frontend_step_conclusion)
        jobs.append(
            {
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "head_sha": SRC_HEAD_SHA,
                "run_id": run_id,
                "run_attempt": attempt,
                "steps": steps,
            }
        )
    if drop_last_job:
        jobs = jobs[:-1]

    return {
        f"repos/{REPO}/git/commits/{DEV_HEAD_SHA}": {"tree": {"sha": head_tree}},
        f"repos/{REPO}/git/commits/{SRC_HEAD_SHA}": {"tree": {"sha": src_tree}},
        f"repos/{REPO}/compare/{BASE_SHA}...{DEV_HEAD_SHA}?per_page=1": {
            "merge_base_commit": {"sha": merge_base},
            "ahead_by": ahead_by,
        },
        f"repos/{REPO}/compare/{SRC_BASE_SHA}...{SRC_HEAD_SHA}?per_page=1": {
            "merge_base_commit": {"sha": src_merge_base},
            "ahead_by": 1,
        },
        f"repos/{REPO}/pulls?state=closed&base=dev&sort=updated&direction=desc&per_page=20": [
            {
                "number": 438,
                "created_at": src_pr_created,
                "merged_at": merged_at,
                "merge_commit_sha": DEV_HEAD_SHA,
                "head": {"sha": SRC_HEAD_SHA, "ref": "fix/cloud-voice-byok-sync", "repo": {"full_name": REPO}},
                "base": {"ref": "dev", "sha": SRC_BASE_SHA, "repo": {"full_name": REPO}},
            }
        ],
        f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SRC_HEAD_SHA}&event=pull_request&per_page=100": {
            "workflow_runs": runs
        },
        f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100": {
            "total_count": len(jobs),
            "jobs": jobs,
        },
    }


class VerifyReleaseTreeCITests(unittest.TestCase):
    def _run(self, routes: dict[str, object], **overrides) -> verifier.ProofResult:
        kwargs = dict(
            event_name="pull_request",
            repo=REPO,
            base_ref="master",
            head_ref="dev",
            base_repo=REPO,
            head_repo=REPO,
            base_sha=BASE_SHA,
            head_sha=DEV_HEAD_SHA,
            pr_body="Promotes dev to master.",
            force_full_ci=False,
            max_age_hours=24,
            now_utc=NOW,
            api_get=lambda path: routes[path],
            get_checked_out_tree=lambda: TREE_SHA,
        )
        kwargs.update(overrides)
        return verifier.verify_release_tree_proof(**kwargs)

    def test_allows_zero_drift_release_with_populated_pull_requests(self) -> None:
        res = self._run(_make_fixture())
        self.assertTrue(res.reused, res.reason)
        self.assertEqual(res.tree_sha, TREE_SHA)
        self.assertEqual(res.source_pr, 438)
        self.assertEqual(res.source_run_id, 51595609728)
        self.assertEqual(res.source_attempt, 2)

    def test_allows_zero_drift_release_when_github_clears_pull_requests_after_branch_delete(self) -> None:
        res = self._run(_make_fixture(pull_requests_on_run=[]))
        self.assertTrue(res.reused, res.reason)
        self.assertEqual(res.source_pr, 438)

    def test_rejects_force_full_ci_marker_in_pr_body(self) -> None:
        res = self._run(_make_fixture(), pr_body="Release notes\n[FORCE-FULL-CI]")
        self.assertFalse(res.reused)

    def test_rejects_non_release_pr_targeting_dev(self) -> None:
        res = self._run(_make_fixture(), base_ref="dev", head_ref="feat/something")
        self.assertFalse(res.reused)

    def test_rejects_fork_pr(self) -> None:
        res = self._run(_make_fixture(), head_repo="attacker/InterviewBuddy")
        self.assertFalse(res.reused)

    def test_rejects_diverged_dev_behind_master(self) -> None:
        res = self._run(_make_fixture(merge_base="9" * 40))
        self.assertFalse(res.reused)

    def test_rejects_merge_preview_tree_mismatch(self) -> None:
        res = self._run(_make_fixture(), get_checked_out_tree=lambda: OTHER_TREE_SHA)
        self.assertFalse(res.reused)

    def test_rejects_source_pr_tree_drift_from_concurrent_dev_merge(self) -> None:
        res = self._run(_make_fixture(src_tree=OTHER_TREE_SHA))
        self.assertFalse(res.reused)

    def test_rejects_stale_source_ci_run_over_24h(self) -> None:
        res = self._run(_make_fixture(run_hours_ago=25.0))
        self.assertFalse(res.reused)

    def test_rejects_skipped_backend_step_anti_chaining(self) -> None:
        res = self._run(_make_fixture(backend_step_conclusion="skipped"))
        self.assertFalse(res.reused)

    def test_rejects_skipped_frontend_step_anti_chaining(self) -> None:
        res = self._run(_make_fixture(frontend_step_conclusion="skipped"))
        self.assertFalse(res.reused)

    def test_rejects_newer_failed_ci_run(self) -> None:
        newer = {
            "id": 99999999999,
            "run_attempt": 1,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "event": "pull_request",
            "status": "completed",
            "conclusion": "failure",
            "created_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "head_sha": SRC_HEAD_SHA,
            "head_branch": "fix/cloud-voice-byok-sync",
            "head_repository": {"full_name": REPO},
            "pull_requests": [],
        }
        res = self._run(_make_fixture(extra_newer_run=newer))
        self.assertFalse(res.reused)

    def test_rejects_missing_required_job(self) -> None:
        res = self._run(_make_fixture(drop_last_job=True))
        self.assertFalse(res.reused)

    def test_rejects_stale_source_pr_base_after_revert_on_dev(self) -> None:
        res = self._run(_make_fixture(src_merge_base="8" * 40))
        self.assertFalse(res.reused)

    def test_rejects_mismatched_pr_base_sha_on_workflow_run(self) -> None:
        res = self._run(
            _make_fixture(
                pull_requests_on_run=[{"number": 438, "head": {"sha": SRC_HEAD_SHA}, "base": {"sha": "7" * 40}}]
            )
        )
        self.assertFalse(res.reused)

    def test_rejects_prior_closed_pr_run_before_src_pr_created_when_pull_requests_empty(self) -> None:
        res = self._run(
            _make_fixture(pull_requests_on_run=[], src_pr_created_hours_ago=0.6, run_hours_ago=1.5)
        )
        self.assertFalse(res.reused)

    def test_main_fails_closed_on_api_error_and_writes_github_output(self) -> None:
        import os
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "github_output.txt"
            env = {
                "GITHUB_EVENT_NAME": "pull_request",
                "GITHUB_REPOSITORY": REPO,
                "PR_BASE_REF": "master",
                "PR_HEAD_REF": "dev",
                "PR_BASE_REPO": REPO,
                "PR_HEAD_REPO": REPO,
                "PR_BASE_SHA": BASE_SHA,
                "PR_HEAD_SHA": DEV_HEAD_SHA,
                "GITHUB_OUTPUT": str(out_file),
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(verifier, "_local_head_tree_sha", return_value=TREE_SHA),
                mock.patch.object(verifier, "_github_get_json", side_effect=urllib.error.URLError("timeout")),
            ):
                rc = verifier.main()
            self.assertEqual(rc, 0)
            content = out_file.read_text(encoding="utf-8")
            self.assertIn("reused=false\n", content)


if __name__ == "__main__":
    unittest.main()
