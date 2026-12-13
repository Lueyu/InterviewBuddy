/** Runs in an opaque-origin frame's disposable Worker. CSP denies every network destination. */
export const PYTHON_WORKER_SOURCE = String.raw`
self.onmessage = async ({data}) => {
  const send = self.postMessage.bind(self);
  const assets = data.assets;
  const names = new Set(['pyodide.asm.wasm', 'python_stdlib.zip', 'pyodide-lock.json']);
  // Logical URLs only: all runtime bytes came from our own build, without credentials.
  self.fetch = async (input) => {
    const url = typeof input?.url === 'string' ? input.url : String(input);
    const name = new URL(url).pathname.split('/').pop();
    if (!names.has(name) || !url.startsWith('https://runtime.invalid/')) throw new Error('Runtime network disabled');
    return new Response(assets[name], {headers: {'Content-Type': name.endsWith('.wasm') ? 'application/wasm' : 'application/octet-stream'}});
  };
  let outputSize = 0, outputLimited = false;
  const stdout = [], stderr = [];
  const capture = target => text => {
    text = String(text);
    outputSize += new TextEncoder().encode(text).length;
    if (outputSize > 16384) {
      if (!outputLimited) send({ok:false, executed:true, stdout:stdout.join('\n'), stderr:'Output limit exceeded (16 KiB); worker terminated.'});
      outputLimited = true;
      return;
    }
    target.push(text);
  };
  try {
    (0, eval)(new TextDecoder().decode(assets['pyodide.js']));
    (0, eval)(new TextDecoder().decode(assets['pyodide.asm.js']));
    const py = await loadPyodide({indexURL: 'https://runtime.invalid/', stdout: capture(stdout), stderr: capture(stderr), stdin: () => null});
    stdout.length = 0; stderr.length = 0;
    py.setStdout({batched: capture(stdout)});
    py.setStderr({batched: capture(stderr)});
    self.fetch = () => Promise.reject(new Error('Network disabled during execution'));
    self.importScripts = () => { throw new Error('Imports from network disabled'); };
    send({stage: 'running'});
    try {
      const result = await py.runPythonAsync(data.code);
      if (result && typeof result.destroy === 'function') result.destroy();
      send({ok: true, stdout: stdout.join('\n'), stderr: stderr.join('\n')});
    } catch (error) {
      send({ok: false, executed: true, stdout: stdout.join('\n'), stderr: stderr.concat(String(error)).join('\n')});
    }
  } catch (error) {
    send({ok: false, executed: false, stdout: '', stderr: String(error)});
  }
};
`;

/** No allow-same-origin: this frame and its blob Worker do not inherit the app's identity. */
export function pythonFrameDocument(): string {
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' blob:; worker-src blob:; connect-src 'none'; child-src 'none'; form-action 'none'; base-uri 'none'"><script>
  let worker, runId;
  addEventListener('message', (event) => {
    if (event.source !== parent) return;
    const data = event.data;
    if (data.stop && data.id === runId) {
      worker?.terminate();
      parent.postMessage({id:runId, result:{stage:'stopped'}}, '*');
      return;
    }
    if (worker) return;
    runId = data.id;
    const url = URL.createObjectURL(new Blob([data.source], {type:'text/javascript'}));
    worker = new Worker(url);
    URL.revokeObjectURL(url);
    worker.onmessage = e => parent.postMessage({id:data.id, result:e.data}, '*');
    worker.onerror = () => parent.postMessage({id:data.id, result:{ok:false, executed:false, stdout:'', stderr:'Python worker failed to initialize'}}, '*');
    worker.postMessage({assets:data.assets, code:data.code});
  });
  <\/script>`;
}
