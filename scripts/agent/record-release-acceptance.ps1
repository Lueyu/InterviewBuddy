[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidateRange(1, 2147483647)][int]$PullRequest,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{40}$')][string]$TestedSha,
    [Parameter(Mandatory)][ValidateRange(1, [long]::MaxValue)][long]$ReviewId,
    [Parameter()][switch]$OwnerAuthorizedAgent,
    [Parameter()][string]$Repo = '',
    [Parameter()][switch]$RequireCleanTree
)

$ErrorActionPreference = 'Stop'
$TestedSha = $TestedSha.ToLowerInvariant()
$AllowedRepos = @('Lueyu/InterviewBuddy', 'Lueyu/CareerPilot')

function Read-GitHub([string]$Path) {
    $response = gh api $Path
    if ($LASTEXITCODE -ne 0) { throw "无法读取 GitHub 数据：$Path" }
    $response | ConvertFrom-Json
}

function Resolve-AllowedRepoSlug([string]$Candidate) {
    $trimmed = ''
    if ($null -ne $Candidate) { $trimmed = $Candidate.Trim() }
    if (-not $trimmed) { return $null }
    if ($trimmed -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') {
        throw "仓库标识格式无效：$trimmed"
    }
    foreach ($allowed in $AllowedRepos) {
        if ($trimmed -ieq $allowed) { return $trimmed }
    }
    throw "仓库不受发布脚本支持（仅允许 Lueyu/InterviewBuddy 或 Lueyu/CareerPilot）：$trimmed"
}

function Resolve-ReleaseRepository([string]$ExplicitRepo) {
    if ($ExplicitRepo -and $ExplicitRepo.Trim()) {
        return Resolve-AllowedRepoSlug $ExplicitRepo
    }

    $ghRepo = $null
    try {
        $ghOut = gh repo view --json nameWithOwner --jq '.nameWithOwner' 2>$null
        if ($LASTEXITCODE -eq 0 -and $ghOut) {
            $ghRepo = ($ghOut | Select-Object -First 1).ToString().Trim()
        }
    } catch {
        $ghRepo = $null
    }
    if ($ghRepo) {
        return Resolve-AllowedRepoSlug $ghRepo
    }

    $remoteUrl = $null
    try {
        $gitOut = git remote get-url origin 2>$null
        if ($LASTEXITCODE -eq 0 -and $gitOut) {
            $remoteUrl = ($gitOut | Select-Object -First 1).ToString().Trim()
        }
    } catch {
        $remoteUrl = $null
    }
    if ($remoteUrl -and $remoteUrl -match 'github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$') {
        return Resolve-AllowedRepoSlug $matches[1]
    }

    return 'Lueyu/InterviewBuddy'
}

if ($OwnerAuthorizedAgent -and -not $RequireCleanTree) {
    throw '代理登记必须指定 -RequireCleanTree，并在已验收的干净检出上操作。'
}

if ($RequireCleanTree) {
    $dirty = git status --porcelain -uall
    if ($LASTEXITCODE -ne 0) { throw '无法读取本地工作区状态。' }
    if ($dirty) { throw '当前工作区存在未提交改动，请先清理后再登记发布验收。' }
    $headSha = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or -not $headSha) { throw '无法读取当前 HEAD 提交。' }
    if ($headSha.Trim().ToLowerInvariant() -ne $TestedSha) {
        throw '当前本地 HEAD 与 -TestedSha 不一致，请在已验收的可信检出上运行。'
    }
}

$repoCandidate = Resolve-ReleaseRepository $Repo
$repoMeta = Read-GitHub "repos/$repoCandidate"
$repo = Resolve-AllowedRepoSlug $repoMeta.full_name

if ((Read-GitHub 'user').login -ne 'Lueyu') {
    throw '请使用负责人 Lueyu 的 GitHub 账号登记验收。'
}

$pull = Read-GitHub "repos/$repo/pulls/$PullRequest"
if ($pull.state -ne 'open' -or $pull.base.ref -cne 'master' -or $pull.head.ref -cne 'dev' -or
    -not $pull.base.repo -or -not $pull.head.repo -or
    $pull.base.repo.full_name -ne $repo -or $pull.head.repo.full_name -ne $pull.base.repo.full_name) {
    throw '验收仅适用于同仓 dev 到 master 的开放发布 PR。'
}
if ($pull.head.sha -ne $TestedSha) {
    throw '发布 PR 的当前提交与实际验收的 SHA 不一致。请核实待发布版本。'
}

$comparison = Read-GitHub "repos/$repo/compare/$($pull.base.sha)...${TestedSha}?per_page=1"
if ($comparison.merge_base_commit.sha -ne $pull.base.sha) {
    throw 'dev 尚未包含当前 master。请先同步主干，再由负责人测试集成后的 SHA。'
}
if ($pull.mergeable -eq $false -or $pull.mergeable -ne $true -or -not $pull.merge_commit_sha) {
    throw 'GitHub 尚未生成可合并的发布预览。请检查 PR 的合并状态。'
}

$testedTree = (Read-GitHub "repos/$repo/git/commits/$TestedSha").tree.sha
$preview = Read-GitHub "repos/$repo/git/commits/$($pull.merge_commit_sha)"
if (-not $testedTree -or $testedTree -notmatch '^[0-9a-f]{40}$' -or
    $preview.parents.Count -ne 2 -or $preview.parents[0].sha -ne $pull.base.sha -or
    $preview.parents[1].sha -ne $TestedSha -or $preview.tree.sha -ne $testedTree) {
    throw 'GitHub 预合并版本与已验收的 dev 内容不匹配。请更新发布 PR 并复验。'
}

$proof = & "$PSScriptRoot/assert-reviewed-ci.ps1" -Repo $repo -PullRequest $PullRequest -Target master `
    -TestedSha $TestedSha -BaseSha $pull.base.sha -ReviewId $ReviewId
if ($proof.Mergeable -ne $true -or $proof.MergeCommit -ne $pull.merge_commit_sha) {
    throw 'GitHub 预合并版本已变化，请复验。'
}
$description = if ($OwnerAuthorizedAgent) { 'Owner-authorized agent tested this dev revision' }
    else { 'Project owner tested this dev revision' }
Write-Output "CI $($proof.RunId) attempt $($proof.Attempt) · $($proof.ReviewState) $($proof.ReviewUrl)"
if ($PSCmdlet.ShouldProcess("$repo PR #$PullRequest @ $TestedSha", $description)) {
    gh api -X POST "repos/$repo/statuses/$TestedSha" -f state=success -f context=release/owner-tested-dev -f "description=$description" -f "target_url=$($proof.ReviewUrl)" --jq '{state,context,target_url}'
    if ($LASTEXITCODE -ne 0) { throw 'GitHub 未接受验收状态。' }
}
