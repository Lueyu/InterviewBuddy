import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { isQuestionLinkedReply } from "../src/interview/chat/InlineReferenceCard.tsx";
import * as chatModel from "../src/interview/chat/model.ts";

test("chat.css aligns all user bubbles (short & long) to the right without double 82% shrink", async () => {
  const css = await readFile(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");

  const contentRule = /\.ia-chat-content\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(
    contentRule,
    /grid-template-columns\s*:\s*minmax\(\s*0\s*,\s*1fr\s*\)/,
    ".ia-chat-content must constrain its implicit grid track to minmax(0, 1fr)",
  );

  const bodyRule = /\.cp-user-bubble-body\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(
    bodyRule,
    /justify-items\s*:\s*end/,
    ".cp-user-bubble-body must right-align child bubbles inside its grid",
  );
  assert.match(
    bodyRule,
    /max-width\s*:\s*min\(\s*82%\s*,\s*610px\s*\)/,
    ".cp-user-bubble-body must carry the 82%/610px max-width cap",
  );

  const userPRule = /\.ia-chat-user\s+p\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(
    userPRule,
    /max-width\s*:\s*100%/,
    ".ia-chat-user p must use max-width: 100% rather than double-applying 82%",
  );

  const attachRule = /\.cp-user-attachments\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(
    attachRule,
    /justify-content\s*:\s*flex-end/,
    ".cp-user-attachments must right-align attachment chips",
  );

  const userRowRule = /\.ia-chat-user\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(
    userRowRule,
    /align-items\s*:\s*flex-end/,
    ".ia-chat-user must bottom-align the avatar with the message bubble instead of floating at the upper-right corner",
  );

  const userAvatarRule = /\.ia-chat-user\s*>\s*span\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(
    userAvatarRule,
    /margin-bottom\s*:\s*10px/,
    ".ia-chat-user > span must vertically center the 30px avatar beside the single-line ~50px bubble",
  );
});

test("parseCitationSource turns structured JSON sources into readable cards without raw JSON or internal scores", () => {
  assert.equal(typeof chatModel.parseCitationSource, "function", "parseCitationSource must be exported");

  const memParsed = chatModel.parseCitationSource({
    kind: "user_memory",
    id: 2,
    label: "已确认记忆 · ProjectDecision (user_statement)",
    text: JSON.stringify({
      memory_id: 2,
      type: "ProjectDecision",
      tier: "long_term",
      content: "用户名为 Lueyu，是本系统的创造者。",
      provenance: "user_statement",
      revision: 1,
      relevance_score: 0.4703,
      _debug: { ce_score: 0.88 },
    }),
  });
  assert.equal(memParsed.kind, "user_memory");
  assert.match(memParsed.categoryLabel, /记忆/);
  assert.equal(memParsed.body, "用户名为 Lueyu，是本系统的创造者。");
  assert.ok(!memParsed.body.includes("{"), "user_memory body must not contain raw JSON");
  assert.ok(!JSON.stringify(memParsed).includes("0.4703"), "must not expose relevance_score");
  assert.ok(!JSON.stringify(memParsed).includes("_debug"), "must not expose _debug");

  const skillParsed = chatModel.parseCitationSource({
    kind: "skill_state",
    id: 9,
    label: "能力域状态",
    text: JSON.stringify({
      "知识点 ID": "rag_retrieval",
      "证据状态": "weak",
      "证据数": 3,
      "最近得分": 62,
    }),
  });
  assert.ok(!skillParsed.body.includes("{"), "skill_state must not render raw JSON braces");
  assert.ok(skillParsed.metaTags.length >= 2, "skill_state must extract readable metaTags");

  const qParsed = chatModel.parseCitationSource({
    kind: "question",
    id: 101,
    label: "题库原题",
    text: JSON.stringify({
      question_id: 101,
      title: "如何防止 RAG 召回噪声污染上下文？",
      rubric: ["提及混合检索与重排", "提及阈值截断与引用校验"],
      relevance_score: 0.91,
    }),
  });
  assert.equal(qParsed.title, "如何防止 RAG 召回噪声污染上下文？");
  assert.ok(!qParsed.body.includes("{"), "question source must not render raw JSON");
  assert.ok(!JSON.stringify(qParsed).includes("0.91"), "question source must hide internal score");
});

test("isQuestionLinkedReply does NOT open Reference/Rubric card for interview turns that only cite user_memory", () => {
  const memOnlyInterviewMsg = {
    id: 54,
    role: "assistant",
    status: "completed",
    action: "interview",
    content: "InterviewBuddy 的核心链路是什么？",
    sources: [
      {
        kind: "user_memory",
        id: 2,
        label: "已确认记忆 · ProjectDecision",
        text: JSON.stringify({ content: "用户名为 Lueyu", provenance: "user_statement" }),
      },
    ],
  };
  assert.equal(
    isQuestionLinkedReply(memOnlyInterviewMsg),
    false,
    "interview reply citing only user_memory must not trigger Reference/Rubric card",
  );

  const realQuestionReply = {
    id: 55,
    role: "assistant",
    status: "completed",
    action: "interview",
    content: "很好，我们对照评分要点复盘。",
    sources: [
      {
        kind: "question",
        id: 10,
        label: "原题",
        text: JSON.stringify({ title: "RAG 混合检索" }),
      },
    ],
  };
  assert.equal(
    isQuestionLinkedReply(realQuestionReply),
    true,
    "interview reply citing an actual question source should still trigger Reference card",
  );
});

test("CitationSourceItem renders clean readable card for memory/skill_state and hides raw JSON", async () => {
  const mod = await import("../src/interview/chat/CitationSourceItem.tsx");
  const html = renderToStaticMarkup(
    h(
      MemoryRouter,
      null,
      h(mod.CitationSourceItem, {
        source: {
          kind: "user_memory",
          id: 2,
          label: "已确认记忆 · ProjectDecision",
          text: JSON.stringify({
            memory_id: 2,
            type: "ProjectDecision",
            content: "核心架构选用了 FastAPI + PostgreSQL。",
            provenance: "user_statement",
            relevance_score: 0.51,
          }),
        },
        isDeveloper: false,
      }),
    ),
  );
  assert.ok(html.includes("核心架构选用了 FastAPI + PostgreSQL。"), "must show clean content");
  assert.ok(!html.includes("relevance_score"), "must not leak relevance_score");
  assert.ok(!html.includes('"memory_id"'), "must not render raw JSON keys");
});

test("Prompt Inspector is strictly gated to Owner/Developer (hidden for standard users and Demo)", async () => {
  const authMod = await import("../src/interview/auth/AuthGate.tsx");
  assert.equal(typeof authMod.canInspectPromptDiagnostics, "function", "canInspectPromptDiagnostics must be exported");

  assert.equal(
    authMod.canInspectPromptDiagnostics({ isOwner: false, isDeveloper: false, accountTier: "standard", activeWorkspace: "user1" }),
    false,
    "standard user must NOT access Prompt Inspector",
  );
  assert.equal(
    authMod.canInspectPromptDiagnostics({ isOwner: true, isDeveloper: true, accountTier: "developer", activeWorkspace: "demo", isDemo: true }),
    false,
    "demo workspace must NOT access Prompt Inspector",
  );
  assert.equal(
    authMod.canInspectPromptDiagnostics({ isOwner: true, isDeveloper: false, accountTier: "standard", activeWorkspace: "personal" }),
    true,
    "owner must access Prompt Inspector",
  );
  assert.equal(
    authMod.canInspectPromptDiagnostics({ isOwner: false, isDeveloper: true, accountTier: "developer", activeWorkspace: "devws" }),
    true,
    "developer tier must access Prompt Inspector",
  );

  // ContextInspector component returns empty markup when standard user
  const { ContextInspector } = await import("../src/interview/chat/ContextInspector.tsx");
  const { WorkspaceSessionContext } = authMod;
  const standardSession = {
    canSignOut: true,
    signOut: () => {},
    account: { id: 9, email: "u@example.com", account_tier: "standard", is_owner: false },
    isOwner: false,
    accountTier: "standard",
    isDeveloper: false,
    authMethod: "password",
    identities: [],
    activeWorkspace: "u9",
    sessionNamespaceKey: "9:u9",
    switchWorkspace: () => {},
    refreshSession: async () => {},
  };
  const standardHtml = renderToStaticMarkup(
    h(
      WorkspaceSessionContext.Provider,
      { value: standardSession },
      h(
        MemoryRouter,
        null,
        h(ContextInspector, {
          open: true,
          tab: "prompt",
          onTabChange: () => {},
          onClose: () => {},
          inspectedMessage: null,
        }),
      ),
    ),
  );
  assert.equal(standardHtml, "", "ContextInspector must render nothing for standard users");

  const claimed = {
    ...standardSession,
    account: { ...standardSession.account, is_owner: true, workspace_slug: "personal" },
    isOwner: true,
    isDeveloper: true,
    activeWorkspace: "personal",
  };
  for (const authMethod of ["password", "oauth"]) {
    const session = { ...claimed, authMethod };
    assert.equal(authMod.canInspectPromptDiagnostics(session), false, "ownership does not change a standard account's trace tier");
    const markup = renderToStaticMarkup(h(WorkspaceSessionContext.Provider, { value: session },
      h(MemoryRouter, null, h(ContextInspector, { open: true, tab: "prompt", inspectedMessage: null }))));
    assert.equal(markup, "");
  }
  const developer = {
    ...standardSession,
    account: { ...standardSession.account, workspace_slug: "u9", account_tier: "developer" },
    isDeveloper: true,
    accountTier: "developer",
  };
  assert.equal(authMod.canInspectPromptDiagnostics(developer), true);
  assert.equal(authMod.canInspectPromptDiagnostics({ ...developer, activeWorkspace: "unrelated" }), false);
  assert.equal(authMod.canInspectPromptDiagnostics({ ...developer, activeWorkspace: "demo" }), false);
  const ownerPat = { ...claimed, account: null, authMethod: "pat" };
  assert.equal(authMod.canInspectPromptDiagnostics(ownerPat), true);
  assert.equal(authMod.canInspectPromptDiagnostics({ ...ownerPat, isOwner: false }), false);
  assert.equal(authMod.canInspectPromptDiagnostics({ ...ownerPat, activeWorkspace: "demo" }), false);

  // Static check that InterviewShell and ChatWorkspace gate prompt inspector triggers via canInspectPromptDiagnostics
  const shellSrc = await readFile(new URL("../src/interview/InterviewShell.tsx", import.meta.url), "utf8");
  const chatSrc = await readFile(new URL("../src/interview/chat/ChatWorkspace.tsx", import.meta.url), "utf8");
  assert.match(shellSrc, /canInspectPromptDiagnostics/, "InterviewShell must gate topbar Prompt Inspector button");
  assert.match(chatSrc, /canInspectPromptDiagnostics/, "ChatWorkspace must gate reply Prompt Inspector triggers");
});


test("task asides use the matching receipt, including historical changes and unfinished streams", () => {
  const receipt = { card_kind: "receipt", resource_ref: "plan_task:24", audit_id: 7 };
  const display = (text, cards = [receipt], status = "completed") =>
    chatModel.presentReply(text, [], false, { status, config_cards: cards });
  const answer = "任务：「复习计划」（计划任务 24），一次性练习，24 分钟。";
  const expected = "任务：「复习计划」（计划任务），一次性练习，24 分钟。";
  assert.equal(display(answer), expected);
  assert.equal(display(answer, [{ card_kind: "receipt", before_summary: '{"task_id":24,"prev_status":"PENDING"}' }]), expected);
  assert.equal(display(answer, [{ card_kind: "receipt", before_summary: '{"title":"incomplete', after_summary: '{"id":24,"due_date":null,"est_minutes":24,"title":"复习计划"}' }]), expected);
  assert.equal(display("已完成（学习任务 #24）。"), "已完成（学习任务）。");
  assert.equal(display("Completed (plan task 24)."), "Completed (plan task).");
  assert.equal(display("Done (PLAN TASK 24)."), "Done (PLAN TASK).");
  for (const last of ["2", "24", "24）", "24），一次性练习"]) {
    assert.doesNotMatch(display("任务：「复习计划」（计划任务 " + last, [], "generating"), /\d/);
  }
  for (const cards of [
    [], [{ ...receipt, card_kind: "deny" }], [{ ...receipt, resource_ref: "note:24", before_summary: '{"task_id":24}' }],
    [{ ...receipt, resource_ref: "plan_task:240" }], [{ card_kind: "receipt", before_summary: '{"task_id":24,' }],
    [{ card_kind: "receipt", after_summary: '{"id":24,"title":"笔记"}' }],
    [{ ...receipt, resource_ref: ["plan_task:24"] }],
  ]) assert.equal(display(answer, cards), answer);
  for (const keep of [
    "其他（计划任务 7）", "计划任务 24 条，任务 24/30，预计 24 分钟。",
    "（计划任务 24 小时）", "项目 22 行。文档 1、文档 5。", "（计划任务 24.5）",
    "字段示例（计划任务 24）原样保留", "`（计划任务 24）`", "~~~txt\n（计划任务 24）\n~~~",
    "字段 `label` 使用（计划任务 24）。", "（计划任务 24）用于 `label`，请原样传入。",
    "字段 `label` 使用（计划任务 24），请传入 `card`。",
  ]) assert.equal(display(keep), keep);
  assert.equal(display("状态：PENDING_APPROVAL。任务（计划任务 24）。字段 `x` 使用（计划任务 24）。"),
    "状态：待确认。任务（计划任务）。字段 `x` 使用（计划任务 24）。");
  assert.equal(display(answer, [{ card_kind: "receipt", before_summary: { task_id: 24 }, after_summary: 24 }]), answer);
});

test("numbered memory asides require actual sources, leaving examples, durations and indices intact", () => {
  const src = [{ kind: "user_memory", id: 4, text: '{"type":"ProjectDecision"}' }];
  const pretty = (s) => chatModel.presentReply(s, src, false);
  const input = "你的自述与此一致（记忆 4：双结构、严格 FIFO）。";
  assert.equal(pretty(input), "你的自述与此一致（项目决策：双结构、严格 FIFO）。");
  assert.equal(chatModel.presentReply(input, [], false), input);
  assert.equal(chatModel.presentReply("Agrees (memory 4: FIFO).", src, true), "Agrees (Project decision: FIFO).");
  for (const keep of ["（记忆 40：FIFO）", "（记忆 4 条）", "练习记忆 4 小时。",
    "时间（记忆 4:30）", "枚举值（记忆 4：FIFO）", "`（记忆 4：FIFO）`", "    （记忆 4：FIFO）",
    "参数 `label` 使用（记忆 4：FIFO）。", "（记忆 4：FIFO）用于 `label`，请原样传入。",
  ]) assert.equal(pretty(keep), keep);
});

test("citation labels and matching assistant memory references hide database ids while preserving quoted code and business numbers", () => {
  const src = { kind: "user_memory", id: 24, label: "已确认记忆 · CareerGoal (user_statement)",
    text: JSON.stringify({ memory_id: 24, type: "CareerGoal", content: "烟雨石楠" }) };
  const text = "来源：已确认的记忆 #24，类型 CareerGoal。题号 #24，记忆 #240，版本 2.4";
  assert.equal(chatModel.presentReply(text, [src], false), "来源：已确认的记忆（求职目标）。题号 #24，记忆 #240，版本 2.4");
  assert.equal(chatModel.presentReply(text, [], false), text);
  assert.equal(chatModel.presentReply("Memory #24 (CareerGoal)", [src], true), "Memory (Career goal)");
  const code = "`记忆 #24`\n```md\n记忆 #24\n```";
  assert.equal(chatModel.presentReply(code, [src], false), code);
  assert.equal(chatModel.parseCitationSource(src, true).title, "Career goal");
  const unknown = chatModel.parseCitationSource({ ...src, text: '{"type":"unknown_kind","content":"原话"}', provenance: "internal_field" });
  assert.equal(unknown.title, "记忆");
  assert.equal(unknown.body, "原话");
  assert.equal(unknown.provenanceLabel, undefined);
  const scope = chatModel.parseCitationSource({kind:"knowledge_document", id:90, label:"本轮资料", provenance:"scope"});
  assert.equal(scope.provenanceLabel, "检索范围");
  assert.match(chatModel.replyProgress("generating", false, ""), /生成回复/);
  assert.equal(chatModel.replyProgress("diagnostic_phase", false, "准备中"), "准备中");
  assert.equal(chatModel.toolDisplayName("query_resources", false), "检索资料");
  assert.equal(chatModel.toolDisplayName("not_a_public_enum", false), "工具调用");
});

test("project provenance in a Markdown aside remains readable without matching card metadata", () => {
  const quote = "只允许确认队头票据（`repository_observation`，见该文件第 1–22 行）。";
  const gap = [{ kind: "scope_gap", provenance: "scope_limitation", text: "范围有限" }];
  assert.equal(chatModel.presentReply(quote, gap, false), "只允许确认队头票据（代码仓库观测，见该文件第 1–22 行）。");
  assert.equal(chatModel.presentReply("我按 `user_statement` 处理", [], false), "我按 用户自述 处理");
  assert.equal(chatModel.presentReply("Evidence (`repository_observation`, see file)", [], true),
    "Evidence (repository observation, see file)");
  const literal = "字段 `repository_observation` 和 `log(user_statement)`。\n\n~~~py\nprint('（`repository_observation`，见文件）')\n~~~";
  assert.equal(chatModel.presentReply(literal, gap, false), literal);
  const call = "检查 render(`repository_observation`, field)";
  assert.equal(chatModel.presentReply(call, gap, false), call);
  const value = "合法枚举值（`repository_observation`，不要改写字符串）。";
  assert.equal(chatModel.presentReply(value, [], false), value);
  assert.equal(chatModel.presentReply(value, [{ provenance: 'repository_observation' }], false), value);
  for (const noun of ["合法枚举值", "字符串", "字段名"]) {
    const definition = noun + "（`repository_observation`，见 API 文档）。";
    assert.equal(chatModel.presentReply(definition, [], false), definition);
  }
  assert.equal(gap[0].text, "范围有限");
});

test("a confirmed source name absorbs its code alias without dropping the version", () => {
  const source = [{ kind: "user_memory", provenance: "user_statement" }];
  const text = "依据：已确认记忆，来源类型为用户自述（`user_statement`，版本 2），原文是 `x = 2`。";
  assert.equal(chatModel.presentReply(text, source, false),
    "依据：已确认记忆，来源类型为用户自述（版本 2），原文是 `x = 2`。");
  assert.equal(chatModel.presentReply("用户自述（`user_statement`）。", source, false), "用户自述。");
  assert.equal(chatModel.presentReply("**用户自述**（`user_statement`，版本 3）。", source, false),
    "**用户自述**（版本 3）。");
  assert.equal(chatModel.presentReply("User statement (`user_statement`, version 2).", source, true),
    "User statement (version 2).");
  assert.equal(chatModel.presentReply("User statement (`user_statement`) and more.", source, true),
    "User statement and more.");
  assert.equal(chatModel.presentReply("来源类型为 `user_statement`，版本 2。", source, false),
    "来源类型为 用户自述，版本 2。");
  assert.equal(chatModel.presentReply("依据为用户自述（`user_statement`，见 `a.md`）。用户自述（`user_statement`）。", source, false),
    "依据为用户自述（见 `a.md`）。用户自述。");
  const repo = [{ provenance: "repository_observation" }];
  assert.equal(chatModel.presentReply("代码仓库观测（`repository_observation`，`a.py:9`）", repo, false),
    "代码仓库观测（`a.py:9`）");
  for (const withoutTag of [[], repo]) assert.equal(chatModel.presentReply(text, withoutTag, false), text);
  for (const literal of [
    "字段 `kind` 允许用户自述（`user_statement`，版本 2）。",
    "输出用户自述（`repository_observation`，版本 2）。",
    "~~~md\n用户自述（`user_statement`，版本 2）。\n~~~",
    "用户自述（`user_statement` + id）。",
    "NotAUser statement (`user_statement`).",
    "该字段叫 `user_statement`。",
  ]) assert.equal(chatModel.presentReply(literal, source, false), literal);
});

test("source labels in API instructions retain the literal to pass", () => {
  const source = [{ kind: "user_memory", provenance: "user_statement" }];
  for (const literal of [
    "合法来源类型为 `user_statement`，请原样传入。",
    "来源类型为 `user_statement`，请原样传入。",
    "来源类型为 `user_statement`，向 `source_type` 原样传入。",
    "允许的来源类型为 `user_statement`，仅限该值。",
    "合法来源类型为用户自述（`user_statement`，版本 2）。",
    "用户自述（`user_statement`），请原样传入。",
    "Allowed source type is `user_statement`; pass it unchanged.",
    "Source type is `user_statement`; pass it unchanged.",
    "Source type is `user_statement`; pass it to `source_type` unchanged.",
    "Use User statement (`user_statement`) verbatim.",
  ]) assert.equal(chatModel.presentReply(literal, source, !/[\u3400-\u9fff]/.test(literal)), literal);
});

test("a source tag can be followed by a separate Markdown file citation", () => {
  const source = [{ kind: "user_memory", provenance: "repository_observation" }];
  for (const ref of ["`src/receipt_queue.py:1-14`", "queue.py:9", "`src/job.ts#L9-L12`"]) {
    const aside = "（`repository_observation`，" + ref + "）";
    const note = "已核对的事实" + aside;
    assert.equal(chatModel.presentReply(note, source, false), "已核对的事实（代码仓库观测，" + ref + "）");
    assert.equal(chatModel.presentReply(note, [], false), note);
    assert.equal(chatModel.presentReply("字段的取值" + aside, source, false), "字段的取值" + aside);
  }
  const examples = "传参 (`repository_observation`, `value`) 和 fn(`repository_observation`, `job.py:4`)";
  assert.equal(chatModel.presentReply(examples, source, false), examples);
  for (const literal of [
    "传参 (`repository_observation`, `job.py:4`)",
    "(`repository_observation`, `job.py:4`)",
    "证据保存在二元组（`repository_observation`，`job.py:4`）",
    "传入以下内容（`repository_observation`，`job.py:4`）",
    "Use the tuple (`repository_observation`, `job.py:4`)",
  ]) {
    assert.equal(chatModel.presentReply(literal, source, false), literal);
    assert.equal(chatModel.presentReply(literal, source, true), literal);
  }
  const report = "本轮已核对的事实作为靶子（`repository_observation`，`src/receipt_queue.py:1-14`）";
  assert.equal(chatModel.presentReply(report, source, false),
    "本轮已核对的事实作为靶子（代码仓库观测，`src/receipt_queue.py:1-14`）");
});

test("a file reference cannot turn a documented literal into a source label", () => {
  for (const sources of [[], [{ kind: "scope_gap" }], [{ provenance: "repository_observation" }]]) {
    for (const subject of ["字段的合法取值", "枚举 `Kind` 允许传入的常量", "配置字段 `item.source` 支持的值"]) {
      const text = subject + "（`repository_observation`，见该文件第 1–22 行）。";
      assert.equal(chatModel.presentReply(text, sources, false), text);
    }
    const sample = "Allowed values of the field `kind` (`repository_observation`, see file).";
    assert.equal(chatModel.presentReply(sample, sources, true), sample);
  }
  const ambiguous = "第一个选项（`repository_observation`，见该文件第 1–22 行）。";
  assert.equal(chatModel.presentReply(ambiguous, [], false), ambiguous);
  const source = "字段由用户选择。只允许确认队头票据（`repository_observation`，见文件）。";
  assert.equal(chatModel.presentReply(source, [{ kind: "scope_gap" }], false),
    "字段由用户选择。只允许确认队头票据（代码仓库观测，见文件）。");
});

test("assistant project and grouped memory references use the attached evidence only", () => {
  const sources = [
    { kind: "project_profile", id: 3, label: "项目资料", provenance: "user_statement" },
    ...[8, 9].map(id => ({
      kind: "user_memory", id, text: JSON.stringify({ type: "ProjectUnderstanding", content: "个人说明" }),
      provenance: "repository_observation",
    })),
  ];
  const display = (s) => chatModel.presentReply(s, sources, false);
  assert.equal(display("项目资料 project_profile #3、已确认记忆 #8/#9，均为 user_statement"),
    "项目资料、已确认记忆（项目认知），均为用户自述");
  assert.equal(display("淡竹（project_id 3，已固定）。记忆条目 8/9 标注为 repository_observation"),
    "淡竹（项目资料，已固定）。记忆（项目认知） 标注为代码仓库观测");
  assert.equal(display("依据（`user_statement`），原文中有 `if user_statement:`。"),
    "依据（用户自述），原文中有 `if user_statement:`。");
  assert.equal(display("```py\nuser_statement\n```"), "```py\nuser_statement\n```");
  const untouched = "项目 #18 里有 8/9 个键，版本 3.8，版本 #3，记忆 #8/#42。`project_id=3`\n```python\nproject_id = 3\n```";
  assert.equal(display(untouched), untouched);
  assert.equal(display("project_id=30"), "project_id=30");
  assert.equal(chatModel.presentReply("project_profile #3 from user_statement", sources, true),
    "Project profile from user statement");
  assert.equal(chatModel.parseCitationSource({ kind: "user_memory", label: "记录 (learning_record)",
    provenance: "learning_record", text: "概念回顾" }).provenanceLabel, "练习记录");
  assert.deepEqual(chatModel.parseCitationSource({ kind: "project_profile", id: 3,
    text: JSON.stringify({ project_id: 3, source_kind: "text_import", source_revision: "abc", title: "淡竹" }) }).metaTags, []);
});

test("exam links lose database numbers only in matching prose and citation headings", () => {
  const src = { kind: "exam_report", id: 20, label: "真人语音模拟面试 #20 诊断战报：语音模拟面试 (15m)",
    provenance: "voice_mock_report", text: JSON.stringify({ exam_id: 20, kind: "voice_mock", generation_mode: "llm",
      overall_score: 58, executive_summary: "请补全工具权限和超时处理。" }) };
  const msg = "语音模拟面试 #20 里，考试 #20 第 2 题。题号 #20、考试 #201、`考试 #20`。";
  assert.equal(chatModel.presentReply(msg, [src], false), "语音模拟面试里，考试第 2 题。题号 #20、考试 #201、`考试 #20`。");
  assert.equal(chatModel.presentReply(msg, [{ ...src, kind: "project_profile" }], false), msg);
  assert.equal(chatModel.presentReply("Exam #20 question 4, example #20", [src], true), "Exam question 4, example #20");
  const {title,body,metaTags} = chatModel.parseCitationSource(src);
  assert.doesNotMatch(title, /#20/);
  assert.match(body, /工具权限/);
  assert.match(JSON.stringify(metaTags), /58/);
  assert.doesNotMatch(JSON.stringify(metaTags), /exam_id|voice_mock|llm|overall_score/);
  assert.equal(src.label.includes("#20"), true, "stored evidence is immutable");
});

test("review citations display meaningful excerpts even for arrays or a cut-off source", () => {
  const review = (kind, data) => chatModel.parseCitationSource({
    kind, id: 20, label: "考试 #13 第 2 题评分依据与失分 Rubric",
    text: typeof data === "string" ? data : JSON.stringify(data),
  });
  const assessment = review("exam_question_assessment", [{ verdict: "PARTIAL", question: "为什么不用同步重试？",
    score_10: 6, missing_points: ["超时预算"], interviewer_insight: "缺少边界条件" }]);
  assert.match(assessment.body, /同步重试/);
  assert.match(assessment.body, /超时预算/);
  assert.doesNotMatch(assessment.title + assessment.body, /#13|Rubric|PARTIAL|verdict|\[\{/);
  const old = review("exam_question_stem", '{"exam_id":13, "format":"open", "title":"优化内存", "reference_answer":"截断');
  assert.match(old.title + old.body, /优化内存/);
  assert.doesNotMatch(JSON.stringify([old.title,old.body,old.metaTags]), /exam_id|open|#13/);
  const answer = '{"id":42,"message":"用户原答 #13"}';
  assert.equal(review("exam_user_answer", answer).body, answer);
  const graded = review("exam_question_assessment", {verdict:"PARTIAL",points:0,max_points:5,judge_version:"judge-v2",advice:"请补充证据。"});
  assert.match(graded.body, /请补充证据/);
  assert.match(JSON.stringify(graded.metaTags), /0\s*\/\s*5/);
  assert.doesNotMatch(JSON.stringify(graded.metaTags), /PARTIAL|judge-v2|max_points/);
  const skill = review("skill_state", { "知识点 ID": 4, "证据状态": "BELOW_TARGET", "证据数": 5 });
  assert.match(JSON.stringify(skill.metaTags), /低于目标/);
  assert.doesNotMatch(JSON.stringify(skill.metaTags), /知识点 ID|BELOW_TARGET/);
  const docs = review("voice_rag_materials", [{doc_id: 292, title: "检索", snippet: "文档原句"}]);
  assert.match(docs.body, /文档原句/);
  assert.doesNotMatch(docs.body, /doc_id|292/);
});

test("Old interview replies show human labels while preserving code samples", () => {
  const code = "`SOURCE_ANALYSIS_LOCAL_ONLY`\n```text\n烈度：devil（DEVICE_OFFLINE）\n```";
  const text = "烈度：devil，无法读取源码（SOURCE_ANALYSIS_LOCAL_ONLY）。\n" + code;
  assert.equal(chatModel.presentReply(text, [], false), "烈度：高压追问，无法读取源码（仅限本机自托管）。\n" + code);
  assert.equal(chatModel.presentReply("读不到（`SOURCE_ANALYSIS_LOCAL_ONLY`）", [], false), "读不到（仅限本机自托管）");
  assert.equal(chatModel.presentReply("the devil is in the details", [], true), "the devil is in the details");
});

test("study dialogue localizes operation labels without rewriting code examples", () => {
  const code = "`PRACTICE`\n```sql\nSELECT 'PENDING_APPROVAL';\n```";
  const raw = "待审批（PENDING_APPROVAL），类型：练习任务（PRACTICE），状态：PENDING_APPROVAL\n" + code;
  assert.equal(chatModel.presentReply(raw, [], false), "待审批，类型：练习任务，状态：待确认\n" + code);
});

test("approval state in assistant narration is readable before and after a reload", () => {
  const message = "待确认卡已生成，当前是 **`PENDING_APPROVAL`**，尚未入库。";
  assert.equal(chatModel.presentReply(message, [], false), "待确认卡已生成，当前是 **待确认**，尚未入库。");
  assert.equal(chatModel.presentReply("当前是 PENDING_APPROVAL，尚未入库。", [], false), "当前是 待确认，尚未入库。");
  assert.equal(chatModel.presentReply("Status: `PENDING_APPROVAL`", [], true), "Status: awaiting approval");
  const literal = "枚举 `PENDING_APPROVAL` 代表什么？\n```py\n状态：PENDING_APPROVAL\n```";
  assert.equal(chatModel.presentReply(literal, [], false), literal);
});

test("local source denials in prose have readable labels, source examples stay verbatim", () => {
  const id = "SOURCE_DISCLOSURE_NOT_AUTHORIZED";
  assert.equal(chatModel.presentReply("返回的错误码是 `"+id+"`。", [], false), "返回的错误码是 源码读取未授权。");
  assert.equal(chatModel.presentReply("访问被拒（"+id+"）", [], false), "访问被拒（源码读取未授权）");
  assert.equal(chatModel.presentReply("Error code: "+id, [], true), "Error code: source access not authorized");
  for (const value of [id, "`"+id+"`"]) {
    const row = "| 读取文件 | "+value+"：本机未授权 |\n";
    assert.equal(chatModel.presentReply(row, [], false), "| 读取文件 | 源码读取未授权：本机未授权 |\n");
  }
  assert.equal(chatModel.presentReply("原因是 "+id+"。", [], false), "原因是 源码读取未授权。");
  assert.equal(chatModel.presentReply("设备返回：`LOCAL_REPOSITORY_CONSENT_REQUIRED`", [], false), "设备返回：请在本机授权访问此仓库");
  assert.equal(chatModel.presentReply("| **`LOCAL_ACTION_REQUIRED`** |", [], true), "| **action required on your device** |");
  assert.equal(chatModel.presentReply("常量 `"+id+"` 的值", [], false), "常量 `"+id+"` 的值");
  const code = "枚举 `"+id+"` 的含义\n```text\n错误码是 "+id+"\n```";
  assert.equal(chatModel.presentReply(code, [], false), code);
});

test("translate only cited memory categories in prose, including compact code labels", () => {
  const sources = [{ kind: "user_memory", id: 2, text: JSON.stringify({ type: "CareerGoal" }) }];
  const display = (s, en = false) => chatModel.presentReply(s, sources, en);
  assert.equal(display("这条已确认的 CareerGoal 记忆"), "这条已确认的 求职目标 记忆");
  assert.equal(display("这条 **CareerGoal** 记忆"), "这条 **求职目标** 记忆");
  assert.equal(display("记忆类别：`CareerGoal`"), "记忆类别：求职目标");
  assert.equal(display("A `CareerGoal` memory", true), "A Career goal memory");
  assert.equal(display("ProjectDecision 记忆"), "ProjectDecision 记忆");
  assert.equal(display("type CareerGoal = string; `CareerGoal`"), "type CareerGoal = string; `CareerGoal`");
  assert.equal(display("```text\nCareerGoal 记忆\n```"), "```text\nCareerGoal 记忆\n```");
  assert.equal(chatModel.presentReply("CareerGoal 记忆", [], false), "CareerGoal 记忆");
});

test("backed memory source lines show readable labels without changing technical examples", () => {
  const rows = [{ id: 28, kind: "user_memory", text: '{"type":"CareerGoal"}' }];
  const display = (s, en = false) => chatModel.presentReply(s, rows, en);
  const sample = "- 依据来源：CareerGoal（类型：职业目标）个人自述，已确认。";
  assert.equal(display(sample), "- 依据来源：求职目标（类型：职业目标）个人自述，已确认。");
  assert.equal(display("**来源：** `CareerGoal`，已确认。"), "**来源：** 求职目标，已确认。");
  assert.equal(display("证据来源：**CareerGoal**。"), "证据来源：**求职目标**。");
  assert.equal(display("Memory source: CareerGoal (type: goal).", true), "Memory source: Career goal (type: goal).");
  assert.equal(display("Source: `CareerGoal`.", true), "Source: Career goal.");
  assert.equal(chatModel.presentReply(sample, [], false), sample);
  for (const literal of [
    "依据来源：ProjectIssue（类型：项目风险）", "依据来源：CareerGoal.ts", "Source: CareerGoal()", "来源：CareerGoal/README.md",
    "来源：CareerGoal::identifier", "来源：CareerGoal.prototype", "代码来源：CareerGoal", "DataSource: CareerGoal",
    "Source: CareerGoal(profile)", "来源：CareerGoal(id, name)", "来源：CareerGoal [示例](./demo)",
    "来源：CareerGoal (id, name)", "来源：`CareerGoal` (id, name)", "来源：CareerGoal (input)",
    "Source: CareerGoal(type = profile)", "来源：`CareerGoal` (type = profile)",
    "Source: CareerGoal(confirmed)", "Source: CareerGoal(type)", "来源：CareerGoal(type == other)",
    "Source: CareerGoal (confirmed)", "来源：CareerGoal(type := val)", "来源：CareerGoal(type::id)",
    "参数 `kind` 的依据来源：CareerGoal。", "字段 `source`，来源：`CareerGoal`。",
    "```txt\n依据来源：CareerGoal\n```",
    "来源：`CareerGoal`，请向 `type` 原样传入。", "Source: CareerGoal (pass the string verbatim).",
    "参看 [来源：CareerGoal](./guide)", "来源：CareerGoal = 1",
  ]) assert.equal(display(literal), literal);
});

test("self-reported memory citations use the current source type without changing literal identifiers", () => {
  const source = { id: 2, kind: "user_memory", text: '{"type":"CareerGoal","content_truncated":true}' };
  const display = (text, en = false) => chatModel.presentReply(text, [source], en);
  const claim = "来源是本人的 CareerGoal 自述记录（用户自述，属已确认记忆）。";
  assert.equal(display(claim), "来源是本人的 求职目标 自述记录（用户自述，属已确认记忆）。");
  assert.equal(display("依据用户的 **CareerGoal** 个人自述。"), "依据用户的 **求职目标** 个人自述。");
  assert.equal(display("来自你的 `CareerGoal` 自述条目。"), "来自你的 求职目标 自述条目。");
  assert.equal(display("From your self-reported CareerGoal entry.", true), "From your self-reported Career goal entry.");
  assert.equal(chatModel.presentReply(claim, [], false), claim);
  assert.equal(chatModel.presentReply(claim, [{ ...source, kind: "project_profile" }], false), claim);
  for (const literal of [
    "来源是本人的 ProjectIssue 自述记录。", "依据用户的 CareerGoal.ts 自述记录。", "来源是本人的 CareerGoal()。",
    "来源是本人的 CareerGoal 自述记录，请原样传入。", "字段 `type` 的来源是本人的 `CareerGoal` 自述记录。",
    "参见 [CareerGoal 自述记录](./example)", "来源是本人的 `CareerGoal 自述记录`。",
    "来源是本人的目标类 CareerGoal 自述记录。", "来源是本人的 CareerGoal 自述记录.md。",
    "From your self-reported CareerGoal.entry.", "The field from your self-reported `CareerGoal` entry is required.",
    "```txt\n" + claim + "\n```",
  ]) assert.equal(display(literal), literal);
});

test("translate a parenthesized memory attribution without rewriting examples or ordinals", () => {
  const source = { kind: "user_memory", id: 9, text: JSON.stringify({ type: "CareerGoal" }) };
  const display = (text, en = false) => chatModel.presentReply(text, [source], en);
  const quote = "依据你已确认的个人自述记忆（CareerGoal，第八项记录了目标）。";
  assert.equal(display(quote), "依据你已确认的个人自述记忆（求职目标，第八项记录了目标）。");
  assert.equal(display("个人自述记忆（`CareerGoal`，版本 2）"), "个人自述记忆（求职目标，版本 2）");
  assert.equal(display("Confirmed memory (**CareerGoal**, item 38).", true),
    "Confirmed memory (**Career goal**, item 38).");
  assert.equal(chatModel.presentReply(quote, [], false), quote);
  for (const literal of [
    "已确认记忆（ProjectDecision，历史）", "已确认记忆（CareerGoal.json，见文件）",
    "已确认记忆（CareerGoal()）", "记忆函数（CareerGoal，arg）",
    "[下载](docs/已确认记忆(CareerGoal).md)", "[下载](docs/已确认记忆（CareerGoal）.md)",
    "docs/已确认记忆（CareerGoal）.md", "执行已确认记忆(`CareerGoal`, profile)",
    "运行已确认记忆(CareerGoal, profile)", "![引用](docs/自述记忆（CareerGoal）.jpg)",
    "[doc]: docs/已确认记忆（CareerGoal）.md", "[已确认记忆（CareerGoal）][raw]",
    "Confirmed memory (CareerGoal).md", "user.confirmed memory (CareerGoal, key)",
    "Open Confirmed memory (CareerGoal)-v2.md", "打开文件：已确认记忆（CareerGoal）备份.md",
    "文件名为 已确认记忆（CareerGoal，用户自述）", "Confirmed memory (CareerGoal, self-report).txt",
    "文件路径是 /tmp/已确认记忆（CareerGoal，2026）/README", "C:\\Docs\\已确认记忆（CareerGoal，副本）.txt",
    "See the file Confirmed memory (CareerGoal, revision two)", "已确认记忆（CareerGoal）_2026",
    "Open Confirmed memory (CareerGoal) final.md", "参见文件夹 已确认记忆（CareerGoal）。",
    "字段 kind 的已确认记忆（CareerGoal，枚举）", "用户自述记忆（`CareerGoal`，原样传入）。",
    "~~~txt\n" + quote + "\n~~~",
  ]) assert.equal(display(literal), literal);
});

test("a cited memory aside may lead straight into Chinese prose", () => {
  const memory = { kind: "user_memory", id: 11, text: JSON.stringify({ type: "CareerGoal" }) };
  const display = (text, english = false) => chatModel.presentReply(text, [memory], english);
  const raw = "你的已确认记忆（CareerGoal，个人自述）中明确写到“保留验证时间”。";
  assert.equal(display(raw), "你的已确认记忆（求职目标，个人自述）中明确写到“保留验证时间”。");
  assert.equal(display(raw, true), "你的已确认记忆（Career goal，个人自述）中明确写到“保留验证时间”。");
  assert.equal(display("已确认的记忆（`CareerGoal`）里有这条记录。"), "已确认的记忆（求职目标）里有这条记录。");
  assert.equal(display("已确认记忆（**CareerGoal**）记录了方向。"), "已确认记忆（**求职目标**）记录了方向。");
  assert.equal(chatModel.presentReply(raw, [], false), raw);
  assert.equal(chatModel.presentReply(raw, [{ ...memory, kind: "project_profile" }], false), raw);
  for (const literal of [
    "已确认记忆（ProjectIssue）中有说明。", "已确认记忆（CareerGoal）样本.csv",
    "已确认记忆（CareerGoal）归档/原文", "已确认记忆（CareerGoal）备份\\文件",
    "字段值为已确认记忆（CareerGoal）里的类型。", "已确认记忆（CareerGoal）原样传入。",
    "`" + raw + "`", "~~~text\n" + raw + "\n~~~", "[查看](./已确认记忆（CareerGoal）示例)",
  ]) assert.equal(display(literal), literal);
});

test("preserve folder names followed by a file description, including quoted labels", () => {
  const source = { kind: "user_memory", id: 11, text: JSON.stringify({ type: "CareerGoal" }) };
  const display = (text, en = false) => chatModel.presentReply(text, [source], en);
  for (const literal of [
    "请打开“已确认记忆（CareerGoal）备份”文件夹。",
    "请打开名为“已确认记忆（CareerGoal）备份”的文件夹。",
    "请阅读“已确认记忆（CareerGoal）摘要”附件。",
    "检查 **“已确认记忆（CareerGoal）备份”** 文件夹。",
    "请检查名为 **「你的已确认记忆（CareerGoal）备份」** 的文件夹。",
    "下载“已确认记忆（CareerGoal）摘要”这个文档。",
    "把「已确认记忆（CareerGoal）导出」的目录名贴出来。",
    "将 “已确认记忆（CareerGoal）导出” 作为工作目录。",
    "在『已确认记忆（CareerGoal）摘要』这一文件夹里查找。",
    "查看名为‘已确认记忆（CareerGoal）导出’的原始文件。",
    "See the ‘Confirmed memory (CareerGoal) archive’ folder.",
    "The \"Confirmed memory (CareerGoal)\" filename cannot change.",
    "请打开“已确认记忆（CareerGoal）备份”这个文件夹。",
    "‘已确认记忆（CareerGoal）备份’是文件夹名称。",
    "「已确认记忆（CareerGoal，用户自述）备份」，是目录名。",
    "请用《已确认记忆（CareerGoal）备份》作为附件名。",
    "\"已确认记忆（CareerGoal）备份\" is a folder.",
    "Open the 'Confirmed memory (CareerGoal)备份' directory.",
    "请打开“你的已确认记忆（CareerGoal）备份”这个文件夹。",
    "『已确认的个人自述记忆（CareerGoal）备份』为旧文件名。",
    "“**已确认记忆（CareerGoal）备份**”是另一个目录。",
    "请打开名为 已确认记忆（CareerGoal）备份 的文件夹。",
    "Confirmed memory (CareerGoal) is a filename.",
    "已确认记忆（CareerGoal）备份是个文件夹。",
    "已确认记忆（CareerGoal）是目录名。",
    "请打开“已确认记忆（`CareerGoal`）备份”这个文件夹。",
    "请打开“已确认记忆（**CareerGoal**）备份”这个文件夹。",
  ]) {
    assert.equal(display(literal), literal);
    assert.equal(display(literal, true), literal);
  }
  const prose = "已有记录。你的已确认记忆（CareerGoal，个人自述）中写到“请先看这个文件”。";
  assert.equal(display("你的已确认记忆（CareerGoal）里提到过文件。"), "你的已确认记忆（求职目标）里提到过文件。");
  assert.equal(display("已确认记忆（CareerGoal）中有这条描述。下一句是目录名。"), "已确认记忆（求职目标）中有这条描述。下一句是目录名。");
  for (const citation of [
    "依据“已确认记忆（CareerGoal）”，请先核对项目文件。",
    "根据“已确认记忆（CareerGoal）”整理附件。",
    "依据“已确认记忆（CareerGoal）”中的目标，打开项目目录。",
    "根据“已确认记忆（CareerGoal）”里的说明，文件名应保持不变。",
    "依据‘已确认记忆（CareerGoal）’里的目标调整目录结构。",
    "Based on \"Confirmed memory (CareerGoal)\", please review the file.",
  ]) {
    assert.equal(display(citation), citation.replace("CareerGoal", "求职目标"));
    assert.equal(display(citation, true), citation.replace("CareerGoal", "Career goal"));
  }
  assert.equal(display(prose), prose.replace("CareerGoal", "求职目标"));
  assert.equal(display("说明写着“已确认记忆（CareerGoal）里有方向”。"), "说明写着“已确认记忆（求职目标）里有方向”。");
  assert.equal(display("依据已确认记忆（CareerGoal）记录的文件路径。"), "依据已确认记忆（求职目标）记录的文件路径。");
  assert.equal(display("“已确认记忆（CareerGoal）中有说明”。打开文件。"), "“已确认记忆（求职目标）中有说明”。打开文件。");
});

test("localize confirmed memory titles and attributed counts, keeping identifiers in code", () => {
  const source = (id, type) => ({ kind: "user_memory", id, text: JSON.stringify({ type }) });
  const sources = [source(26, "CareerGoal"), source(7, "ProjectDecision"), source(5, "ProjectDecision")];
  const display = (s, en = false) => chatModel.presentReply(s, sources, en);
  assert.equal(display("依据「已确认记忆 · CareerGoal（个人自述，用户口述）」的记录"),
    "依据「已确认记忆 · 求职目标（个人自述，用户口述）」的记录");
  assert.equal(display("已确认记忆 · `CareerGoal`（版本 2）"), "已确认记忆 · 求职目标（版本 2）");
  assert.equal(display("Confirmed memory · **CareerGoal**", true), "Confirmed memory · **Career goal**");
  assert.equal(display("之前的两条 ProjectDecision 属于**用户自述**，我逐条做了核对。"),
    "之前的两条 项目决策 属于**用户自述**，我逐条做了核对。");
  assert.equal(display("这两条 `ProjectDecision` 来自项目资料。"), "这两条 项目决策 来自项目资料。");
  assert.equal(display("用户记忆 #26。已确认记忆 · CareerGoal。参数 `items` 中的两条 ProjectDecision 来自旧接口。"),
    "用户记忆（求职目标）。已确认记忆 · 求职目标。参数 `items` 中的两条 ProjectDecision 来自旧接口。");
  assert.equal(display("已确认记忆 memory:26（类型 CareerGoal，来源标注 user_statement）"),
    "已确认记忆（类型 求职目标，来源标注用户自述）");
  for (const literal of [
    "已确认记忆 · WorkingFocus", "memory:26 MB", "已确认记忆 memory:18（类型 CareerGoal）",
    "已确认记忆 memory:26（类型 ProjectDecision）", "两条 `ProjectDecision` 实例",
    "参数里这两条 `ProjectDecision` 来自旧接口，类型名请原样传入。",
    "参数里这两条 ProjectDecision 来自旧接口，类型名请原样传入。",
    "字段 `kind` 的两条 ProjectDecision 来自旧接口。",
    "两条 ProjectDecision 来自旧接口，向 `type` 原样传入。",
    "两条 `ProjectDecision` 来自旧接口，向 `type` 原样传入。",
    "The field `kind` takes the value from Confirmed memory · `CareerGoal`.",
    "const x = new ProjectDecision();", "~~~txt\n已确认记忆 · CareerGoal\n~~~",
  ]) assert.equal(display(literal), literal);
  const known = ["Identity", "StandingRule", "CareerGoal", "Preference", "LearningPreference",
    "ProjectDecision", "ProjectUnderstanding", "ProjectIssue", "KnowledgeGapSignal", "LearningObservation",
    "WorkingFocus", "EpisodicNote", "Feedback"];
  for (const type of known) {
    const title = "已确认记忆 · " + type;
    const translated = chatModel.presentReply(title, [source(42, type)], false);
    assert.match(translated, /^已确认记忆 · [\u3400-\u9fff]+$/);
    assert.equal(chatModel.presentReply(title, [], false), title);
  }
});

test("translations respect Markdown code boundaries and preserve original source bytes", () => {
  const sources = [{ kind: "user_memory", id: 2, text: JSON.stringify({ type: "CareerGoal" }) }];
  const code = 'const label = "CareerGoal 记忆";';
  for (const snippet of [
    "~~~js\n" + code + "\n~~~",
    "    " + code + "\n    const result = '状态：PENDING_APPROVAL';",
    "\t" + code,
    "~~~~js\n~~~\n" + code + "\n~~~~",
    "````js\n```\n" + code + "\n````",
    "``a ` " + code + " ` b``",
    "> ~~~js\r\n> " + code + "\r\n> ~~~",
    "- example\n\n      " + code,
  ]) {
    const source = snippet + "\n\n这条 CareerGoal 记忆。";
    assert.equal(chatModel.presentReply(source, sources, false), snippet + "\n\n这条 求职目标 记忆。");
  }
  const partial = "~~~js\n" + code;
  assert.equal(chatModel.presentReply(partial, sources, false), partial);
});
