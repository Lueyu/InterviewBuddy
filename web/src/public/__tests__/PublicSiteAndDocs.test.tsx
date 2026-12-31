import React from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import App from '../../App';
import TelemetryTracker from '../../components/TelemetryTracker';
import { setLocale } from '../../i18n';
import { DOC_GROUPS, DOC_GUIDES, resolveDocSlug, searchDocsCatalog } from '../docsContent';
import {
  IB_OS_TAB_STORAGE_KEY,
  IB_THEME_STORAGE_KEY,
  setEditorialTheme,
  setPersistedOsTab,
} from '../editorialTheme';

export interface TestAssert {
  ok(value: unknown, message?: string): void;
  equal(actual: unknown, expected: unknown, message?: string): void;
  match(value: string, regExp: RegExp, message?: string): void;
  doesNotMatch(value: string, regExp: RegExp, message?: string): void;
}

export interface TestHarness {
  test(name: string, fn: () => void | Promise<void>): void;
  assert: TestAssert;
}

interface MockStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
  clear(): void;
}

function createMemoryStorage(initial: Record<string, string> = {}): MockStorage {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    getItem: (key) => (store.has(key) ? (store.get(key) ?? null) : null),
    setItem: (key, value) => {
      store.set(key, String(value));
    },
    removeItem: (key) => {
      store.delete(key);
    },
    clear: () => {
      store.clear();
    },
  };
}

function collectText(node: unknown): string {
  if (node == null) return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  if (typeof node === 'object' && 'children' in (node as Record<string, unknown>)) {
    return collectText((node as { children?: unknown }).children);
  }
  return '';
}

async function flushMicrotasks(): Promise<void> {
  for (let i = 0; i < 5; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

async function withMockPublicBrowser(
  options: {
    origin?: string;
    userAgent?: string;
    localInit?: Record<string, string>;
    sessionInit?: Record<string, string>;
  },
  fn: (ctx: {
    localStorage: MockStorage;
    sessionStorage: MockStorage;
    apiCalls: string[];
    copiedTexts: string[];
    dispatchKeyDown: (init: { key: string; ctrlKey?: boolean; metaKey?: boolean }) => void;
    documentElement: { dataset: Record<string, string>; lang: string; style: Record<string, string> };
  }) => Promise<void>,
): Promise<void> {
  const g = globalThis as Record<string, unknown>;
  const savedDescriptors = new Map<string, PropertyDescriptor | undefined>();
  for (const key of ['window', 'document', 'navigator', 'localStorage', 'sessionStorage', 'fetch']) {
    savedDescriptors.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
  }

  const localStorage = createMemoryStorage(options.localInit);
  const sessionStorage = createMemoryStorage(options.sessionInit);
  const apiCalls: string[] = [];
  const copiedTexts: string[] = [];
  const listeners = new Map<string, Set<(ev: unknown) => void>>();

  const documentElement = {
    dataset: {} as Record<string, string>,
    lang: 'zh-CN',
    style: {} as Record<string, string>,
  };

  const mockNavigator = {
    userAgent: options.userAgent ?? 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    platform: 'Win32',
    language: 'zh-CN',
    languages: ['zh-CN'],
    clipboard: {
      writeText: async (txt: string) => {
        copiedTexts.push(txt);
      },
    },
    sendBeacon: (url: string) => {
      apiCalls.push(`BEACON:${url}`);
      return true;
    },
  };

  const origin = options.origin ?? 'https://edge.interview-buddy.test';
  const mockWindow = {
    innerWidth: 1440,
    innerHeight: 900,
    localStorage,
    sessionStorage,
    navigator: mockNavigator,
    location: {
      origin,
      pathname: '/',
      search: '',
      hash: '',
      assign: () => {},
    },
    matchMedia: () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
    addEventListener: (type: string, cb: (ev: unknown) => void) => {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type)?.add(cb);
    },
    removeEventListener: (type: string, cb: (ev: unknown) => void) => {
      listeners.get(type)?.delete(cb);
    },
    dispatchEvent: (ev: { type?: string }) => {
      if (ev?.type) {
        for (const cb of listeners.get(ev.type) ?? []) cb(ev);
      }
      return true;
    },
  };

  const mockDocument = {
    title: '',
    documentElement,
    querySelector: () => ({
      setAttribute: () => {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 600, height: 300, right: 600, bottom: 300 }),
    }),
  };

  const mockFetch = async (input: unknown) => {
    const url = String(input);
    apiCalls.push(url);
    if (url.includes('/auth/me') && !sessionStorage.getItem('cp-login-token')) {
      return new Response(JSON.stringify({ detail: 'unauthorized' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.includes('/auth/providers')) {
      return new Response(
        JSON.stringify({
          registration_enabled: true,
          has_any_account: true,
          oauth: [],
          password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        },
      );
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  Object.defineProperty(globalThis, 'window', { value: mockWindow, configurable: true, writable: true });
  Object.defineProperty(globalThis, 'document', { value: mockDocument, configurable: true, writable: true });
  Object.defineProperty(globalThis, 'navigator', { value: mockNavigator, configurable: true, writable: true });
  Object.defineProperty(globalThis, 'localStorage', { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, 'sessionStorage', { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, 'fetch', { value: mockFetch, configurable: true, writable: true });

  const dispatchKeyDown = (init: { key: string; ctrlKey?: boolean; metaKey?: boolean }) => {
    const ev = {
      key: init.key,
      ctrlKey: Boolean(init.ctrlKey),
      metaKey: Boolean(init.metaKey),
      preventDefault: () => {},
    };
    for (const cb of listeners.get('keydown') ?? []) {
      cb(ev);
    }
  };

  try {
    setLocale('zh-CN');
    setEditorialTheme('day');
    setPersistedOsTab('powershell');
    localStorage.clear();
    await fn({
      localStorage,
      sessionStorage,
      apiCalls,
      copiedTexts,
      dispatchKeyDown,
      documentElement,
    });
  } finally {
    setLocale('zh-CN');
    for (const [key, desc] of savedDescriptors.entries()) {
      if (desc) {
        Object.defineProperty(globalThis, key, desc);
      } else {
        delete g[key];
      }
    }
  }
}

function LocationProbe({ onLocation }: { onLocation: (loc: string) => void }) {
  const loc = useLocation();
  onLocation(`${loc.pathname}${loc.search}${loc.hash}`);
  return null;
}

export function runPublicSiteAndDocsSuite({ test, assert }: TestHarness): void {
  test('unauthenticated /, /welcome, and /docs/:slug render zero-cost public views with 0 /api/v1/* calls', async () => {
    await withMockPublicBrowser({}, async ({ apiCalls, sessionStorage }) => {
      let renderer!: ReactTestRenderer;
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/']}>
            <TelemetryTracker />
            <App />
          </MemoryRouter>,
        );
      });
      await flushMicrotasks();

      assert.equal(
        renderer.root.findAllByProps({ 'data-testid': 'ib-public-landing' }).length,
        1,
        'Unauthenticated / must render PublicLandingPage directly',
      );
      assert.equal(apiCalls.length, 0, 'Unauthenticated / must trigger ZERO /api/v1/* calls');
      act(() => renderer.unmount());

      // Even when user has a stored auth token, /docs/cli-edge and /welcome remain zero-API static views
      sessionStorage.setItem('cp-login-token', 'pat_test_123');
      sessionStorage.setItem('cp-login-account', 'pat');

      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/docs/cli-edge']}>
            <TelemetryTracker />
            <App />
          </MemoryRouter>,
        );
      });
      await flushMicrotasks();
      assert.equal(renderer.root.findAllByProps({ 'data-testid': 'ib-docs-center' }).length, 1);
      assert.equal(apiCalls.length, 0, '/docs/cli-edge must make 0 API fetches even when logged in');
      act(() => renderer.unmount());

      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/welcome']}>
            <TelemetryTracker />
            <App />
          </MemoryRouter>,
        );
      });
      await flushMicrotasks();
      assert.equal(renderer.root.findAllByProps({ 'data-testid': 'ib-public-landing' }).length, 1);
      assert.equal(apiCalls.length, 0, '/welcome must make 0 API fetches');
      act(() => renderer.unmount());
    });
  });

  test('all 5 interactive Bento sandboxes and 4-slide Hero scrubber respond accurately to user clicks', async () => {
    await withMockPublicBrowser({}, async () => {
      let renderer!: ReactTestRenderer;
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/']}>
            <App />
          </MemoryRouter>,
        );
      });

      // Hero 4-slide workbench scrubber & 5-slogan locked-height typewriter
      const dot1 = renderer.root.findByProps({ 'data-testid': 'ib-typewriter-dot-1' });
      act(() => dot1.props.onClick());
      assert.match(
        collectText(renderer.root.findByProps({ 'data-testid': 'ib-hero-typewriter' }).children),
        /直连本地源码/,
      );

      const slide1Btn = renderer.root.findByProps({ 'data-testid': 'ib-scrubber-tab-1' });
      act(() => slide1Btn.props.onClick());
      const scrubberText = collectText(renderer.root.findByProps({ 'data-testid': 'ib-scrubber-stage' }).children);
      assert.match(scrubberText, /Pyodide/);

      // Anti-verbosity & terminology invariant: zero "台式机" & zero PRD layout eyebrows
      const fullLandingText = collectText(renderer.toJSON());
      assert.doesNotMatch(fullLandingText, /台式机/, 'Public landing must use 本地电脑 instead of 台式机');
      assert.doesNotMatch(fullLandingText, /12-COL|LIVE SANDBOX/, 'Public landing must not leak PRD layout eyebrows');

      // No browser voice exists in this renderer. The sample must stay readable.
      const step0 = renderer.root.findByProps({ 'data-testid': 'ib-feynman-step-0' });
      act(() => step0.props.onClick());
      assert.match(
        collectText(renderer.root.findByProps({ 'data-testid': 'ib-feynman-panel' }).children),
        /长事务/,
      );
      const step2 = renderer.root.findByProps({ 'data-testid': 'ib-feynman-step-2' });
      act(() => step2.props.onClick());
      assert.match(
        collectText(renderer.root.findByProps({ 'data-testid': 'ib-feynman-panel' }).children),
        /流程示例/,
      );
      const audioBtn = renderer.root.findByProps({ 'data-testid': 'ib-feynman-audio-btn' });
      act(() => audioBtn.props.onClick());
      assert.doesNotMatch(collectText(audioBtn.children), /停止/);
      const example = renderer.root.findByProps({ 'data-testid': 'ib-feynman-example' });
      assert.match(collectText(example.children), /无法朗读.*短事务/);

      // Bento 2: Physical -2deg / -9deg Twin card-deck flip
      const card0 = renderer.root.findByProps({ 'data-testid': 'ib-deck-card-0' });
      const card1 = renderer.root.findByProps({ 'data-testid': 'ib-deck-card-1' });
      assert.equal(card0.props['data-pos'], 'front');
      assert.equal(card1.props['data-pos'], 'mid');
      const flipBtn = renderer.root.findByProps({ 'data-testid': 'ib-deck-flip-btn' });
      act(() => flipBtn.props.onClick());
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-deck-card-1' }).props['data-pos'], 'front');
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-deck-card-0' }).props['data-pos'], 'back');

      // Bento 3: Privacy tier switch & hardcoded physical blocklist even in Global mode (clean user-facing copy, zero internal codes)
      act(() => renderer.root.findByProps({ 'data-testid': 'ib-privacy-tier-global' }).props.onClick());
      act(() => renderer.root.findByProps({ 'data-testid': 'ib-privacy-probe-env' }).props.onClick());
      const envBlockedText = collectText(renderer.root.findByProps({ 'data-testid': 'ib-privacy-telemetry' }).children);
      assert.match(envBlockedText, /本机已阻断/);
      assert.match(collectText(renderer.root.findByProps({ 'data-testid': 'ib-bento-privacy' }).children), /不上传内容/);
      assert.doesNotMatch(envBlockedText, /PRIVACY_BLOCKLIST_DENIED|0 Bytes Uploaded|ws_hub\.py/);

      act(() => renderer.root.findByProps({ 'data-testid': 'ib-privacy-tier-ask' }).props.onClick());
      act(() => renderer.root.findByProps({ 'data-testid': 'ib-privacy-probe-repo' }).props.onClick());
      const askText = collectText(renderer.root.findByProps({ 'data-testid': 'ib-privacy-telemetry' }).children);
      assert.match(askText, /等待确认/);
      assert.doesNotMatch(askText, /ASK_APPROVAL_REQUIRED|ws_hub\.py|EXAMPLE_READ_ONLY/);

      // Bento 4: 1/3/7d retention & frosted blind-listening veil toggle (zero SkillState +0.00 leak)
      act(() => renderer.root.findByProps({ 'data-testid': 'ib-retest-node-feynman' }).props.onClick());
      const retestText = collectText(renderer.root.findByProps({ 'data-testid': 'ib-retest-readout' }).children);
      assert.match(retestText, /仅记录薄弱点/);
      assert.doesNotMatch(retestText, /SkillState \+0\.00/);
      const veilBox = renderer.root.findByProps({ 'data-testid': 'ib-blind-veil-box' });
      assert.equal(veilBox.type, 'button');
      assert.equal(veilBox.props['data-unveiled'], 'false');
      act(() => veilBox.props.onClick());
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-blind-veil-box' }).props['data-unveiled'], 'true');

      // D1A: history-only examples must not claim measured cache or live plugins.
      const frozenText = collectText(renderer.root.findByProps({ 'data-testid': 'ib-plugin-kv-telemetry' }).children);
      assert.match(frozenText, /历史配置示例/);
      assert.doesNotMatch(frozenText, /94\.2%|ab7019bd/);
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-plugin-toggle-pptx-arch-reader' }).props.disabled, true);

      act(() => renderer.unmount());
    });
  });

  test('docs cover all 9 chapters, 11 CLI groups, legacy slug aliases, and require a fresh pairing code', () => {
    assert.equal(DOC_GROUPS.length, 4);
    assert.equal(DOC_GUIDES.length, 9);
    assert.equal(resolveDocSlug('feynman-loop'), 'study-and-skills');
    assert.equal(resolveDocSlug('local-plugins'), 'privacy-and-faq');
    assert.equal(resolveDocSlug('selfhost-byok'), 'selfhost-and-mcp');

    const sections = DOC_GUIDES.flatMap((guide) => guide.sections);
    const pairing = sections.find((s) => s.command?.id === 'quickstart-pair')?.command;
    assert.ok(pairing);
    assert.match(pairing!.powershell, /Read-Host.*pair \$code .*--server/);
    assert.match(pairing!.posix, /read -r code.*pair "\$code" .*--server/);
    assert.doesNotMatch(JSON.stringify(sections), /pair \d{6}|15[~–]30\s?ms|1GB Docs|无缝降级|台式机/);
    const cli = sections.find((s) => s.id === 'eight-commands')?.table;
    assert.equal(
      cli?.rows.map(([group]) => group.en).join(','),
      'pair,daemon,model,agent,policy,research,curriculum,plugin,byok,mcp,selfhost',
    );
    assert.equal(searchDocsCatalog('agent doctor --readonly', true)[0]?.sectionId, 'eight-commands');
    assert.equal(searchDocsCatalog('配对电脑离线', false)[0]?.sectionId, 'topology');
    assert.ok(searchDocsCatalog('curriculum', true).some((hit) => hit.slug === 'cli-edge'));
    assert.ok(searchDocsCatalog('voice', true).some((hit) => hit.slug === 'study-and-skills' || hit.slug === 'models-and-voice'));
  });

  test('/docs/cli-edge enforces pure PowerShell 5.1 syntax (zero &&), persists OS tabs, copies dynamic origin commands, and navigates Cmd/Ctrl+K modal', async () => {
    for (const guide of DOC_GUIDES) {
      for (const sec of guide.sections) {
        if (sec.command) {
          assert.doesNotMatch(
            sec.command.powershell,
            /&&|\|\|/,
            `PowerShell 5.1 command ${sec.command.id} must never contain && or ||`,
          );
          if (sec.command.npx) {
            assert.doesNotMatch(
              sec.command.npx,
              /&&|\|\|/,
              `npx command ${sec.command.id} must be shell-portable (no && or ||)`,
            );
          }
          if (sec.command.uvx) {
            assert.doesNotMatch(
              sec.command.uvx,
              /&&|\|\|/,
              `uv command ${sec.command.id} must be shell-portable (no && or ||)`,
            );
          }
        }
      }
    }

    await withMockPublicBrowser(
      { origin: 'https://studio.interview-buddy.com' },
      async ({ localStorage, copiedTexts, dispatchKeyDown }) => {
        let currentLoc = '';
        let renderer!: ReactTestRenderer;
        await act(async () => {
          renderer = create(
            <MemoryRouter initialEntries={['/docs/cli-edge']}>
              <LocationProbe onLocation={(l) => (currentLoc = l)} />
              <App />
            </MemoryRouter>,
          );
        });

        const npxCodeNode = renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-code' });
        const npxText = collectText(npxCodeNode.children);
        assert.match(npxText, /npx -y interviewbuddy --version/);
        assert.doesNotMatch(npxText, /&&/);

        const copyBtn = renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-copy' });
        await act(async () => {
          await copyBtn.props.onClick();
        });
        assert.equal(copiedTexts[copiedTexts.length - 1], npxText);

        // Switch to uv (Python) tab
        const uvTab = renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-tab-uvx' });
        act(() => uvTab.props.onClick());
        const uvText = collectText(
          renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-code' }).children,
        );
        assert.match(uvText, /uv tool install --upgrade interviewbuddy-cli/);

        // Switch to PowerShell 5.1 fallback tab -> verifies dynamic origin & pure PS 5.1 syntax
        const psTab = renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-tab-powershell' });
        act(() => psTab.props.onClick());
        const psText = collectText(
          renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-code' }).children,
        );
        assert.match(psText, /https:\/\/studio\.interview-buddy\.com\/install\.ps1/);
        assert.match(psText, /\$LASTEXITCODE/);
        assert.doesNotMatch(psText, /&&/);

        // Switch to POSIX tab -> persists in localStorage & updates all command terminals on the page
        const posixTab = renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-tab-posix' });
        act(() => posixTab.props.onClick());
        assert.equal(localStorage.getItem(IB_OS_TAB_STORAGE_KEY), 'posix');

        const posixText = collectText(
          renderer.root.findByProps({ 'data-testid': 'ib-doc-cmd-cli-install-code' }).children,
        );
        assert.match(posixText, /https:\/\/studio\.interview-buddy\.com\/install\.sh/);
        assert.match(posixText, /&&/);

        // Open 100% opaque Cmd/Ctrl+K modal via keyboard shortcut, filter, ArrowDown/Enter navigate
        act(() => {
          dispatchKeyDown({ key: 'k', ctrlKey: true });
        });
        const modal = renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-modal' });
        assert.ok(modal, 'Ctrl+K must open the documentation search modal');

        const searchInput = renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-input' });
        act(() => {
          searchInput.props.onChange({ target: { value: 'plugin.json' } });
        });

        const firstHit = renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-hit-0' });
        assert.match(collectText(firstHit.children), /隐私边界与 FAQ|plugin\.json|能力状态/);

        act(() => {
          modal.props.onKeyDown({ key: 'Enter', preventDefault: () => {} });
        });
        assert.match(currentLoc, /^\/docs\/privacy-and-faq/);
        assert.equal(
          renderer.root.findAllByProps({ 'data-testid': 'ib-docs-cmdk-modal' }).length,
          0,
          'Selecting a hit must close the Cmd+K modal and navigate to the target guide',
        );

        act(() => renderer.unmount());
      },
    );
  });

  test('[宣纸 | 松烟] theme switch and English / 简体中文 locale switch persist across /, /docs, and /login', async () => {
    await withMockPublicBrowser({}, async ({ localStorage, documentElement }) => {
      let renderer!: ReactTestRenderer;
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/']}>
            <App />
          </MemoryRouter>,
        );
      });

      const landingRoot = renderer.root.findByProps({ 'data-testid': 'ib-public-landing' });
      assert.equal(landingRoot.props['data-ib-theme'], 'day', 'Fresh visit must default to Warm Xuan-Paper day mode');

      // Switch to Pine-Soot Night & English on /
      act(() => renderer.root.findByProps({ 'data-testid': 'ib-theme-night' }).props.onClick());
      assert.equal(localStorage.getItem(IB_THEME_STORAGE_KEY), 'night');
      assert.equal(localStorage.getItem('cp-theme'), 'dark');
      assert.equal(documentElement.dataset.theme, 'dark');
      assert.equal(documentElement.dataset.ibTheme, 'night');

      act(() => renderer.root.findByProps({ 'data-testid': 'ib-locale-toggle' }).props.onClick());
      assert.match(collectText(renderer.toJSON()), /Stop reciting canned answers/);
      act(() => renderer.unmount());

      // Mount /docs/exams-and-dossier -> carries Pine-Soot Night & English seamlessly
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/docs/exams-and-dossier']}>
            <App />
          </MemoryRouter>,
        );
      });
      const docsRoot = renderer.root.findByProps({ 'data-testid': 'ib-docs-center' });
      assert.equal(docsRoot.props['data-ib-theme'], 'night');
      assert.match(collectText(renderer.toJSON()), /Grading isolation and reading your report honestly/);
      act(() => renderer.unmount());

      // Switch back to zh-CN and verify zero "台式机" on /docs and /login
      setLocale('zh-CN');
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/docs/cli-edge']}>
            <App />
          </MemoryRouter>,
        );
      });
      assert.doesNotMatch(collectText(renderer.toJSON()), /台式机/);
      act(() => renderer.unmount());
      setLocale('en');

      // Mount /login -> Editorial Paper & Ink AuthStage picks up persisted Pine-Soot Night & renders back/docs/demo links
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/login']}>
            <App />
          </MemoryRouter>,
        );
      });
      await flushMicrotasks();
      const authStage = renderer.root.findByProps({ 'data-testid': 'cp-auth-stage' });
      assert.equal(authStage.props['data-ib-theme'], 'night');
      assert.ok(renderer.root.findByProps({ 'data-testid': 'cp-auth-back-home' }));
      assert.ok(renderer.root.findByProps({ 'data-testid': 'cp-auth-open-docs' }));
      assert.equal(renderer.root.findAllByProps({ 'data-testid': 'cp-auth-enter-demo' }).length, 0);
      assert.ok(renderer.root.findByProps({ 'data-testid': 'cp-auth-edge-pairing' }));
      act(() => renderer.unmount());
    });
  });

  test('all 8 documentation chapters, legacy aliases, interactive blocks, mobile drawer, and Cmd+K keyboard navigation work cleanly', async () => {
    await withMockPublicBrowser({}, async ({ dispatchKeyDown, copiedTexts }) => {
      const expectedChecks: Array<[string, RegExp]> = [
        ['/docs', /配对电脑离线/],
        ['/docs/quickstart', /独立提交/],
        ['/docs/models-and-voice', /Qwen3-ASR/],
        ['/docs/study-and-skills', /\/tech-tutor/],
        ['/docs/exams-and-dossier', /未配置或评分未完成/],
        ['/docs/library-and-podcasts', /9 大知识支柱/],
        ['/docs/cli-edge', /npx -y interviewbuddy/],
        ['/docs/selfhost-and-mcp', /ib_mcp_/],
        ['/docs/privacy-and-faq', /不会启动动态插件/],
        ['/docs/observability-and-triage', /Step-K 轨迹分叉重放实战手册/],
        // Legacy slug backwards compatibility
        ['/docs/feynman-loop', /全双工语音伴学/],
        ['/docs/local-plugins', /不会启动动态插件/],
        ['/docs/selfhost-byok', /无需再追加/],
      ];

      for (const [route, pattern] of expectedChecks) {
        let renderer!: ReactTestRenderer;
        await act(async () => {
          renderer = create(
            <MemoryRouter initialEntries={[route]}>
              <App />
            </MemoryRouter>,
          );
        });
        assert.match(collectText(renderer.toJSON()), pattern, `Route ${route} must render expected guide content`);
        act(() => renderer.unmount());
      }

      // Dual-track switcher on /docs/study-and-skills (including ?track= deep link)
      let studyRenderer!: ReactTestRenderer;
      await act(async () => {
        studyRenderer = create(
          <MemoryRouter initialEntries={['/docs/study-and-skills?track=management-consulting']}>
            <App />
          </MemoryRouter>,
        );
      });
      const mcDeepPanel = studyRenderer.root.findByProps({ 'data-testid': 'ib-docs-track-panel-management-consulting' });
      assert.match(collectText(mcDeepPanel.children), /\/case.*\/pei/);
      act(() => {
        studyRenderer.root.findByProps({ 'data-testid': 'ib-docs-track-tab-ai-engineering' }).props.onClick();
      });
      assert.ok(studyRenderer.root.findByProps({ 'data-testid': 'ib-docs-track-panel-ai-engineering' }));
      act(() => studyRenderer.unmount());

      // Copyable static code block on /docs/selfhost-and-mcp
      let mcpRenderer!: ReactTestRenderer;
      await act(async () => {
        mcpRenderer = create(
          <MemoryRouter initialEntries={['/docs/selfhost-and-mcp']}>
            <App />
          </MemoryRouter>,
        );
      });
      const codeCopyBtn = mcpRenderer.root.findByProps({ 'data-testid': 'ib-doc-code-mcp-readonly-copy' });
      await act(async () => {
        await codeCopyBtn.props.onClick();
      });
      assert.match(copiedTexts[copiedTexts.length - 1] ?? '', /mcpServers/);
      act(() => mcpRenderer.unmount());

      // FAQ accordion toggle + Mobile chapter drawer on /docs/privacy-and-faq
      let faqRenderer!: ReactTestRenderer;
      await act(async () => {
        faqRenderer = create(
          <MemoryRouter initialEntries={['/docs/privacy-and-faq']}>
            <App />
          </MemoryRouter>,
        );
      });
      assert.equal(faqRenderer.root.findAllByProps({ 'data-testid': 'ib-docs-faq-panel-faq-offline' }).length, 1);
      assert.equal(faqRenderer.root.findAllByProps({ 'data-testid': 'ib-docs-faq-panel-faq-track-lock' }).length, 0);
      act(() => {
        faqRenderer.root.findByProps({ 'data-testid': 'ib-docs-faq-trigger-faq-track-lock' }).props.onClick();
      });
      assert.equal(faqRenderer.root.findAllByProps({ 'data-testid': 'ib-docs-faq-panel-faq-track-lock' }).length, 1);

      act(() => {
        faqRenderer.root.findByProps({ 'data-testid': 'ib-docs-mobile-drawer-trigger' }).props.onClick();
      });
      assert.equal(faqRenderer.root.findAllByProps({ 'data-testid': 'ib-docs-mobile-drawer' }).length, 1);
      assert.equal(
        faqRenderer.root.findAll((n) => n.type === 'a' && n.props['data-testid'] === 'ib-docs-drawer-nav-cli-edge').length,
        1,
      );
      act(() => {
        faqRenderer.root.findByProps({ 'data-testid': 'ib-docs-drawer-close' }).props.onClick();
      });
      assert.equal(faqRenderer.root.findAllByProps({ 'data-testid': 'ib-docs-mobile-drawer' }).length, 0);
      act(() => faqRenderer.unmount());

      // Cmd+K keyboard navigation & IME composition guard
      let renderer!: ReactTestRenderer;
      await act(async () => {
        renderer = create(
          <MemoryRouter initialEntries={['/docs']}>
            <App />
          </MemoryRouter>,
        );
      });
      act(() => dispatchKeyDown({ key: 'k', ctrlKey: true }));
      const modal = renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-modal' });
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-hit-0' }).props['aria-selected'], true);
      const input = renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-input' });
      assert.equal(input.props['aria-activedescendant'], 'doc-option-0');
      act(() => modal.props.onKeyDown({ key: 'Enter', nativeEvent: { isComposing: true } }));
      act(() => modal.props.onKeyDown({ key: 'Enter', keyCode: 229 }));
      assert.ok(renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-input' }));

      act(() => modal.props.onKeyDown({ key: 'ArrowDown', preventDefault: () => {} }));
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-hit-1' }).props['aria-selected'], true);
      assert.equal(input.props['aria-activedescendant'], 'doc-option-1');

      act(() => modal.props.onKeyDown({ key: 'ArrowUp', preventDefault: () => {} }));
      assert.equal(renderer.root.findByProps({ 'data-testid': 'ib-docs-cmdk-hit-0' }).props['aria-selected'], true);

      act(() => modal.props.onKeyDown({ key: 'Escape', preventDefault: () => {} }));
      assert.equal(renderer.root.findAllByProps({ 'data-testid': 'ib-docs-cmdk-modal' }).length, 0);
      act(() => renderer.unmount());
    });
  });
}
