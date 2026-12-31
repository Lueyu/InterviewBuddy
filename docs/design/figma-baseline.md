# InterviewBuddy Figma Visual Baseline & Route/CLI Truth Table

> Single source of truth linking approved Figma design frames, canonical application routes, accessibility baselines, and verified CLI commands (IB-35).

## 1. Active Approved Figma File (`tNtqyWj9mv9MeVCylv4Gas`)

### 1.1 Wave 1 Approved Baseline — Page `10:2`

| Frame Node ID | Surface | Viewport / Theme | Canonical Route | Notes |
| --- | --- | --- | --- | --- |
| `14:2` | Companion Workspace (5-item Sidebar) | 1440px · Xuan-Paper Light | `/chat` | 5-item sidebar (`伴学对话`, `严肃测评`, `备战档案`, `题库与资料`, `设置与设备`) |
| `14:207` | Exam & Assessment Arena | 1440px · Xuan-Paper Light | `/exam` | Unified exam & voice mock launchpad |
| `14:322` | Prep Dossier & JD Battleground | 1440px · Xuan-Paper Light | `/twin` | 1/3/10m pitch cards + JD gap radar |
| `15:2` | Library & Knowledge Base | 1440px · Xuan-Paper Light | `/library` | Bank, notes, projects, podcasts |
| `15:101` | Settings & Local Models | 1440px · Xuan-Paper Light | `/settings?tab=models` | Two-level settings shell |

### 1.2 Wave 3 Approved UI/A11y/Routing Baseline — Page `20:2`

| Frame Node ID | Frame Name | Viewport / Theme | Canonical Route / Target | Verified Requirement |
| --- | --- | --- | --- | --- |
| `22:2` | `W3-00` Route / CLI Truth Table | 1440px · Light | All routes + CLI | Shared manifest (`route_manifest.py` ↔ `routes.ts`), legacy redirects, verified CLI commands |
| `22:76` | `W3-01` Library, Voice & Edge Alignment | 1440px · Light | `/library`, `/settings?tab=models&voice=1` | Honest voice/podcast capabilities & `?voice=1` direct expansion |
| `23:2` | `W3-02` Settings `tab=devices` | 1440px · Light | `/settings?tab=devices` | Dedicated `DevicesPanel` tab inside Settings + secondary link to `/plugins` |
| `23:125` | `W3-03` Dark Contrast Borders | 1440px · Pine-Soot Dark | Global inputs & controls | `--cp-border-control`: Light `#8B816F` (>= 3.47:1), Dark `#7A7265` (>= 3.50:1) |
| `24:2` | `W3-04` Mobile 390px Shell & Focus Trap | 390px · Light & Dark | `/chat`, `/exam`, `/twin`, `/library`, `/settings` | Permanent topbar Settings button + 4-item bottom bar (`伴学/测评/档案/资料`) + overlay focus trap |

### 1.3 Library Mobile 390px Overhaul — Page `768:2`

| Frame Node ID | Frame Name | Viewport / Theme | Canonical Route / Target | Verified Requirement |
| --- | --- | --- | --- | --- |
| `768:3` | `LM-01` Library Hub Home | 390px · Xuan-Paper Light | `/library` | De-boxed 4-pillar hub fits above the fold with zero nested box-in-box clutter |
| `768:109` | `LM-02` Materials Reference Docs | 390px · Xuan-Paper Light | `/library/materials?tab=docs` | Editorial underline sub-tabs, 1-line collapsed RAG strip, 58px mobile upload bar, hairline doc list |
| `768:200` | `LM-03` Questions & Wrong Book | 390px · Xuan-Paper Light | `/library/questions?tab=wrong` | Single-row horizontal filters, 44px tap-safe history/report links, zero duplicate primary CTAs |
| `769:2` | `LM-04` Long-Term Memory | 390px · Xuan-Paper Light | `/library/memory` | Single-row horizontal filter chips, SVG pin icon (zero system emoji), hairline memory rows |
| `769:100` | `LM-05` Commute Podcasts | 390px · Xuan-Paper Light | `/library/podcasts` | Full Xuan-Paper & Pine-Soot token alignment (zero legacy purple) + collapsed 1-line synthesizer bar |
| `769:153` | `LM-06` Library Hub Home Dark | 390px · Pine-Soot Dark | `/library` | Full dark parity with zero `#FFF` leaks and crisp `--cp-border-control` borders |

### 1.4 Conversation Deletion (Desktop & Mobile) — Page `765:7`

| Frame Node ID | Frame Name | Viewport / Theme | Canonical Route / Target | Verified Requirement |
| --- | --- | --- | --- | --- |
| `765:8` | `SD-01` Desktop Sidebar & Header Delete | 1440px · Xuan-Paper Light | `/chat/:sessionId` | Hover/focus-revealed sidebar trash icon, 5th icon-only header trash button (`<= 5` chrome cap), recent list expanded to 20 |
| `765:132` | `SD-02` Working Session Interrupt Confirm | 1440px · Pine-Soot Dark | `/chat/:sessionId` | Opaque ConfirmDialog with active-generation interrupt warning & crimson seal CTA |
| `766:2` | `SD-03` Mobile Drawer Touch-Safe Delete | 390px · Xuan-Paper Light | Mobile Drawer | Always-visible muted `44x44px` touch-safe trash icon beside each recent session (zero hover dependency) |
| `766:62` | `SD-04` Mobile Confirm Dialog Dark | 390px · Pine-Soot Dark | `/chat/:sessionId` | Opaque dark modal with 44px action buttons, busy lock, and inline error alert |
| `766:89` | `SD-05` Edge-State Matrix | Matrix · Light & Dark | Demo / Working / Error / Redirect | Zero delete buttons in Demo workspace, zero 404 flash redirect to `/chat?new=1`, inline error recovery |

### 1.5 Wave 2 Slice 2D — Full-Duplex Voice Studio — Page `820:2`

| Frame Node ID | Frame Name | Viewport / Theme | Canonical Route / Target | Verified Requirement |
| --- | --- | --- | --- | --- |
| `820:3` | `00` Slice 2D Components | Components Tray | `/voice`, `VoiceCallPod` | Token-bound `DuplexInkHalo` (6 states), `VoiceModeToggle`, `DockBtn` with active micro-dot |
| `822:2` | `VD-01` Voice Companion Listening | 1440px · Xuan-Paper Light | `/voice` | `<= 5` topbar controls, hands-free VAD energy bar, zero box-in-box clutter, tactile 4-item dock |
| `822:84` | `VD-02` Voice Companion Speaking | 1440px · Pine-Soot Dark | `/voice` | Celadon speaking ring, speak-to-interrupt cue, de-boxed serif live captions, zero `#FFF` leaks |
| `822:172` | `VD-03` VoiceCallPod Duplex Active | 1440px · Xuan-Paper Light | `/exam` / `/chat` modal | Unified `DuplexInkHalo`, segmented `免按住 \| 点击说`, streaming sentence TTS & barge-in CTA |
| `822:243` | `VD-04` Edge-State Matrix | 1440px · Light & Dark | `/voice` & `VoiceCallPod` | `Empty/Ready`, `Degraded` (no ASR/mic recovery CTA), and `Demo` read-only with zero raw enums |
| `823:146` | `VD-05` Voice Listening Android | 360×680 · Xuan-Paper Light | `/voice` | Real cropped Android viewport (`360px` safe), 44px touch dock, single-line grounding strip |
| `823:220` | `VD-06` Voice Speaking iPhone | 390×700 · Pine-Soot Dark | `/voice` | Real cropped iPhone viewport, 5-item touch dock, zero dark-mode white leaks |
| `823:299` | `VD-07` VoiceCallPod Speaking Android | 360×680 · Pine-Soot Dark | `VoiceCallPod` | Compact visible halo at `680px`, vertically centered 38-char CJK/Latin prompt, zero overflow |
| `823:352` | `VD-08` VoiceCallPod Listening iPhone | 390×700 · Xuan-Paper Light | `VoiceCallPod` | Cinnabar solid primary submit CTA, live VAD progress bar, vertically balanced stage |
| `823:392` | `VD-09A` Mobile Degraded Recovery | 360×680 · Xuan-Paper Light | `/voice` | Full-width `去配置语音服务` & `改用打字继续聊` recovery actions, zero orphan text wrap |
| `823:425` | `VD-09B` Mobile Demo Read-Only | 390×700 · Pine-Soot Dark | `/voice` | Zero mic requests, zero mutating actions, Pine-Soot dark parity |
| `823:454` | `VD-10` Booting Skeleton | 360×680 · Xuan-Paper Light | `/voice` | Single layout-matched skeleton matching post-load halo/title/dock geometry |

### 1.6 Docs Center 2.0 — Editorial SOTA Documentation — Page `828:2`

| Frame Node ID | Frame Name | Viewport / Theme | Canonical Route / Target | Verified Requirement |
| --- | --- | --- | --- | --- |
| `828:3` | `00` Docs 2.0 Components Tray | Components Tray | `/docs/*` | Token-bound `Docs/PathCard`, `Docs/StepRow`, `Docs/Callout` (zero left decorative bar), `Docs/TrackToggle` |
| `828:38` | `D2-01` Quickstart Hub & Path Cards | 1440px · Xuan-Paper Light | `/docs/quickstart` | 4-group 8-guide sidebar, 2×2 clickable Path Cards, 3-step stepper, 4-hub hairline table, Learning Loop diagram, Scroll-Spy TOC |
| `828:238` | `D2-02` Study, Slash Skills & Voice | 1440px · Pine-Soot Dark | `/docs/study-and-skills` | Interactive Dual-Track Switcher (AI Eng vs Consulting), universal slash table, `/voice` tip callout, zero `#FFF` leaks |
| `828:383` | `D2-03` CLI Pairing & Grouped Cmd+K | 1440px · Xuan-Paper Light | `/docs/cli-edge` | OS/Registry terminal (`npx`/`uv`/`PowerShell 5.1`/`macOS`) + 100% opaque grouped Cmd+K instant search modal |
| `829:72` | `D2-04` Quickstart Android | 360×680 · Xuan-Paper Light | `/docs/quickstart` | Compact 52px topbar + single-row 44px chapter selector bar (`>75%` reading content above fold, zero pill sprawl) |
| `829:137` | `D2-05` Study & Voice iPhone | 390×700 · Pine-Soot Dark | `/docs/study-and-skills` | Pine-Soot dark parity, dual-track toggle + hairline skill rows + voice tip callout |
| `829:189` | `D2-06A` Mobile Grouped Chapter Drawer | 360×680 · Xuan-Paper Light | Mobile Drawer | 100% opaque slide-over drawer covering 4 groups / 8 guides with `>= 44px` full-row touch targets |
| `829:221` | `D2-06B` Privacy & FAQ Accordion iPhone | 390×700 · Pine-Soot Dark | `/docs/privacy-and-faq` | Hairline full-row troubleshooting FAQ accordion with recovery commands, zero parrot hints |

### 1.7 Chat Side Question Split Pane — Page `832:2`

| Frame Node ID | Frame Name | Viewport / Theme | Canonical Route / Target | Verified Requirement |
| --- | --- | --- | --- | --- |
| `832:3` | `00` Side Question Components Tray | Components Tray | `/chat/:sessionId?side_thread=...` | Token-bound `SQ/SelectionPopover`, `SQ/HeaderPill`, `SQ/QuoteAnchorCard` (zero left decorative bar), `SQ/QuickPromptChip` |
| `832:30` | `SQ-01` Desktop Light Multi-Turn Split | 1440×900 · Xuan-Paper Light | `/chat/:sessionId?side_thread=:id` | Reused `[问这段]` selection popover, unchanged main reply footer, `SplitResizeHandle`, minimal right Q&A pane + stop CTA |
| `832:181` | `SQ-02` Desktop Dark Draft & Switcher | 1440×900 · Pine-Soot Dark | `/chat/:sessionId?side_thread=:id` | Opaque full-row history dropdown, lazy-create empty draft with 3 quick-start chips, zero `#FFF` leaks |
| `833:14` | `SQ-03` Mobile Android Cropped Split | 360×680 · Xuan-Paper Light | `/chat/:sessionId?side_thread=:id` | 2-layer 82px Chrome (`主对话 \| 侧边追问`), 78.5% content viewport share, 16px input + 36px `r=8px` send CTA |
| `833:58` | `SQ-04A` Mobile iPhone Touch Selection | 390×700 · Pine-Soot Dark | `/chat/:sessionId` | Touch-safe `[问这段]` popover below selection avoiding iOS native copy bar |
| `833:90` | `SQ-04B` Mobile iPhone Streaming Side | 390×700 · Pine-Soot Dark | `/chat/:sessionId?side_thread=:id` | Streaming side reply, compact retrieval activity pill, crimson stop CTA |
| `833:131` | `SQ-05` Edge-State Matrix | 1170×512 · Light & Dark | Loading / Degraded / Demo | Single layout-matched skeleton, honest no-LLM recovery CTAs, Demo read-only lock bar |

## 2. Archived Historical Pages & Files (Do Not Use as Baseline)

| Figma File Key | Scope / Page | Status | Notes |
| --- | --- | --- | --- |
| `tNtqyWj9mv9MeVCylv4Gas` | Page `0:1` | Archived | Pre-W1 exploratory canvas superseded by `10:2` and `20:2` |
| `Ut32IePZNTwxDV80P2UdG0` | 5 pages | Archived | Historical layout drafts prior to v5 editorial design |
| `Hs6iSCHD6qytkFfjo9aKDJ` | 14 pages | Archived | Legacy exploration set; superseded by W1/W3 |
| Uninventoried scratch drafts | — | 未定位 | Any historical link not listed above is marked **未定位** and must not be referenced as normative |

## 3. Canonical Route Manifest & Compatibility Table

Synced between `server/app/ai/harness/tools/generic/route_manifest.py` and `web/src/interview/routes.ts`:

| Route / Pattern | Category | Sidebar / Mobile Highlight | Access Policy |
| --- | --- | --- | --- |
| `/chat`, `/chat/:sessionId` | Primary | Desktop #1 (`伴学对话`), Mobile #1 (`伴学`) | Standard |
| `/exam`, `/exam/:attemptId` | Primary | Desktop #2 (`严肃测评`), Mobile #2 (`测评`) | Standard |
| `/twin` | Primary | Desktop #3 (`备战档案`), Mobile #3 (`档案`) | Standard |
| `/library`, `/library/:section` | Primary | Desktop #4 (`题库与资料`), Mobile #4 (`资料`) | Standard |
| `/settings?tab=models\|devices\|appearance\|account` | Primary | Desktop #5 (`设置与设备`), Mobile Topbar Settings icon | Standard |
| `/settings?tab=models&voice=1` / `&focus=voice\|asr\|tts\|llm` / `?testLlm=1` | Deep link | Desktop #5 (`设置与设备`) | Standard |
| `/plugins` | Direct route | Desktop #5 (`设置与设备`) | Standard |
| `/onboarding`, `/docs`, `/welcome` | Utility / Public | Standalone | Standard |
| `/dev/telemetry`, `/settings?tab=diagnostics`, `/settings/admin` | Guarded | Owner/Developer only | **Owner / Developer only** (`UNAUTHORIZED_NAVIGATE_TARGET` for standard callers) |
| `/settings/twin` → `/twin` | Legacy redirect | Redirects to `/twin` | Standard |
| `/settings/devices` → `/settings?tab=devices` | Legacy redirect | Redirects to `/settings?tab=devices` | Standard |
| `/competency` → `/twin` | Legacy redirect | Redirects to `/twin` | Standard |

## 4. Canonical Local CLI Command Truth Table

All user-facing UI, docs, and pairing drawers MUST reference only these verified commands:

| Purpose | Canonical Command |
| --- | --- |
| Pair local machine with cloud/self-hosted server | `interviewbuddy pair <code> --server <origin>` |
| Start persistent Edge WSS daemon | `interviewbuddy up` (alias of `interviewbuddy daemon start`) |
| Run read-only local environment & tunnel diagnostics | `interviewbuddy agent doctor --readonly` |
| Manage interactive HTML curricula & local A2A runners | `interviewbuddy curriculum runners` / `tasks` / `generate` |
