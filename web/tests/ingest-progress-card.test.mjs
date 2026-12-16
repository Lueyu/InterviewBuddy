import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { IngestProgressCard } from "../src/interview/chat/IngestProgressCard.tsx";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (node.children) return node.children.map(collectText).join(" ");
  return "";
}

test("IngestProgressCard renders awaiting_user_auth code & safe link, Top-3 repo picker, queued_offline, and login_wall", async (t) => {
  const prevNav = globalThis.navigator;
  const copied = [];
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: {
      clipboard: {
        writeText: async (text) => {
          copied.push(text);
        },
      },
    },
  });
  t.after(() => {
    if (prevNav === undefined) delete globalThis.navigator;
    else Object.defineProperty(globalThis, "navigator", { configurable: true, value: prevNav });
  });

  // 1. awaiting_user_auth via PolicyDecisionCard dispatch + string DeviceTask ID polling via IngestProgressCard
  let authTree;
  await act(async () => {
    authTree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "awaiting_user_auth",
            title: "GitHub 设备码授权",
            url: "https://github.com/Lueyu/private-repo",
            task_id: "dt_test_poll_99",
            user_code: "WDJB-MJHT",
            verification_uri: "https://github.com/login/device",
          },
        }),
      ),
    );
  });
  const authText = collectText(authTree.toJSON());
  assert.match(authText, /WDJB-MJHT/);
  assert.match(authText, /打开授权页/);
  assert.match(authText, /刷新进度/);

  const polledIds = [];
  let directAuthTree;
  await act(async () => {
    directAuthTree = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "awaiting_user_auth",
            title: "GitHub 设备码授权",
            url: "https://github.com/Lueyu/private-repo",
            task_id: "dt_test_poll_99",
            user_code: "WDJB-MJHT",
            verification_uri: "https://github.com/login/device",
          },
          onPollTask: async (tid) => {
            polledIds.push(tid);
          },
        }),
      ),
    );
  });
  const pollBtn = directAuthTree.root.find((n) => n.type === "button" && collectText(n).includes("刷新"));
  await act(async () => {
    await pollBtn.props.onClick();
  });
  assert.deepEqual(polledIds, ["dt_test_poll_99"]);
  const authLink = authTree.root.find((n) => n.type === "a" && collectText(n).includes("打开授权页"));
  assert.equal(authLink.props.href, "https://github.com/login/device");
  assert.equal(authLink.props.target, "_blank");
  assert.equal(authLink.props.rel, "noopener noreferrer");

  const copyBtn = authTree.root.find((n) => n.type === "button" && collectText(n).includes("复制"));
  await act(async () => {
    await copyBtn.props.onClick();
  });
  assert.equal(copied[0], "WDJB-MJHT");

  // 2. code_profile Top-3 repo picker triggers onSelectRepos
  const pickedCalls = [];
  let pickerTree;
  await act(async () => {
    pickerTree = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "shallow_ready",
            link_type: "code_profile",
            title: "选择要导入的仓库（Top 3）",
            repo_choices: [
              { full_name: "Lueyu/repo-1", html_url: "https://github.com/Lueyu/repo-1", language: "Python", stars: 42 },
              { full_name: "Lueyu/repo-2", html_url: "https://github.com/Lueyu/repo-2", language: "TypeScript", stars: 25 },
              { full_name: "Lueyu/repo-3", html_url: "https://github.com/Lueyu/repo-3", language: "Go", stars: 10 },
            ],
          },
          onSelectRepos: async (urls) => {
            pickedCalls.push(urls);
          },
        }),
      ),
    );
  });
  const importOneBtn = pickerTree.root.find((n) => n.type === "button" && collectText(n).includes("Lueyu/repo-1"));
  await act(async () => {
    await importOneBtn.props.onClick();
  });
  assert.deepEqual(pickedCalls[0], ["https://github.com/Lueyu/repo-1"]);

  const importAllBtn = pickerTree.root.find((n) => n.type === "button" && collectText(n).includes("Top 3"));
  await act(async () => {
    await importAllBtn.props.onClick();
  });
  assert.deepEqual(pickedCalls[1], [
    "https://github.com/Lueyu/repo-1",
    "https://github.com/Lueyu/repo-2",
    "https://github.com/Lueyu/repo-3",
  ]);

  // 3. A historical /plugins recovery link opens the paired computer settings.
  let offlineTree;
  await act(async () => {
    offlineTree = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "queued_offline",
            title: "设备离线排队中",
            url: "https://github.com/Lueyu/CareerPilot",
            queued_offline: true,
            ui_navigate: "/plugins",
          },
        }),
      ),
    );
  });
  assert.match(collectText(offlineTree.toJSON()), /离线|排队/);
  assert.match(collectText(offlineTree.toJSON()), /interviewbuddy daemon start/);
  assert.doesNotMatch(collectText(offlineTree.toJSON()), /source\.import_url/);
  assert.ok(offlineTree.root.findAllByProps({ href: "/settings?tab=devices" }).length > 0);

  // 4. login_wall renders friendly extension & screenshot guidance without password input
  let lwTree;
  await act(async () => {
    lwTree = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "login_wall",
            title: "需要本人浏览器抓取或截图导入",
            platform_label: "Boss直聘",
            guidance_zh: "请使用浏览器插件在已登录页面一键抓取，或上传手机截图提取经历。",
          },
        }),
      ),
    );
  });
  const lwText = collectText(lwTree.toJSON());
  assert.match(lwText, /浏览器插件/);
  assert.match(lwText, /截图/);
  assert.equal(lwTree.root.findAll((n) => n.type === "input" && n.props.type === "password").length, 0);
});

test("PWA manifest.webmanifest and index.html register Android Share Target", () => {
  const manifestRaw = readFileSync(resolve(WEB_ROOT, "public/manifest.webmanifest"), "utf8");
  const manifest = JSON.parse(manifestRaw);
  assert.equal(manifest.share_target?.action, "/chat?share_capture=1");
  assert.equal(manifest.share_target?.method, "POST");
  assert.equal(manifest.share_target?.enctype, "multipart/form-data");
  assert.equal(manifest.share_target?.params?.title, "title");
  assert.equal(manifest.share_target?.params?.text, "text");
  assert.equal(manifest.share_target?.params?.url, "url");
  assert.ok(
    Array.isArray(manifest.share_target?.params?.files) &&
      manifest.share_target.params.files.some(
        (f) => f.name === "images" && Array.isArray(f.accept) && f.accept.includes("image/*"),
      ),
  );

  const html = readFileSync(resolve(WEB_ROOT, "index.html"), "utf8");
  assert.match(html, /<link\s+rel=["']manifest["']\s+href=["']\/manifest\.webmanifest["']/i);
});

test("IngestProgressCard login_wall triggers extension capture, screenshot merge upload, item edit/delete, and commit", async (t) => {
  const prevFetch = globalThis.fetch;
  const prevChrome = globalThis.chrome;
  const prevExtId = globalThis.__IB_EXTENSION_ID__;

  const fetchCalls = [];
  const runtimeMessages = [];
  const effectsSeen = [];

  globalThis.fetch = async (url, init = {}) => {
    fetchCalls.push({ url: String(url), method: init.method || "GET", body: init.body });
    if (String(url).endsWith("/captures/screenshots")) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            ok: true,
            status: "preview_ready",
            capture_id: "cap_shot_99",
            image_count: 2,
            merged_lines: ["字节跳动 · 高级后端工程师", "主导网关优化", "广告噪音行"],
            preview: {
              target_kind: "profile_experience",
              title: "字节跳动 · 高级后端工程师",
              organization: "字节跳动",
              role: "高级后端工程师",
              period: "2023.01 - 2026.01",
              highlights: ["主导网关优化", "广告噪音行"],
              summary: "负责推荐网关高并发重构。",
              provider: "zhipin",
              url: "https://www.zhipin.com/web/geek/resume",
            },
          };
        },
      };
    }
    if (String(url).endsWith("/captures/commit")) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            ok: true,
            status: "committed",
            resource_kind: "profile_experience",
            resource_id: 42,
            client_effects: [{ type: "refresh_context" }],
          };
        },
      };
    }
    if (String(url).endsWith("/devices/pair/start")) {
      return {
        ok: true,
        status: 200,
        async json() {
          return { pairing_code: "654321", expires_in_seconds: 600 };
        },
      };
    }
    return { ok: true, status: 200, async json() { return {}; } };
  };

  t.after(() => {
    globalThis.fetch = prevFetch;
    if (prevChrome === undefined) delete globalThis.chrome;
    else globalThis.chrome = prevChrome;
    if (prevExtId === undefined) delete globalThis.__IB_EXTENSION_ID__;
    else globalThis.__IB_EXTENSION_ID__ = prevExtId;
  });

  // 1. Without extension installed -> opens install/pairing guide & fetches 6-digit pairing code cleanly
  delete globalThis.chrome;
  delete globalThis.__IB_EXTENSION_ID__;
  let guideTree;
  await act(async () => {
    guideTree = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "login_wall",
            title: "Boss直聘受登录保护",
            url: "https://www.zhipin.com/web/geek/resume",
            provider: "zhipin",
          },
        }),
      ),
    );
  });
  const extBtnNoRuntime = guideTree.root.find(
    (n) => n.type === "button" && collectText(n).includes("用浏览器插件一键抓取"),
  );
  await act(async () => {
    await extBtnNoRuntime.props.onClick();
  });
  assert.match(collectText(guideTree.toJSON()), /配对|安装/);
  assert.equal(guideTree.root.findAll((n) => n.type === "input" && n.props.type === "password").length, 0);

  const pairCodeBtn = guideTree.root.find((n) => n.type === "button" && collectText(n).includes("获取配对码"));
  await act(async () => {
    await pairCodeBtn.props.onClick();
  });
  assert.match(collectText(guideTree.toJSON()), /654321/);

  // 2. With extension runtime available -> invokes chrome.runtime.sendMessage
  globalThis.__IB_EXTENSION_ID__ = "ib-ext-prod-id";
  globalThis.chrome = {
    runtime: {
      sendMessage(extId, message, cb) {
        runtimeMessages.push({ extId, message });
        cb({
          ok: true,
          capture_id: message.capture_id,
          preview: {
            target_kind: "jd",
            title: "AI Agent 工程师 JD",
            organization: "星河智能",
            role: "AI Agent 工程师",
            period: "",
            highlights: ["熟悉 Tool Calling", "无用页脚"],
            summary: "负责智能体架构。",
            provider: "zhipin",
            url: message.url,
          },
        });
      },
    },
  };

  let extTree;
  await act(async () => {
    extTree = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "login_wall",
            title: "Boss直聘受登录保护",
            url: "https://www.zhipin.com/job_detail/123.html",
            provider: "zhipin",
          },
          onClientEffects: (eff) => effectsSeen.push(...eff),
        }),
      ),
    );
  });

  const extBtn = extTree.root.find((n) => n.type === "button" && collectText(n).includes("用浏览器插件一键抓取"));
  await act(async () => {
    await extBtn.props.onClick();
  });
  assert.equal(runtimeMessages.length, 1);
  assert.equal(runtimeMessages[0].extId, "ib-ext-prod-id");
  assert.equal(runtimeMessages[0].message.type, "IB_CAPTURE_URL");
  assert.equal(runtimeMessages[0].message.url, "https://www.zhipin.com/job_detail/123.html");
  assert.equal(runtimeMessages[0].message.capture_id !== "", true);
  const extTitleInput = extTree.root.find((n) => n.type === "input" && n.props["aria-label"] === "预览标题");
  const extOrgInput = extTree.root.find((n) => n.type === "input" && n.props["aria-label"] === "公司或组织");
  assert.equal(extTitleInput.props.value, "AI Agent 工程师 JD");
  assert.equal(extOrgInput.props.value, "星河智能");

  // 3. Multi-screenshot upload -> inline edit & delete item -> commit to /captures/commit
  const fileInput = extTree.root.find((n) => n.type === "input" && n.props.type === "file");
  const fakeFile = new File([new Uint8Array([137, 80, 78, 71])], "shot1.png", { type: "image/png" });
  await act(async () => {
    await fileInput.props.onChange({ target: { files: [fakeFile] } });
  });
  const shotCall = fetchCalls.find((c) => c.url.endsWith("/captures/screenshots"));
  assert.ok(shotCall, "expected POST /api/v1/captures/screenshots");

  // Delete the noisy item "广告噪音行"
  const deleteNoiseBtn = extTree.root.find(
    (n) => n.type === "button" && n.props["aria-label"] === "删除要点 2",
  );
  await act(async () => {
    await deleteNoiseBtn.props.onClick();
  });

  // Edit title
  const titleInput = extTree.root.find((n) => n.type === "input" && n.props["aria-label"] === "预览标题");
  await act(async () => {
    titleInput.props.onChange({ target: { value: "字节跳动 · 核心架构师" } });
  });

  const commitBtn = extTree.root.find((n) => n.type === "button" && collectText(n).includes("确认保存"));
  await act(async () => {
    await commitBtn.props.onClick();
  });

  const commitCall = fetchCalls.find((c) => c.url.endsWith("/captures/commit"));
  assert.ok(commitCall, "expected POST /api/v1/captures/commit");
  const committedBody = JSON.parse(commitCall.body);
  assert.equal(committedBody.title, "字节跳动 · 核心架构师");
  assert.deepEqual(committedBody.highlights, ["主导网关优化"]);
  assert.ok(effectsSeen.some((e) => e.type === "refresh_context"));
});
