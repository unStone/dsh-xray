import { createRequire } from 'node:module';
import { validatePath } from './paths.mjs';

const require = createRequire(import.meta.url);
const CODE_FILE_RE = /\.(ts|tsx|js|mjs|cjs|vue|svelte)$/;
const GC_HEAP_THRESHOLD = 64 * 1024 * 1024;

let packMembershipMod = null;
let toolRegistrationsMod = null;

async function getPackMembership() {
  if (!packMembershipMod) packMembershipMod = await import('./pack-membership.mjs');
  return packMembershipMod;
}

async function getToolRegistrations() {
  if (!toolRegistrationsMod) toolRegistrationsMod = await import('./tool-registrations.mjs');
  return toolRegistrationsMod;
}

async function analyze(request) {
  if (request.version !== 1) throw new Error(`Unsupported analysis protocol ${request.version}`);
  if (request.operation === 'ping') {
    for (const name of ['@babel/parser', '@babel/traverse', '@npmcli/arborist',
      'npm-packlist', '@vue/compiler-sfc', 'svelte/compiler']) require.resolve(name);
    return { version: 1, node: process.versions.node };
  }
  if (!request.files || Array.isArray(request.files) || typeof request.files !== 'object') throw new Error('files must be an object');
  const fileEntries = Object.entries(request.files);
  let hasCodeFile = false;
  for (const [path, text] of fileEntries) {
    validatePath(path);
    if (typeof text !== 'string') throw new Error(`${path}: source must be text`);
    if (!hasCodeFile && CODE_FILE_RE.test(path)) hasCodeFile = true;
  }
  for (const entry of request.entries ?? []) validatePath(entry.path);
  if (request.operation === 'membership') {
    const { withPackageTree, packageMembers } = await getPackMembership();
    if (request.root) validatePath(request.root);
    const members = await withPackageTree(request.files, request.entries ?? [],
      async directory => [...await packageMembers(directory, request.root ?? '')].sort());
    return { version: 1, members };
  }
  for (const candidate of request.candidates) {
    if (candidate.root) validatePath(candidate.root);
    candidate.paths.forEach(validatePath);
  }
  const tooling = request.candidates.length
    ? await (await getPackMembership()).unshippedTooling(request.files, request.entries, request.candidates) : [];
  if (!hasCodeFile) {
    return { version: 1, tooling, registrations: [], diagnostics: [] };
  }
  const { toolRegistrations } = await getToolRegistrations();
  const nonRuntime = new Set([...(request.nonRuntimePaths ?? []), ...tooling]);
  const runtimeFiles = {};
  const devFiles = {};
  let hasRuntimeCode = false;
  let hasDevCode = false;
  for (const [path, text] of fileEntries) {
    if (nonRuntime.has(path)) {
      devFiles[path] = text;
      if (!hasDevCode && CODE_FILE_RE.test(path)) hasDevCode = true;
    } else {
      runtimeFiles[path] = text;
      if (!hasRuntimeCode && CODE_FILE_RE.test(path)) hasRuntimeCode = true;
    }
  }
  const runtime = hasRuntimeCode ? toolRegistrations(runtimeFiles) : { registrations: [], diagnostics: [] };
  const development = hasDevCode ? toolRegistrations(devFiles) : { registrations: [], diagnostics: [] };
  return { version: 1, tooling,
    registrations: [...runtime.registrations, ...development.registrations.map(e => ({ ...e, origin: 'dev' }))],
    diagnostics: [...runtime.diagnostics, ...development.diagnostics.map(e => ({ ...e, origin: 'dev' }))] };
}

// One JSON request document per line, one JSON response per line, until stdin
// closes. Residing across requests keeps babel and the pack-membership imports
// warm: the one-shot worker paid a node start plus those imports for every
// repository. A failing request answers with an error envelope and does NOT
// take the worker down -- only stdin EOF or a process crash ends the loop.
//
// Framing is byte-level on 0x0A, not readline: JSON strings cannot contain a
// raw newline, but readline also splits on U+2028/U+2029, which are legal
// inside JSON strings and appear in real plugin sources -- one-shot workers
// dodged that by reading all of stdin, and a resident one cannot.
const frames = [];
let busy = false;
let ending = false;

function maybeExit() {
  if (ending && !busy && frames.length === 0) {
    process.stdout.end(() => process.exit(0));
  }
}

function pump() {
  if (busy || frames.length === 0) {
    maybeExit();
    return;
  }
  busy = true;
  const line = frames.shift();
  void (async () => {
    let requestId = null;
    try {
      const request = JSON.parse(line);
      requestId = request.requestId;
      const result = await analyze(request);
      process.stdout.write(JSON.stringify({ requestId, result }) + '\n');
    } catch (error) {
      process.stdout.write(JSON.stringify({ requestId, error: error.message }) + '\n');
    } finally {
      // Reclaim large parse allocations so RSS tracks the current repository
      // instead of the busiest one seen all day, while skipping full stop-the-world
      // GC pauses after tiny requests.
      if (typeof globalThis.gc === 'function' && process.memoryUsage().heapUsed > GC_HEAP_THRESHOLD) {
        globalThis.gc();
      }
      busy = false;
      pump();
    }
  })();
}

// Accumulate incoming chunks in an array and concatenate once per 0x0A frame
// (O(N) total copy instead of O(N^2) Buffer.concat per 64 KiB pipe chunk).
let pendingChunks = [];
let pendingBytes = 0;

process.stdin.on('data', chunk => {
  let start = 0;
  let newline;
  while ((newline = chunk.indexOf(0x0A, start)) !== -1) {
    const tail = chunk.subarray(start, newline);
    let frame;
    if (pendingChunks.length === 0) {
      frame = tail.toString('utf8');
    } else {
      if (tail.length > 0) {
        pendingChunks.push(tail);
        pendingBytes += tail.length;
      }
      frame = Buffer.concat(pendingChunks, pendingBytes).toString('utf8');
      pendingChunks = [];
      pendingBytes = 0;
    }
    frames.push(frame);
    start = newline + 1;
  }
  if (start < chunk.length) {
    const rest = chunk.subarray(start);
    pendingChunks.push(rest);
    pendingBytes += rest.length;
  }
  pump();
});

process.stdin.on('end', () => {
  ending = true;
  maybeExit();
});
