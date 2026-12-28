# 将验收过的 dev 发布到 master

功能开发和正式发布各自经过 PR 和独立复审。每次只验收一个完整提交。测试报告和运行截图留在本地，PR 说明记录范围、通过情况、已知限制和回退办法。

## 合入 dev 前

从最新 `origin/dev` 创建独立分支。提交前检查工作区、私有文件和本地门禁。推送后，先解决独立复审指出的问题，再复验最终提交。将草稿切换到可合并状态，等 CI 全部通过。

两种可核实的复审记录如下。

- 由 PR 作者以外的仓库维护者提交 `APPROVED` 评审。
- 独立 AI 审核者实际审阅并验证最终差异后，负责人账号可以将复审记录作为 GitHub 正式评审提交，状态为 `COMMENTED`。第一行使用 `独立 AI 复审通过 · <实际审核模型>`。正文写明范围、验证和结论。最后一行按下方示例填写完整提交。应注明转录人和授权方式，不把转录记录当成人工批准。

```text
Verified commit `<40 位实际提交 SHA>`
```

评审编号取自该条评审链接末尾的 `#pullrequestreview-<数字>`。普通 PR 对话、过期评审和未处理的修改要求都不能通过。以下命令使用 PowerShell 7 和 GitHub CLI，检查同仓分支、当前提交、复审、基线及最近一次匹配的 CI。五个任务须在同一轮全部成功，跳过或跨轮拼接均会被拒绝。这一检查只读，不会合并或写入状态。

```powershell
git fetch origin dev
$pr = [int](Read-Host '功能 PR 编号')
$review = [long](Read-Host '最终复审编号')
$tested = git rev-parse HEAD
$base = git rev-parse origin/dev
./scripts/agent/assert-reviewed-ci.ps1 -Repo Lueyu/InterviewBuddy -PullRequest $pr -Target dev -TestedSha $tested -BaseSha $base -ReviewId $review
```

合入前确认没有未解决的讨论或新提交。合并时匹配本次验收的 head。合入后核对 `dev` 合并提交和文件树，并给出可体验的入口。

## 负责人验收并发布

1. 确认 `dev` 已包含当前 `master`（每次 `master` 合入后 `.github/workflows/sync-dev-from-master.yml` 会自动快进 `dev` 到 `master`；若手工同步或工作流尚未完成，在 `origin/dev` 是 `origin/master` 祖先时可直接 `git push origin origin/master:refs/heads/dev` 快进，已分叉时则在独立分支合并 `master` 后经审核 PR 同步回 `dev`）。
2. 负责人 Lueyu 验收集成版本，核对实际运行的完整 SHA。代理代验和代合均须获得本次发布的明确授权。授权范围以本次指示为准，发布分支合并不包含生产部署。
3. 在同仓打开以 `master` 为 base、`dev` 为 head 的发布 PR，写明验收范围和结果。在该 PR 上独立复审最终提交。确认没有遗留意见，等五个 CI 任务全绿。
   - **零漂移发布快速通道**：当 `dev` 严格包含当前 `master` 且当前发布 PR 的合并预览 Git 树哈希（`HEAD^{tree}`）与 24 小时内刚合入 `dev` 的功能 PR 终审全绿 CI（真执行后端全量 pytest + 前端构建/E2E）字节级一致时，`.github/workflows/scripts/verify_release_tree_ci.py` 会自动核验并复用该证明（`backend`/`frontend` 约 15 秒绿灯）；若需强制重跑全量，在发布 PR 正文写 `[force-full-ci]` 即可。任何多 PR 并发合入导致的树漂移、分叉或超过 24 小时均自动 fail-closed 重跑全量。
   - **本地加速复验**：后端支持 `python run_isolated_tests.py tests -n auto --dist loadfile -q --tb=short`（每 worker 独立克隆隔离库）；提交前可用 `pytest --noconftest tests/test_api_contract_drift.py -k test_frontend_api_routes_resolve_in_openapi -q` 2 秒预检 OpenAPI 路由漂移。
   - 任何新提交都需要重新验收、复审。
4. 在包含已验收 `dev` 提交的干净检出上，使用负责人账号运行下面的预演。脚本会核验 PR、合并预览父提交与文件树，以及上文的评审与 CI 条件。仓库名兼容历史别名 `Lueyu/CareerPilot`。

```powershell
$pr = [int](Read-Host '发布 PR 编号')
$tested = Read-Host '实际验收通过的 dev 完整 SHA'
$review = [long](Read-Host '发布 PR 的最终复审编号')
$receipt = @{
    Repo = 'Lueyu/InterviewBuddy'
    PullRequest = $pr
    TestedSha = $tested
    ReviewId = $review
    RequireCleanTree = $true
}
# 经负责人授权由代理代验时，必须在预演前启用下一行。
# $receipt.OwnerAuthorizedAgent = $true
./scripts/agent/record-release-acceptance.ps1 @receipt -WhatIf
```

确认预演中的验收身份、复审链接和 CI 轮次符合实际后，在同一终端执行整个代码块。

```powershell
& {
    $ErrorActionPreference = 'Stop'
    ./scripts/agent/record-release-acceptance.ps1 @receipt
    gh pr merge $pr --repo Lueyu/InterviewBuddy --merge --match-head-commit $tested
    if ($LASTEXITCODE -ne 0) { throw 'GitHub 未完成合并，请检查发布 PR。' }
}
```

合并后核对发布 PR 状态、`master` 合并提交及其文件树。修复仍向 `dev` 开 PR。

## 保护范围

`master` 禁止直接推送、强推和删除。发布须经过 PR、解决所有评审讨论并通过 `release/owner-tested-dev`。GitHub 要求发布分支包含最新主干。仅仓库管理员可在 PR 内执行最终合并，目前为 Lueyu。

GitHub 按提交保存验收状态，同一 SHA 可以出现在多个 PR。每次发布均须用登记脚本现场校验，禁止通过单独调用状态接口代替登记。状态链接指向实际评审，描述区分本人和授权代理。脚本只能核对账号和可读的远端记录，独立评审是否真实发生、授权和本地验收仍由负责人核实。有状态写权限的账号仍需遵守此流程。

[验收登记脚本](../../scripts/agent/record-release-acceptance.ps1) · [复审与 CI 校验](../../scripts/agent/assert-reviewed-ci.ps1) · [GitHub 规则](https://github.com/Lueyu/InterviewBuddy/rules)
