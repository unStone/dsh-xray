import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('./worker.mjs', import.meta.url));

// The worker is a resident process: one JSON request per line in, one JSON
// response per line out. Python drives it strictly sequentially, but the
// protocol tests below go through the same wire format.
function startWorker() {
  const child = spawn(process.execPath, [script]);
  const queued = [];
  const waiters = [];
  createInterface({ input: child.stdout }).on('line', line => {
    const envelope = JSON.parse(line);
    const waiter = waiters.shift();
    if (waiter) waiter(envelope); else queued.push(envelope);
  });
  return {
    child,
    send(line) { child.stdin.write(line + '\n'); },
    next() { return queued.length ? Promise.resolve(queued.shift())
      : new Promise(resolve => waiters.push(resolve)); },
    stop() { child.stdin.end(); return new Promise(resolve => child.on('exit', resolve)); },
  };
}

test('one worker answers sequential requests with correlated ids', async () => {
  const worker = startWorker();
  try {
    worker.send(JSON.stringify({ version: 1, operation: 'ping', requestId: 'first' }));
    worker.send(JSON.stringify({ version: 1, operation: 'ping', requestId: 'second' }));
    const first = await worker.next();
    const second = await worker.next();
    assert.equal(first.requestId, 'first');
    assert.equal(second.requestId, 'second');
    assert.equal(typeof first.result.node, 'string');
  } finally {
    await worker.stop();
  }
});

test('a malformed line answers with an error envelope and the worker survives it', async () => {
  const worker = startWorker();
  try {
    worker.send('not json');
    worker.send(JSON.stringify({ version: 1, operation: 'ping', requestId: 'after-bad' }));
    const failed = await worker.next();
    const healthy = await worker.next();
    assert.equal(typeof failed.error, 'string');
    assert.equal(failed.requestId, null);
    assert.equal(healthy.requestId, 'after-bad');
    assert.ok(healthy.result);
  } finally {
    await worker.stop();
  }
});

test('a failing request envelope carries the error without ending the process', async () => {
  const worker = startWorker();
  try {
    worker.send(JSON.stringify({ version: 2, requestId: 'bad-version' }));
    worker.send(JSON.stringify({ version: 1, operation: 'ping', requestId: 'recovered' }));
    const failed = await worker.next();
    const healthy = await worker.next();
    assert.match(failed.error, /Unsupported analysis protocol/);
    assert.equal(healthy.requestId, 'recovered');
  } finally {
    await worker.stop();
  }
});

test('one JSON request preserves Unicode line separators inside source', () => {
  const run = spawnSync(process.execPath, [script], {encoding: 'utf8', input: JSON.stringify({
    version: 1, requestId: 'unicode-source', entries: [], candidates: [], nonRuntimePaths: [],
    files: {'index.js': '// \u2028 \u2029\nexport function apply(ctx) { ctx.tools.register({}); }'},
  }) + '\n'});
  assert.equal(run.status, 0, run.stderr);
  const response = JSON.parse(run.stdout);
  assert.equal(response.requestId, 'unicode-source');
  assert.equal(response.result.registrations.length, 1);
});

test('large multi-megabyte request streams in O(N) chunks and preserves split UTF-8', async () => {
  const worker = startWorker();
  try {
    // >12 MiB payload containing multi-byte UTF-8 characters so chunk boundaries split codepoints.
    const filler = '// 中文注释🚀 '.repeat(200) + '\n';
    const files = {};
    for (let i = 0; i < 40; i++) files[`pad/f${i}.js`] = filler.repeat(120);
    files['index.js'] = '// \u2028\u2029 中文\nexport function apply(ctx) { ctx.tools.register({name:"ok"}); }';
    const raw = Buffer.from(JSON.stringify({
      version: 1, requestId: 'large-stream', entries: [], candidates: [], nonRuntimePaths: [], files,
    }) + '\n', 'utf8');
    assert.ok(raw.length > 12 * 1024 * 1024, `expected >12MiB payload, got ${raw.length}`);

    const started = performance.now();
    // Write in odd-sized 32771-byte slices to force multi-byte UTF-8 splits across chunks.
    for (let offset = 0; offset < raw.length; offset += 32771) {
      const slice = raw.subarray(offset, offset + 32771);
      if (!worker.child.stdin.write(slice)) {
        await new Promise(resolve => worker.child.stdin.once('drain', resolve));
      }
    }
    const response = await worker.next();
    const elapsed = performance.now() - started;
    assert.equal(response.requestId, 'large-stream');
    assert.equal(response.error, undefined);
    assert.equal(response.result.registrations.length, 1);
    assert.equal(response.result.registrations[0].path, 'index.js');
    assert.ok(elapsed < 15000, `large stream framing took too long: ${elapsed.toFixed(1)}ms`);
  } finally {
    await worker.stop();
  }
});

test('closing stdin immediately after an async membership request still drains the response', async () => {
  const child = spawn(process.execPath, [script]);
  const outChunks = [];
  child.stdout.on('data', c => outChunks.push(c));
  const payload = JSON.stringify({
    version: 1, operation: 'membership', requestId: 'drain-on-eof',
    files: {'package.json': '{"name":"p","version":"1.0.0","files":["lib"]}', 'lib/a.js': ''},
    entries: [], root: '',
  }) + '\n';
  child.stdin.end(payload);
  const code = await new Promise(resolve => child.on('exit', resolve));
  assert.equal(code, 0);
  const envelope = JSON.parse(Buffer.concat(outChunks).toString('utf8'));
  assert.equal(envelope.requestId, 'drain-on-eof');
  assert.ok(envelope.result.members.includes('lib/a.js'));
});
