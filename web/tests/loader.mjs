import { createHash } from 'node:crypto';
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const CACHE_DIR = join(tmpdir(), 'ib-web-esbuild-cache-v1');
let cacheDirReady;
let esbuildPromise;

function ensureCacheDir() {
  if (!cacheDirReady) {
    cacheDirReady = mkdir(CACHE_DIR, { recursive: true }).catch(() => {});
  }
  return cacheDirReady;
}

function getEsbuild() {
  if (!esbuildPromise) {
    esbuildPromise = import('esbuild');
  }
  return esbuildPromise;
}

export async function resolve(specifier, context, nextResolve) {
  try { return await nextResolve(specifier, context); }
  catch (error) {
    if (!specifier.startsWith('.')) throw error;
    for (const suffix of ['.ts', '.tsx']) {
      try { return await nextResolve(specifier + suffix, context); } catch {}
    }
    throw error;
  }
}

export async function load(url, context, nextLoad) {
  if (url.endsWith('.svg')) return { format: 'module', source: `export default ${JSON.stringify(url)};`, shortCircuit: true };
  if (url.endsWith('.css')) return { format: 'module', source: '', shortCircuit: true };
  if (url.endsWith('.json')) return { format: 'json', source: await readFile(new URL(url), 'utf8'), shortCircuit: true };
  if (!/\.tsx?$/.test(url)) return nextLoad(url, context);
  const source = await readFile(new URL(url), 'utf8');
  const loader = url.endsWith('.tsx') ? 'tsx' : 'ts';
  const digest = createHash('sha1').update(loader).update('\0').update(source).digest('hex');
  const cachePath = join(CACHE_DIR, `${digest}.mjs`);
  try {
    const cached = await readFile(cachePath, 'utf8');
    return { format: 'module', shortCircuit: true, source: cached };
  } catch {}
  const { transformSync } = await getEsbuild();
  const { code } = transformSync(source, {
    loader,
    format: 'esm',
    target: 'es2022',
    jsx: 'automatic',
    sourcefile: url,
  });
  await ensureCacheDir();
  const tmpPath = `${cachePath}.${process.pid}.${Math.random().toString(36).slice(2)}.tmp`;
  writeFile(tmpPath, code, 'utf8')
    .then(() => rename(tmpPath, cachePath))
    .catch(() => {});
  return { format: 'module', shortCircuit: true, source: code };
}
