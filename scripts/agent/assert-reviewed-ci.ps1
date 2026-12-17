[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Lueyu/InterviewBuddy','Lueyu/CareerPilot')][string]$Repo,
    [Parameter(Mandatory)][ValidateRange(1, 2147483647)][int]$PullRequest,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$TestedSha,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$BaseSha,
    [Parameter(Mandatory)][ValidateSet('dev','master')][string]$Target,
    [Parameter(Mandatory)][ValidateRange(1, [long]::MaxValue)][long]$ReviewId
)

$ErrorActionPreference = 'Stop'
$endpoint = "repos/$Repo/pulls/$PullRequest"

function Read-GitHubJson([string]$Path) {
    $result = gh api $Path
    if ($LASTEXITCODE -ne 0) { throw "GitHub 查询失败 $Path" }
    $result | ConvertFrom-Json
}

function Read-CurrentPull {
    $item = Read-GitHubJson $endpoint
    if ($item.number -ne $PullRequest -or $item.state -cne 'open' -or $item.draft -ne $false -or
        $item.head.repo.full_name -ne $Repo -or $item.base.repo.full_name -ne $Repo -or
        $item.base.ref -cne $Target -or $item.base.sha -ne $BaseSha -or $item.head.sha -ne $TestedSha -or
        -not $item.head.ref -or -not $item.user.login -or
        ($Target -eq 'master' -and $item.head.ref -cne 'dev')) {
        throw 'PR 来源、目标或提交已变化，或尚未准备合并。'
    }
    $item
}

$pull = Read-CurrentPull
$rawReviews = gh api "${endpoint}/reviews?per_page=100" --paginate --slurp
if ($LASTEXITCODE -ne 0) { throw '无法验证完整的评审历史。' }
$pages = $rawReviews | ConvertFrom-Json
$decisions = @{}
$selected = $null
foreach ($page in $pages) {
    foreach ($item in $page) {
        if ($item.id -eq $ReviewId) { $selected = $item }
        if ($item.state -in 'CHANGES_REQUESTED', 'APPROVED') { $decisions[$item.user.login] = $item.state }
    }
}
if ($decisions.Values -contains 'CHANGES_REQUESTED') { throw '仍有未解决的修改要求。' }
$reviewUrl = "$($pull.html_url)#pullrequestreview-$ReviewId"
if (-not $selected -or $selected.commit_id -ne $TestedSha -or -not $selected.submitted_at -or
    $selected.html_url -cne $reviewUrl -or -not $selected.user.login) {
    throw '缺少当前 PR 最终提交的有效复审记录。'
}

$independentApproval = $selected.state -ceq 'APPROVED' -and $selected.user.login -ne $pull.user.login -and
    $selected.author_association -in 'OWNER', 'MEMBER', 'COLLABORATOR'
# GitHub prevents self-approval. An owner transcript is a COMMENTED review, never a human approval.
$body = ([string]$selected.body).Trim().Replace("`r", '')
$lines = @($body.Split("`n") | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$recordedReview = $selected.state -ceq 'COMMENTED' -and $selected.user.login -eq 'Lueyu' -and
    $selected.author_association -eq 'OWNER' -and $lines.Count -ge 3 -and
    $lines[0] -cmatch '^独立 AI 复审通过 · \S' -and $lines[-1] -ceq "Verified commit ``$TestedSha``"
if (-not ($independentApproval -or $recordedReview)) {
    throw '评审必须是独立维护者的批准，或由负责人账号登记的独立 AI 复审记录。'
}

$index = Read-GitHubJson "repos/$Repo/actions/workflows/ci.yml/runs?head_sha=$TestedSha&event=pull_request&per_page=100"
$matching = @($index.workflow_runs | Where-Object {
    $_.name -ceq 'CI' -and $_.path -ceq '.github/workflows/ci.yml' -and $_.event -ceq 'pull_request' -and
    $_.head_sha -eq $TestedSha -and $_.head_branch -ceq $pull.head.ref -and $_.head_repository.full_name -eq $Repo -and
    @($_.pull_requests | Where-Object {
        $_.number -eq $PullRequest -and $_.head.sha -eq $TestedSha -and $_.base.sha -eq $BaseSha
    }).Count -eq 1
} | Sort-Object id -Descending)
$run = $matching[0]
if (-not $run -or $run.status -ne 'completed' -or $run.conclusion -ne 'success' -or
    [long]$run.id -lt 1 -or [int]$run.run_attempt -lt 1) {
    throw '本次 PR 与基线对应的最新 CI 尚未全部通过。'
}
$required = @(
    'CI gate contract'
    'Frontend · test, typecheck & build'
    'Lint · advisory baseline (ruff, eslint, knip)'
    'Static gates · architecture boundaries & fatal lint (blocking)'
    'Backend · isolated pytest (full suite, zero exemptions)'
)
$batch = Read-GitHubJson "repos/$Repo/actions/runs/$($run.id)/attempts/$($run.run_attempt)/jobs?per_page=100"
if ($batch.total_count -ne $required.Count -or @($batch.jobs).Count -ne $required.Count) {
    throw '本轮 CI 任务数不符。'
}
foreach ($name in $required) {
    $verified = @($batch.jobs | Where-Object {
        $_.name -ceq $name -and $_.status -eq 'completed' -and $_.conclusion -eq 'success' -and
        $_.head_sha -eq $TestedSha -and $_.run_id -eq $run.id -and $_.run_attempt -eq $run.run_attempt
    })
    if ($verified.Count -ne 1) { throw "本轮 CI 未通过 $name" }
}
$latest = Read-CurrentPull
if ($latest.head.ref -cne $pull.head.ref) { throw 'PR 分支发生变化，请重新验证。' }
[pscustomobject]@{
    ReviewUrl = $reviewUrl
    ReviewState = $selected.state
    RunId = $run.id
    Attempt = $run.run_attempt
    MergeCommit = $latest.merge_commit_sha
    Mergeable = $latest.mergeable
}
