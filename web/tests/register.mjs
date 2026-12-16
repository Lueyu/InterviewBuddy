import { register } from 'node:module';
register('./loader.mjs', import.meta.url);

// This preload is shared by Node unit tests. Components must use their test's
// transport, never a developer's running app or a remote service.
globalThis.fetch = async () => {
  process.exitCode = 1;
  console.error('Unexpected network request in unit test');
  throw new Error('Provide a test transport before mounting this component');
};
