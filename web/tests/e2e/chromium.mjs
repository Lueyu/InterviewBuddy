import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function fileExists(candidate) {
  if (!candidate) return false;
  try {
    return fs.statSync(candidate).isFile();
  } catch {
    return false;
  }
}

function listPlaywrightCacheRoots() {
  const roots = [];
  if (process.env.PLAYWRIGHT_BROWSERS_PATH && process.env.PLAYWRIGHT_BROWSERS_PATH !== "0") {
    roots.push(process.env.PLAYWRIGHT_BROWSERS_PATH);
  }
  const home = os.homedir();
  if (process.platform === "win32") {
    const localAppData = process.env.LOCALAPPDATA || path.join(home, "AppData", "Local");
    roots.push(path.join(localAppData, "ms-playwright"));
  } else if (process.platform === "darwin") {
    roots.push(path.join(home, "Library", "Caches", "ms-playwright"));
    roots.push(path.join(home, ".cache", "ms-playwright"));
  } else {
    roots.push(path.join(home, ".cache", "ms-playwright"));
  }
  return [...new Set(roots)];
}

function revisionNumber(dirName) {
  const match = /-(\d+)$/.exec(dirName);
  return match ? Number(match[1]) : 0;
}

function findInPlaywrightCache() {
  const relCandidates =
    process.platform === "win32"
      ? [
          ["chromium-", ["chrome-win64", "chrome.exe"]],
          ["chromium-", ["chrome-win", "chrome.exe"]],
          ["chromium_headless_shell-", ["chrome-headless-shell-win64", "chrome-headless-shell.exe"]],
          ["chromium_headless_shell-", ["chrome-win", "headless_shell.exe"]],
        ]
      : process.platform === "darwin"
        ? [
            ["chromium-", ["chrome-mac-arm64", "Chromium.app", "Contents", "MacOS", "Chromium"]],
            ["chromium-", ["chrome-mac", "Chromium.app", "Contents", "MacOS", "Chromium"]],
            ["chromium_headless_shell-", ["chrome-mac-arm64", "headless_shell"]],
            ["chromium_headless_shell-", ["chrome-mac", "headless_shell"]],
          ]
        : [
            ["chromium-", ["chrome-linux64", "chrome"]],
            ["chromium-", ["chrome-linux", "chrome"]],
            ["chromium_headless_shell-", ["chrome-headless-shell-linux64", "chrome-headless-shell"]],
            ["chromium_headless_shell-", ["chrome-linux", "headless_shell"]],
          ];

  for (const root of listPlaywrightCacheRoots()) {
    let entries;
    try {
      entries = fs.readdirSync(root, { withFileTypes: true });
    } catch {
      continue;
    }
    const dirNames = entries
      .filter((entry) => entry.isDirectory())
      .map((entry) => entry.name)
      .sort((a, b) => revisionNumber(b) - revisionNumber(a));

    for (const [prefix, segments] of relCandidates) {
      for (const name of dirNames) {
        if (!name.startsWith(prefix)) continue;
        const candidate = path.join(root, name, ...segments);
        if (fileExists(candidate)) return candidate;
      }
    }
  }
  return null;
}

function systemBrowserCandidates() {
  if (process.platform === "win32") {
    const localAppData = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    return [
      "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
      "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
      path.join(localAppData, "Google", "Chrome", "Application", "chrome.exe"),
      "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
      "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    ];
  }
  if (process.platform === "darwin") {
    return [
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
      "/Applications/Chromium.app/Contents/MacOS/Chromium",
      "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ];
  }
  return [
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
  ];
}

/**
 * Locate a Chromium-compatible executable in priority order:
 * 1. process.env.CHROMIUM_PATH
 * 2. Installed ms-playwright cache
 * 3. Common system Chrome / Chromium / Edge paths
 *
 * Returns null if none is found (unless CHROMIUM_PATH is explicitly set to a missing path).
 */
export function findChromiumExecutable() {
  const configured = process.env.CHROMIUM_PATH?.trim();
  if (configured) {
    if (fileExists(configured)) return configured;
    throw new Error(
      `CHROMIUM_PATH points to a non-existent file: ${configured}. Unset CHROMIUM_PATH or point it to a valid Chrome/Chromium binary.`,
    );
  }

  const fromCache = findInPlaywrightCache();
  if (fromCache) return fromCache;

  for (const candidate of systemBrowserCandidates()) {
    if (fileExists(candidate)) return candidate;
  }

  return null;
}

export function requireChromiumExecutable() {
  const found = findChromiumExecutable();
  if (found) return found;
  throw new Error(
    [
      "No Chromium/Chrome executable found for Playwright E2E gate.",
      "Checked: CHROMIUM_PATH, ms-playwright cache, and standard system Chrome/Chromium/Edge paths.",
      "Fix: install Playwright Chromium (`npx playwright-core install chromium`) or set CHROMIUM_PATH=/path/to/chrome.",
    ].join(" "),
  );
}
