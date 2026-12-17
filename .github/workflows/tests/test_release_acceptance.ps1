# Network-free interposition. Every unknown gh / git invocation must fail.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot/../../..").Path
$release = "$root/scripts/agent/record-release-acceptance.ps1"
$slug = 'Lueyu/InterviewBuddy'
$head = 'a' * 40
$base = 'b' * 40
$merge = 'c' * 40
$tree = 'd' * 40
$id = 6300123456L
$link = "https://github.com/$slug/pull/55#pullrequestreview-$id"
$jobNames = @(
    'CI gate contract'
    'Frontend · test, typecheck & build'
    'Lint · advisory baseline (ruff, eslint, knip)'
    'Static gates · architecture boundaries & fatal lint (blocking)'
    'Backend · isolated pytest (full suite, zero exemptions)'
)
$writes = [System.Collections.Generic.List[string]]::new()

function git {
    $global:LASTEXITCODE = 0
    switch -Wildcard ($args -join ' ') {
        'status --porcelain*' { if ($case -eq 'dirty') { ' M staged.txt' } }
        'rev-parse HEAD' { if ($case -eq 'wrong-local') { $base } else { $head } }
        default { throw "unexpected git call $args" }
    }
}

function gh {
    $global:LASTEXITCODE = 0
    if ($args[0] -ne 'api') { throw "unexpected gh call $args" }
    if ('POST' -in $args) { $writes.Add($args -join ' '); return }
    $path = $args[1]
    $payload = switch -Exact ($path) {
        'user' { @{ login = 'Lueyu' } }
        "repos/$slug" { @{ full_name = $slug } }
        "repos/$slug/pulls/55" {
            $fixture.reads++
            if ($case -eq 'moved' -and $fixture.reads -gt 1) { $fixture.pull.head.sha = $base }
            if ($case -eq 'preview-moved' -and $fixture.reads -gt 2) { $fixture.pull.merge_commit_sha = $head }
            $fixture.pull
        }
        "repos/$slug/compare/$base...${head}?per_page=1" { @{ merge_base_commit = @{sha = $base} } }
        "repos/$slug/git/commits/$head" {
            if ($case -eq 'unknown-trees') { @{} } else { @{ tree = @{sha = $tree} } }
        }
        "repos/$slug/git/commits/$merge" {
            @{ parents = @(@{sha = $base}, @{sha = $head}); tree = @{sha = $fixture.preview} }
        }
        "repos/$slug/pulls/55/reviews?per_page=100" {
            if ('--paginate' -notin $args -or '--slurp' -notin $args) { throw 'must check all reviews' }
            return ConvertTo-Json -InputObject $fixture.pages -Depth 9 -Compress
        }
        "repos/$slug/actions/workflows/ci.yml/runs?head_sha=$head&event=pull_request&per_page=100" {
            @{ workflow_runs = $fixture.runs }
        }
        "repos/$slug/actions/runs/41000000000/attempts/2/jobs?per_page=100" {
            @{ total_count = $fixture.jobs.Count; jobs = $fixture.jobs }
        }
        default { throw "unexpected gh request $path" }
    }
    ConvertTo-Json -InputObject $payload -Depth 10 -Compress
}

function Test-ReleaseCase([string]$case, [scriptblock]$alter, [switch]$Allowed, [switch]$Write, [switch]$Human) {
    $writes.Clear()
    $pr = @{
        number = 55; state = 'open'; draft = $false; mergeable = $true; merge_commit_sha = $merge
        base = @{ ref = 'master'; repo = @{ full_name = $slug }; sha = $base }
        head = @{ ref = 'dev'; repo = @{ full_name = $slug }; sha = $head }
        user = @{login = 'Lueyu'}; html_url = "https://github.com/$slug/pull/55"
    }
    $review = @{
        id = $id; commit_id = $head; state = 'COMMENTED'; user = @{ login = 'Lueyu' }
        html_url = $link; submitted_at = '2026-12-15T10:02:00Z'; author_association = 'OWNER'
        body = "独立 AI 复审通过 · GPT-6 Astra / xhigh`n`n复审范围与已验证结果。`n`nVerified commit ``$head``"
    }
    $ciRun = @{
        id = 41000000000L; run_attempt = 2; head_sha = $head; head_branch = 'dev'
        path = '.github/workflows/ci.yml'; name = 'CI'; event = 'pull_request'
        pull_requests = @(@{number = 55; head = @{sha = $head}; base = @{sha = $base}})
        head_repository = @{full_name = $slug}; status = 'completed'; conclusion = 'success'
    }
    $fixture = @{
        reads = 0; pull = $pr; pages = @(, @($review)); runs = @($ciRun); preview = $tree
        jobs = @(foreach ($name in $jobNames) {
            @{ name = $name; status = 'completed'; conclusion = 'success'; run_id = $ciRun.id; run_attempt = 2; head_sha = $head }
        })
    }
    $opts = @{Repo = $slug; PullRequest = 55; TestedSha = $head; ReviewId = $id; RequireCleanTree = $true}
    if (-not $Human) { $opts.OwnerAuthorizedAgent = $true }
    & $alter
    $failure = ''
    try { & $release @opts -WhatIf:(-not $Write) | Out-Null } catch { $failure = $_.Exception.Message }
    if ($Allowed -and $failure) { throw "$case rejected. $failure" }
    if (-not $Allowed -and (-not $failure -or $failure -like 'unexpected *')) { throw "$case not verified. $failure" }
    if ($writes.Count -ne [int]($Allowed -and $Write)) { throw "$case status count $($writes.Count)" }
    if ($writes.Count) {
        $wording = if ($Human) { 'Project owner tested' } else { 'Owner-authorized agent tested' }
        foreach ($part in @("repos/$slug/statuses/$head", 'state=success', 'context=release/owner-tested-dev',
                             "target_url=$link", "description=$wording")) {
            if (-not $writes[0].Contains($part)) { throw "incorrect status field $part" }
        }
    }
    Write-Output "PASS $case"
}

Test-ReleaseCase dry {} -Allowed
Test-ReleaseCase agent {} -Allowed -Write
Test-ReleaseCase human {
    $review.state = 'APPROVED'
    $review.user.login = 'OtherReviewer'
    $review.author_association = 'COLLABORATOR'
    $review.body = ''
} -Allowed -Write -Human
Test-ReleaseCase dirty {}
Test-ReleaseCase wrong-local {}
Test-ReleaseCase unpinned { $opts.RequireCleanTree = $false }
Test-ReleaseCase changed-tree { $fixture.preview = $base }
Test-ReleaseCase branch { $pr.head.ref = 'other' }
Test-ReleaseCase fork { $pr.head.repo.full_name = 'elsewhere/InterviewBuddy' }
Test-ReleaseCase draft { $pr.draft = $true }
Test-ReleaseCase moved {}
Test-ReleaseCase zero-reviews { $fixture.pages = @(, @()) }
Test-ReleaseCase stale-review { $review.commit_id = $base }
Test-ReleaseCase self-approval { $review.state = 'APPROVED' }
Test-ReleaseCase dismissed { $review.state = 'DISMISSED' }
Test-ReleaseCase ordinary-comment { $review.body = 'Looks fine' }
Test-ReleaseCase wrong-signoff { $review.body = $review.body.Replace($head, $base) }
Test-ReleaseCase no-review-details { $review.body = "独立 AI 复审通过 · GPT-6 Astra`n`nVerified commit ``$head``" }
Test-ReleaseCase no-review-model { $review.body = "独立 AI 复审通过 · `n独立审核通过。`nVerified commit ``$head``" }
Test-ReleaseCase fake-review-link { $review.html_url = "$link-bad" }
Test-ReleaseCase submitted-later { $review.submitted_at = $null }
Test-ReleaseCase untrusted-maintainer {
    $review.state = 'APPROVED'
    $review.user.login = 'Visitor'
    $review.author_association = 'NONE'
}
Test-ReleaseCase approved-on-second-page {
    $fixture.pages += ,@(@{id = 88; state = 'CHANGES_REQUESTED'; user = @{login = 'Reviewer'}})
    $fixture.pages += ,@(@{id = 89; state = 'APPROVED'; user = @{login = 'Reviewer'}})
} -Allowed
Test-ReleaseCase preview-moved {}
Test-ReleaseCase unknown-trees { $fixture.preview = $null }
Test-ReleaseCase wrong-reviewer { $review.user.login = 'Visitor' }
Test-ReleaseCase wrong-review { $opts.ReviewId++ }
Test-ReleaseCase changes {
    $fixture.pages += ,@(@{id = 85; state = 'CHANGES_REQUESTED'; user = @{login = 'Reviewer'}})
}
Test-ReleaseCase pending { $ciRun.status = 'queued' }
Test-ReleaseCase failed { $ciRun.conclusion = 'failure' }
Test-ReleaseCase stale-base { $ciRun.pull_requests[0].base.sha = $head }
Test-ReleaseCase wrong-pr { $ciRun.pull_requests[0].number = 81 }
Test-ReleaseCase wrong-head { $ciRun.head_sha = $base }
Test-ReleaseCase push { $ciRun.event = 'push' }
Test-ReleaseCase stale-job { $fixture.jobs[0].run_attempt = 1 }
Test-ReleaseCase job-sha { $fixture.jobs[1].head_sha = $base }
Test-ReleaseCase skipped { $fixture.jobs[2].conclusion = 'skipped' }
Test-ReleaseCase duplicate { $fixture.jobs[3].name = $jobNames[4] }
Test-ReleaseCase mixed-job { $fixture.jobs[0].run_id++ }
Test-ReleaseCase newer-run {
    $newer = $ciRun.Clone()
    $newer.id++
    $newer.status = 'in_progress'
    $fixture.runs += $newer
}
Test-ReleaseCase missing { $fixture.jobs = $fixture.jobs[0..3] }
