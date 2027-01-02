import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { runPublicSiteAndDocsSuite } from '../src/public/__tests__/PublicSiteAndDocs.test.tsx';

runPublicSiteAndDocsSuite({ test, assert });

test('public.css, auth.css, and EditorialArtwork.tsx enforce Xuan-Paper/Pine-Soot tokens, 100% opaque navbar/modal, atomic -4deg lens transform, and 390px/1200px zero-clipping rules', async () => {
  const publicCss = await readFile(new URL('../src/public/public.css', import.meta.url), 'utf8');
  const authCss = await readFile(new URL('../src/interview/auth/auth.css', import.meta.url), 'utf8');
  const artworkTsx = await readFile(new URL('../src/public/EditorialArtwork.tsx', import.meta.url), 'utf8');

  // Day & Night exact palette tokens
  assert.match(publicCss, /--bg-paper:\s*#F6F3EC/i);
  assert.match(publicCss, /--text-seal:\s*#A8382B/i);
  assert.match(publicCss, /--bg-paper:\s*#141311/i);
  assert.match(publicCss, /--text-accent:\s*#7AB0C7/i);

  // 100% opaque sticky navbar and Cmd+K modal (zero translucent surface bleed)
  assert.match(publicCss, /\.ib-ed-navbar\s*\{[\s\S]*?background-color:\s*var\(--bg-paper\);/);
  assert.match(publicCss, /\.ib-cmdk-modal\s*\{[\s\S]*?background-color:\s*var\(--bg-surface\);/);

  // Brand lock + 1340px / 1200px / 768px responsive navbar rules + 390px zero-overflow rules
  assert.match(publicCss, /\.ib-pub-brand\s*\{[\s\S]*?flex-shrink:\s*0;[\s\S]*?white-space:\s*nowrap;/);
  assert.match(publicCss, /@media\s*\(max-width:\s*1340px\)/);
  assert.match(publicCss, /@media\s*\(max-width:\s*1200px\)/);
  assert.match(publicCss, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.ib-ed-nav-workspace-inline[\s\S]*?display:\s*none\s*!important;/);
  assert.match(publicCss, /\.ib-docs-table\s*\{[\s\S]*?display:\s*block;[\s\S]*?overflow-x:\s*auto;/);
  assert.match(publicCss, /scrollbar-width:\s*none;/);

  // Mobile 390px /login zero-clipping rules (minmax(0, 1fr) + padding-inline: 16px)
  assert.match(authCss, /@media\s*\(max-width:\s*1120px\)[\s\S]*?grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(authCss, /@media\s*\(max-width:\s*640px\)[\s\S]*?padding-inline:\s*16px;/);

  // SVG pathLength={1}, non-scaling-stroke, and single atomic -4deg calibration lens transform
  assert.match(artworkTsx, /pathLength=\{1\}/);
  assert.match(artworkTsx, /vectorEffect="non-scaling-stroke"/);
  assert.match(artworkTsx, /preserveAspectRatio="none"/);
  assert.match(artworkTsx, /translate\(\$\{lensPos\.x\.toFixed\(1\)\} \$\{lensPos\.y\.toFixed\(1\)\}\) rotate\(-4 116 96\)/);

  // Code preview card top-aligns body directly beneath header (no vertical void from space-between)
  const codeBoxRule = publicCss.match(/\.ib-ed-code-box\s*\{([^}]*)\}/);
  assert.ok(codeBoxRule, 'expected .ib-ed-code-box rule in public.css');
  assert.doesNotMatch(codeBoxRule[1], /justify-content:\s*space-between/i);
  assert.match(codeBoxRule[1], /justify-content:\s*flex-start/i);

  // Hero calibration lens backdrops stay inside the 540x296 viewBox (no mobile DOM right-bleed)
  assert.doesNotMatch(artworkTsx, /width="700"\s+height="520"/);
  const lensBackdrops = artworkTsx.match(/<rect\s+x="0"\s+y="0"\s+width="540"\s+height="296"/g) ?? [];
  assert.equal(lensBackdrops.length, 2);

  // Desktop navbar right-hand controls share compact 34px rhythm (no 44px desktop bloat)
  const airyDesktopCss = publicCss.slice(publicCss.indexOf('v3.2 Airy Editorial Diet'));

  // Desktop navbar uses symmetric 3-column grid aligned to page content containers
  // (1320px docs shell / 1240px landing container) so brand left-aligns, actions right-align,
  // and primary nav links stay optically centered, reverting to flex when links collapse <=1200px
  assert.match(airyDesktopCss, /\.ib-ed-navbar\[data-section='docs'\]\s*\{[^}]*--ib-navbar-inner-width:\s*min\(1320px,\s*calc\(100%\s*-\s*48px\)\);/);
  const desktopNavbarInner = airyDesktopCss.match(/\.ib-ed-navbar-inner\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(desktopNavbarInner, /width:\s*var\(--ib-navbar-inner-width,\s*min\(1240px,\s*calc\(100%\s*-\s*64px\)\)\);/);
  assert.match(desktopNavbarInner, /display:\s*grid;/);
  assert.match(desktopNavbarInner, /grid-template-columns:\s*1fr auto 1fr;/);
  assert.match(airyDesktopCss, /\.ib-ed-navbar-inner\s*>\s*\.ib-ed-nav-links\s*\{[^}]*justify-self:\s*center;/);
  assert.match(airyDesktopCss, /@media\s*\(max-width:\s*1200px\)\s*\{[\s\S]*?\.ib-ed-navbar-inner\s*\{[^}]*display:\s*flex;/);
  const desktopCapsule = airyDesktopCss.match(/\.ib-ed-util-capsule\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(desktopCapsule, /height:\s*34px;/);
  const desktopLangBtn = airyDesktopCss.match(/\.ib-ed-util-lang-btn\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(desktopLangBtn, /height:\s*26px;/);
  assert.doesNotMatch(desktopLangBtn, /min-height:\s*44px/);
  const desktopCta = airyDesktopCss.match(/\.ib-ed-nav-workspace-inline\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(desktopCta, /height:\s*34px;/);
  const desktopSearch = airyDesktopCss.match(/\.ib-ed-nav-search-btn\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(desktopSearch, /height:\s*34px;/);

  // Desktop Cmd+K ESC keycap stays compact (26px) instead of 44px square
  const desktopEsc = publicCss.match(/\.ib-cmdk-esc\s*\{([^}]*)\}/)?.[1] ?? '';
  assert.match(desktopEsc, /height:\s*26px;/);
  assert.doesNotMatch(desktopEsc, /min-height:\s*44px/);

  // Mobile & touch laptop navbar keeps >=44px hit targets with painted-vs-hit 34px/26px trim
  const touchTrimIdx = publicCss.indexOf('/* Painted-vs-hit separation for navbar & Cmd+K controls');
  assert.ok(touchTrimIdx > 0, 'expected painted-vs-hit touch trim block in public.css');
  const touchTrimEnd = publicCss.indexOf('@media (max-width: 480px)', touchTrimIdx);
  const touchTrimBlock = publicCss.slice(touchTrimIdx, touchTrimEnd > touchTrimIdx ? touchTrimEnd : undefined);
  assert.match(touchTrimBlock, /\.ib-ed-root\[data-ib-theme='night'\] \.ib-ed-util-capsule,\s*:root\[data-ib-theme='night'\] \.ib-ed-util-capsule,\s*:root\[data-theme='dark'\] \.ib-ed-root:not\(\[data-ib-theme='day'\]\) \.ib-ed-util-capsule\s*\{[^}]*background-color:\s*transparent;/);
  assert.match(touchTrimBlock, /\.ib-ed-util-capsule::before\s*\{[\s\S]*?inset:\s*5px 0;/);
  assert.match(touchTrimBlock, /\.ib-ed-util-capsule \.ib-ed-theme-btn,\s*\.ib-ed-util-capsule \.ib-ed-util-lang-btn\s*\{[\s\S]*?min-height:\s*44px;[\s\S]*?border:\s*0 solid transparent;[\s\S]*?border-block-width:\s*9px;[\s\S]*?background-clip:\s*padding-box;/);
  assert.match(touchTrimBlock, /\.ib-ed-mobile-menu-btn\s*\{[\s\S]*?height:\s*44px;[\s\S]*?border:\s*5px solid transparent;[\s\S]*?background-clip:\s*padding-box;/);
  assert.match(touchTrimBlock, /\.ib-cmdk-esc\s*\{[\s\S]*?height:\s*44px;[\s\S]*?border:\s*0 solid transparent;[\s\S]*?border-block-width:\s*9px;/);
});

test('docs section anchor button keeps compact 28px painted icon while expanding 44x44 touch hit area on mobile/coarse pointers', async () => {
  const docsCss = await readFile(new URL('../src/public/docs/docs.css', import.meta.url), 'utf8');
  const anchorRule = docsCss.match(/\.ib-docs-anchor-btn\s*\{([^}]+)\}/)?.[1] ?? '';
  assert.match(anchorRule, /position:\s*relative;/);
  assert.match(anchorRule, /width:\s*28px;/);
  assert.match(anchorRule, /height:\s*28px;/);
  assert.match(
    docsCss,
    /@media\s*\(max-width:\s*768px\),\s*\(pointer:\s*coarse\)\s*\{[\s\S]*?\.ib-docs-anchor-btn::after\s*\{[^}]*content:\s*'';[^}]*position:\s*absolute;[^}]*inset:\s*-8px;/,
  );
});
