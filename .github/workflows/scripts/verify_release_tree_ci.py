"""Fail-closed cryptographic Git-tree proof for zero-drift dev -> master release PRs.

When a release PR promotes `dev` -> `master` in the same repository and the exact
checked-out merge preview Git Tree SHA (`HEAD^{tree}`) ALREADY passed all 5 required
CI jobs (including real, non-skipped execution of the full backend & frontend test
suites) on the merged `dev` PR within the last 24 hours, this verifier emits
`reused=true` to `$GITHUB_OUTPUT` so `backend` and `frontend` can pass in ~15s
instead of redundantly re-executing identical tests on byte-identical code.

Any ambiguity, fork PR, branch divergence, concurrent `dev` commit, stale run (>24h),
chained/skipped source execution, `[force-full-ci]` marker, or API error fails closed
(`reused=false`) so the full test suite runs unconditionally.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any

HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
REQUIRED_JOBS = (
    "CI gate contract",
    "Frontend · test, typecheck & build",
    "Lint · advisory baseline (ruff, eslint, knip)",
    "Static gates · architecture boundaries & fatal lint (blocking)",
    "Backend · isolated pytest (full suite, zero exemptions)",
)
BACKEND_JOB_NAME = "Backend · isolated pytest (full suite, zero exemptions)"
FRONTEND_JOB_NAME = "Frontend · test, typecheck & build"
REQUIRED_BACKEND_STEPS = (
    "Fail-fast OpenAPI <-> Frontend route contract (no-DB)",
    "Frozen Auto policy and two offline quality suites",
    "Codekit & CLI package tests (no-DB local packages)",
    "Isolated backend tests (100% suite, zero exemptions)",
)
REQUIRED_FRONTEND_STEPS = (
    "Unit & component tests",
    "Extension · MV3 unit tests",
    "TypeScript typecheck",
    "Production bundle build",
    "Streaming chat E2E gate (I3)",
)


@dataclass(frozen=True)
class ProofResult:
    reused: bool
    reason: str
    tree_sha: str = ""
    source_pr: int = 0
    source_head_sha: str = ""
    source_run_id: int = 0
    source_attempt: int = 0


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _github_get_json(api_base: str, path: str, token: str) -> Any:
    url = f"{api_base.rstrip('/')}/{path.lstrip('/')}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "interviewbuddy-ci-tree-proof",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _local_head_tree_sha() -> str:
    out = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], text=True, timeout=15).strip().lower()
    return out


def _steps_succeeded(job: dict[str, Any], required_steps: tuple[str, ...]) -> bool:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return False
    by_name = {
        s.get("name"): s
        for s in steps
        if isinstance(s, dict) and isinstance(s.get("name"), str)
    }
    for step_name in required_steps:
        step = by_name.get(step_name)
        if not step or step.get("status") != "completed" or step.get("conclusion") != "success":
            return False
    return True


def verify_release_tree_proof(
    *,
    event_name: str,
    repo: str,
    base_ref: str,
    head_ref: str,
    base_repo: str,
    head_repo: str,
    base_sha: str,
    head_sha: str,
    pr_body: str = "",
    force_full_ci: bool = False,
    max_age_hours: int = 24,
    now_utc: datetime | None = None,
    api_get: Callable[[str], Any],
    get_checked_out_tree: Callable[[], str] = _local_head_tree_sha,
) -> ProofResult:
    """Verify whether `dev -> master` PR may safely reuse a verified identical-tree CI run."""
    if force_full_ci or "[force-full-ci]" in (pr_body or "").lower():
        return ProofResult(False, "Full CI explicitly requested via [force-full-ci].")

    if event_name != "pull_request":
        return ProofResult(False, f"Event {event_name!r} is not pull_request.")

    if base_ref != "master" or head_ref != "dev":
        return ProofResult(False, f"Only dev -> master release PRs are eligible (got {head_ref!r} -> {base_ref!r}).")

    if not repo or base_repo != repo or head_repo != repo:
        return ProofResult(False, "Cross-repository / fork PRs are never eligible.")

    base_sha = (base_sha or "").strip().lower()
    head_sha = (head_sha or "").strip().lower()
    if not HEX40_RE.match(base_sha) or not HEX40_RE.match(head_sha):
        return ProofResult(False, "Invalid base_sha or head_sha.")

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = now - timedelta(hours=max(1, max_age_hours))

    checked_out_tree = (get_checked_out_tree() or "").strip().lower()
    if not HEX40_RE.match(checked_out_tree):
        return ProofResult(False, "Could not resolve checked-out HEAD^{tree}.")

    head_commit = api_get(f"repos/{repo}/git/commits/{head_sha}")
    head_tree = str(((head_commit or {}).get("tree") or {}).get("sha") or "").strip().lower()
    if not HEX40_RE.match(head_tree) or head_tree != checked_out_tree:
        return ProofResult(
            False,
            f"Merge preview tree ({checked_out_tree[:12]}) differs from dev HEAD tree ({head_tree[:12]}).",
        )

    comparison = api_get(f"repos/{repo}/compare/{base_sha}...{head_sha}?per_page=1")
    merge_base = str(((comparison or {}).get("merge_base_commit") or {}).get("sha") or "").strip().lower()
    ahead_by = int((comparison or {}).get("ahead_by") or 0)
    if merge_base != base_sha or ahead_by < 1:
        return ProofResult(False, "dev does not strictly contain current master (diverged or zero commits ahead).")

    closed_prs = api_get(f"repos/{repo}/pulls?state=closed&base=dev&sort=updated&direction=desc&per_page=20")
    if not isinstance(closed_prs, list):
        return ProofResult(False, "Unexpected response listing closed dev PRs.")

    src_pr: dict[str, Any] | None = None
    for candidate in closed_prs:
        if not isinstance(candidate, dict):
            continue
        if str(candidate.get("merge_commit_sha") or "").strip().lower() != head_sha:
            continue
        if ((candidate.get("head") or {}).get("repo") or {}).get("full_name") != repo:
            continue
        if ((candidate.get("base") or {}).get("repo") or {}).get("full_name") != repo:
            continue
        merged_at = _parse_iso_utc(candidate.get("merged_at"))
        if merged_at is None or merged_at < cutoff:
            return ProofResult(False, "Matched dev PR merge timestamp is missing or older than max proof age.")
        src_pr = candidate
        break

    if src_pr is None:
        return ProofResult(False, f"No recently merged same-repo PR into dev has merge_commit_sha={head_sha[:12]}.")

    src_pr_num = int(src_pr.get("number") or 0)
    src_head = src_pr.get("head") or {}
    src_base = src_pr.get("base") or {}
    src_head_sha = str(src_head.get("sha") or "").strip().lower()
    src_head_ref = str(src_head.get("ref") or "")
    src_base_sha = str(src_base.get("sha") or "").strip().lower()
    src_base_ref = str(src_base.get("ref") or "")
    src_pr_created = _parse_iso_utc(src_pr.get("created_at"))
    if (
        src_pr_num < 1
        or not HEX40_RE.match(src_head_sha)
        or not src_head_ref
        or src_head_ref == "dev"
        or src_base_ref != "dev"
        or not HEX40_RE.match(src_base_sha)
        or src_pr_created is None
    ):
        return ProofResult(False, "Source dev PR metadata is incomplete or invalid.")

    src_base_compare = api_get(f"repos/{repo}/compare/{src_base_sha}...{src_head_sha}?per_page=1")
    src_merge_base = str(((src_base_compare or {}).get("merge_base_commit") or {}).get("sha") or "").strip().lower()
    if src_merge_base != src_base_sha:
        return ProofResult(
            False,
            f"Source PR #{src_pr_num} head does not strictly contain its merge-time dev base ({src_base_sha[:12]}).",
        )

    src_commit = api_get(f"repos/{repo}/git/commits/{src_head_sha}")
    src_tree = str(((src_commit or {}).get("tree") or {}).get("sha") or "").strip().lower()
    if src_tree != head_tree:
        return ProofResult(
            False,
            f"Source PR #{src_pr_num} head tree ({src_tree[:12]}) != dev tip tree ({head_tree[:12]}); running full integration CI.",
        )

    runs_payload = api_get(
        f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={src_head_sha}&event=pull_request&per_page=100"
    )
    runs = (runs_payload or {}).get("workflow_runs")
    if not isinstance(runs, list):
        return ProofResult(False, "Unexpected workflow_runs payload.")

    matching_runs: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        if (
            run.get("name") != "CI"
            or run.get("path") != ".github/workflows/ci.yml"
            or run.get("event") != "pull_request"
            or str(run.get("head_sha") or "").strip().lower() != src_head_sha
            or run.get("head_branch") != src_head_ref
            or ((run.get("head_repository") or {}).get("full_name")) != repo
        ):
            continue
        prs = run.get("pull_requests") or []
        # GitHub clears workflow_run.pull_requests to [] after a PR is merged and its
        # branch is deleted (--delete-branch). When populated, enforce exact PR + base SHA
        # binding; when empty, require the run was created on or after src_pr.created_at
        # so an earlier closed PR's run cannot be misattributed.
        if prs:
            if not any(
                isinstance(pr_item, dict)
                and int(pr_item.get("number") or 0) == src_pr_num
                and str(((pr_item.get("head") or {}).get("sha") or "")).strip().lower() == src_head_sha
                and str(((pr_item.get("base") or {}).get("sha") or "")).strip().lower() == src_base_sha
                for pr_item in prs
            ):
                continue
        else:
            candidate_created = _parse_iso_utc(run.get("created_at"))
            if candidate_created is None or candidate_created < src_pr_created:
                continue
        matching_runs.append(run)

    if not matching_runs:
        return ProofResult(False, f"No matching CI pull_request run found for PR #{src_pr_num} ({src_head_sha[:12]}).")

    matching_runs.sort(key=lambda item: int(item.get("id") or 0), reverse=True)
    latest_run = matching_runs[0]
    run_id = int(latest_run.get("id") or 0)
    run_attempt = int(latest_run.get("run_attempt") or 0)
    run_created = _parse_iso_utc(latest_run.get("created_at"))
    if (
        run_id < 1
        or run_attempt < 1
        or latest_run.get("status") != "completed"
        or latest_run.get("conclusion") != "success"
        or run_created is None
        or run_created < cutoff
    ):
        return ProofResult(False, f"Latest CI run {run_id} for PR #{src_pr_num} is not a fresh completed success.")

    jobs_payload = api_get(f"repos/{repo}/actions/runs/{run_id}/attempts/{run_attempt}/jobs?per_page=100")
    jobs = (jobs_payload or {}).get("jobs")
    total_count = int((jobs_payload or {}).get("total_count") or 0)
    if not isinstance(jobs, list) or total_count != len(REQUIRED_JOBS) or len(jobs) != len(REQUIRED_JOBS):
        return ProofResult(False, f"Source CI run {run_id} job count mismatch ({total_count}).")

    by_name: dict[str, dict[str, Any]] = {}
    for req_name in REQUIRED_JOBS:
        matched = [
            j
            for j in jobs
            if isinstance(j, dict)
            and j.get("name") == req_name
            and j.get("status") == "completed"
            and j.get("conclusion") == "success"
            and str(j.get("head_sha") or "").strip().lower() == src_head_sha
            and int(j.get("run_id") or 0) == run_id
            and int(j.get("run_attempt") or 0) == run_attempt
        ]
        if len(matched) != 1:
            return ProofResult(False, f"Source CI run {run_id} did not pass required job {req_name!r}.")
        by_name[req_name] = matched[0]

    if not _steps_succeeded(by_name[BACKEND_JOB_NAME], REQUIRED_BACKEND_STEPS):
        return ProofResult(False, f"Source CI run {run_id} backend job did not execute full pytest suite.")
    if not _steps_succeeded(by_name[FRONTEND_JOB_NAME], REQUIRED_FRONTEND_STEPS):
        return ProofResult(False, f"Source CI run {run_id} frontend job did not execute full test/build/E2E steps.")

    return ProofResult(
        reused=True,
        reason=(
            f"Verified zero-drift Git tree {head_tree[:12]} already passed all 5 CI jobs "
            f"(real backend + frontend execution) on PR #{src_pr_num} run {run_id} attempt {run_attempt}."
        ),
        tree_sha=head_tree,
        source_pr=src_pr_num,
        source_head_sha=src_head_sha,
        source_run_id=run_id,
        source_attempt=run_attempt,
    )


def _write_github_output(result: ProofResult) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as fh:
        fh.write(f"reused={'true' if result.reused else 'false'}\n")
        fh.write(f"tree_sha={result.tree_sha}\n")
        fh.write(f"source_pr={result.source_pr}\n")
        fh.write(f"source_run_id={result.source_run_id}\n")


def _write_step_summary(result: ProofResult) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path or not result.reused:
        return
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_url = f"https://github.com/{repo}/actions/runs/{result.source_run_id}" if repo else str(result.source_run_id)
    with Path(summary_path).open("a", encoding="utf-8") as fh:
        fh.write(
            "\n### Zero-Drift Release Tree CI Proof\n\n"
            f"- **Verified Git Tree SHA**: `{result.tree_sha}` (byte-identical to `HEAD^{{tree}}`)\n"
            f"- **Source Merged `dev` PR**: `#{result.source_pr}` (`{result.source_head_sha[:12]}`)\n"
            f"- **Verified Full CI Run**: [{result.source_run_id} (attempt {result.source_attempt})]({run_url})\n"
            "- **Override**: Include `[force-full-ci]` in the release PR body to force full re-execution.\n"
        )


def main() -> int:
    api_base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    token = os.environ.get("RELEASE_PROOF_TOKEN", "")
    max_age = int(os.environ.get("MAX_PROOF_AGE_HOURS", "24") or "24")
    force_full = os.environ.get("FORCE_FULL_CI", "").strip().lower() in ("1", "true", "yes")
    try:
        result = verify_release_tree_proof(
            event_name=os.environ.get("GITHUB_EVENT_NAME", ""),
            repo=os.environ.get("GITHUB_REPOSITORY", ""),
            base_ref=os.environ.get("PR_BASE_REF", ""),
            head_ref=os.environ.get("PR_HEAD_REF", ""),
            base_repo=os.environ.get("PR_BASE_REPO", ""),
            head_repo=os.environ.get("PR_HEAD_REPO", ""),
            base_sha=os.environ.get("PR_BASE_SHA", ""),
            head_sha=os.environ.get("PR_HEAD_SHA", ""),
            pr_body=os.environ.get("PR_BODY", ""),
            force_full_ci=force_full,
            max_age_hours=max_age,
            api_get=lambda path: _github_get_json(api_base, path, token),
        )
    except (urllib.error.URLError, subprocess.SubprocessError, ValueError, KeyError, OSError) as exc:
        result = ProofResult(False, f"Fail-closed due to verification error: {type(exc).__name__}: {exc}")

    print(f"[release-tree-proof] reused={str(result.reused).lower()} | {result.reason}", flush=True)
    _write_github_output(result)
    _write_step_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
