#!/usr/bin/env node
// portal/deploy-oss.mjs — Upload portal/dist (979 SSG pages + bundles + assets) to Aliyun HK OSS
// Reads credentials from process.env OR gitignored deploy/.ali-env (never prints secrets).
// Also ensures read-only CORS rule so https://interview-buddy.com/banks can fetch /bundles/*.json directly.
import { createRequire } from 'node:module';
import { existsSync, readFileSync } from 'node:fs';
import { readdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.join(__dirname, '..');
const DIST = process.env.PORTAL_DIST || path.join(__dirname, 'dist');

// Load deploy/node_modules/ali-oss from current repo or optional IB_PRIMARY_REPO fallback
const deployNodeModules = [
  path.join(ROOT, 'deploy', 'node_modules'),
  ...(process.env.IB_PRIMARY_REPO ? [path.join(process.env.IB_PRIMARY_REPO, 'deploy', 'node_modules')] : []),
].find((p) => existsSync(p));
if (!deployNodeModules) {
  console.error('[ERROR] Missing deploy/node_modules (ali-oss).');
  process.exit(1);
}
const require = createRequire(path.join(deployNodeModules, 'ali-oss', 'package.json'));
const OSS = require(path.join(deployNodeModules, 'ali-oss'));

function loadAliEnv() {
  const env = { ...process.env };
  const candidates = [
    path.join(ROOT, 'deploy', '.ali-env'),
    ...(process.env.IB_PRIMARY_REPO ? [path.join(process.env.IB_PRIMARY_REPO, 'deploy', '.ali-env')] : []),
  ];
  for (const fp of candidates) {
    if (!existsSync(fp)) continue;
    for (const line of readFileSync(fp, 'utf8').split(/\r?\n/)) {
      const s = line.trim();
      if (!s || s.startsWith('#') || !s.includes('=')) continue;
      const i = s.indexOf('=');
      const k = s.slice(0, i).trim();
      let v = s.slice(i + 1).trim();
      if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) v = v.slice(1, -1);
      if (!env[k]) env[k] = v;
    }
    break;
  }
  return env;
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.xml': 'application/xml; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.zip': 'application/zip',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
};

async function collectFiles(dir, base = dir) {
  const entries = await readdir(dir, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) files.push(...(await collectFiles(full, base)));
    else files.push([full, path.relative(base, full).split(path.sep).join('/')]);
  }
  return files;
}

function cacheHeaderFor(objName) {
  if (objName.endsWith('.html') || objName === 'bundles/registry.json' || objName === 'sitemap.xml') {
    return 'public, max-age=0, must-revalidate';
  }
  if (objName === 'assets/mermaid.min.js') {
    return 'public, max-age=31536000, immutable';
  }
  return 'public, max-age=600, must-revalidate';
}

async function main() {
  const env = loadAliEnv();
  const accessKeyId = env.ALI_ACCESS_KEY_ID;
  const accessKeySecret = env.ALI_ACCESS_KEY_SECRET;
  const region = env.ALI_PORTAL_REGION || 'oss-cn-hongkong';
  const bucket = env.ALI_PORTAL_BUCKET || 'agent-interview-icu';

  if (!accessKeyId || !accessKeySecret) {
    console.error('[ERROR] Missing ALI_ACCESS_KEY_ID / ALI_ACCESS_KEY_SECRET.');
    process.exit(1);
  }

  const client = new OSS({
    region,
    accessKeyId,
    accessKeySecret,
    bucket,
    secure: true,
    timeout: 60000,
  });

  // 1. Configure read-only CORS for public open ib-bank/v1 bundles (supports cloud + self-hosted InterviewBuddy)
  console.log(`[1/3] Configuring public read-only CORS on ${bucket} (${region})...`);
  await client.putBucketCORS(bucket, [
    {
      allowedOrigin: ['*'],
      allowedMethod: ['GET', 'HEAD'],
      allowedHeader: ['*'],
      exposeHeader: ['ETag', 'Content-Length', 'Content-Type'],
      maxAgeSeconds: 3600,
    },
  ]);
  if (process.argv.includes('--cors-only')) {
    console.log('CORS updated (--cors-only). Done.');
    return;
  }

  // 2. Collect all files in portal/dist
  const files = await collectFiles(DIST);
  console.log(`[2/3] Uploading ${files.length} files to oss://${bucket}/ (12 concurrent workers)...`);
  let done = 0;
  let failed = [];
  let cursor = 0;

  async function worker() {
    while (cursor < files.length) {
      const idx = cursor++;
      const [absPath, objName] = files[idx];
      const ext = path.extname(absPath).toLowerCase();
      const mime = MIME[ext] || 'application/octet-stream';
      const headers = { 'Cache-Control': cacheHeaderFor(objName) };
      let ok = false;
      for (let attempt = 1; attempt <= 3; attempt++) {
        try {
          await client.put(objName, absPath, { mime, headers });
          ok = true;
          break;
        } catch (err) {
          if (attempt === 3) failed.push(`${objName}: ${err.code || err.message}`);
          else await new Promise((r) => setTimeout(r, 600 * attempt));
        }
      }
      done += 1;
      if (done % 150 === 0 || done === files.length) {
        console.log(`  progress: ${done}/${files.length} (failed=${failed.length})`);
      }
    }
  }

  await Promise.all(Array.from({ length: 12 }, () => worker()));

  if (failed.length) {
    console.error(`[ERROR] ${failed.length} uploads failed:\n` + failed.slice(0, 15).join('\n'));
    process.exit(1);
  }
  console.log(`[3/3] Published ${files.length} objects cleanly to https://agent-interview.icu/`);
}

main().catch((err) => {
  console.error('[ERROR] Portal OSS deploy failed:', err.code || err.name, err.message);
  process.exit(1);
});
