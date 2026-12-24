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
| Start persistent Edge WSS daemon | `interviewbuddy daemon start` |
| Run local environment & tunnel diagnostics | `interviewbuddy agent doctor` |
