import { test } from 'node:test';
import assert from 'node:assert/strict';
import { toolRegistrations } from './tool-registrations.mjs';

function result(source, extension = 'js', extra = {}) {
  return toolRegistrations({ [`index.${extension}`]: source, ...extra });
}

test('context injection, aliases, destructuring, get, bound register and helper arguments', () => {
  const r = result(`
    function mount(host) { const tools = host?.tools; tools.register({name: 'a'}); }
    export function apply(ctx) {
      mount(ctx);
      ctx.inject(['tools'], scoped => {
        const {tools} = scoped;
        scoped.effect(() => tools.register({name: 'b'}));
      });
      const api = ctx.get('tools');
      const register = api.register.bind(api);
      register({name: 'c'});
      ctx['tools']['register']({name: 'd'});
    }
  `);
  assert.equal(r.registrations.length, 4);
});

test('strings, unrelated objects, shadowing and reassignment do not count', () => {
  const r = result(`
    const text = "ctx.tools.register({})";
    // ctx.tools.register({})
    const otherTools = other.tools; otherTools.register({});
    export function apply(ctx) {
      let tools = ctx.tools;
      tools.register({});
      tools = other.tools;
      tools.register({});
      { const ctx = other; ctx.tools.register({}); }
    }
  `);
  assert.equal(r.registrations.length, 1);
});

test('local module helper receives the real context', () => {
  const r = result(`import {mount} from './mount.js'; export function apply(ctx) { mount(ctx); }`, 'ts', {
    'mount.ts': 'export function mount(host) { const registry = host.tools; registry.register({}); }',
  });
  assert.equal(r.registrations.length, 1);
  assert.equal(r.registrations[0].path, 'mount.ts');
});

test('TSX, Vue, Svelte and syntax diagnostics retain original lines', () => {
  assert.equal(result('export function apply(ctx: Context) { ctx.tools.register({view: <p/>}); }', 'tsx').registrations.length, 1);
  const source = `<p>demo</p>\n<script lang="ts">\nexport function apply(ctx: Context) { ctx.tools.register({}); }\n</script>`;
  for (const extension of ['vue', 'svelte']) {
    const r = result(source, extension);
    assert.equal(r.registrations.length, 1, extension);
    assert.equal(r.registrations[0].line, 3, extension);
  }
  assert.equal(result('export function apply( {').diagnostics.length, 1);
});

test('dynamic service lookups are explicitly incomplete', () => {
  const r = result('export function apply(ctx) { ctx.get(service).register({}); }');
  assert.equal(r.registrations.length, 0);
  assert.equal(r.diagnostics.length, 1);
  const alias = result('export function apply(ctx) { const api = ctx.get(service); api.register({}); }');
  assert.equal(alias.registrations.length, 0);
  assert.equal(alias.diagnostics.length, 1);
});

test('unrelated apply properties and mixed helper arguments are not trusted contexts', () => {
  assert.equal(result('object.apply = value => value.tools.register({});').registrations.length, 0);
  const r = result(`function mount(host) { const api = host.tools; api.register({}); }
    export function apply(ctx) { mount(other); mount(ctx); }`);
  assert.equal(r.registrations.length, 0);
  assert.ok(r.diagnostics.length);
});

test('JSX in JavaScript and typed JSX in Vue are parsed', () => {
  assert.equal(result('export function apply(ctx) { ctx.tools.register({view: <p/>}); }').registrations.length, 1);
  assert.equal(result('<script lang="tsx">export function apply(ctx: Context) { ctx.tools.register({view: <p/>}); }</script>', 'vue').registrations.length, 1);
});

test('computed identifiers do not masquerade as static tools or apply keys', () => {
  const destructured = result(`const tools = 'storage'; export function apply(ctx) {
    const {[tools]: api} = ctx; api.register({});
  }`);
  assert.equal(destructured.registrations.length, 0);
  assert.ok(destructured.diagnostics.length);
  const entry = result(`const apply = 'other'; export default {
    [apply](ctx) { ctx.tools.register({}); }
  };`);
  assert.equal(entry.registrations.length, 0);
});

test('object rest does not inherit a tools property that was removed', () => {
  const r = result(`export function apply(ctx) {
    const {tools, ...rest} = ctx;
    tools.register({name:'real'});
    rest.tools.register({name:'not-present'});
  }`);
  assert.equal(r.registrations.length, 1);
  assert.ok(r.diagnostics.length);
});

test('role memoization avoids exponential blowup on deep diamond choice DAGs', () => {
  const depth = 35;
  const constChain = ['const v0 = ctx.tools;'];
  for (let i = 1; i <= depth; i++) constChain.push(`const v${i} = v${i - 1} || v${i - 1};`);
  const started = performance.now();
  const r1 = result(`export function apply(ctx) {\n${constChain.join('\n')}\nv${depth}.register({name:'dag'});\n}`);
  assert.equal(r1.registrations.length, 1);
  assert.deepEqual(r1.diagnostics, []);

  // Also test when the root binding is reassigned (has constant violations).
  const mutChain = ['let m0 = ctx.tools; m0 = other.tools;'];
  for (let i = 1; i <= depth; i++) mutChain.push(`const m${i} = m${i - 1} || m${i - 1};`);
  const r2 = result(`export function apply(ctx) {\n${mutChain.join('\n')}\nm${depth}.register({name:'mut'});\n}`);
  assert.equal(r2.registrations.length, 0);
  assert.equal(r2.diagnostics.length, 1);
  assert.ok(performance.now() - started < 2000);
});

test('barrel re-exports preserve helper, entry and tool factory resolution', () => {
  const r = toolRegistrations({
    'index.ts': `
      import { registerA, registerB, makeTool } from './tools/index.js';
      export function apply(ctx) { registerA(ctx); registerB(ctx); makeTool({name:'f'}); }
    `,
    'tools/index.ts': `
      export { registerA } from './a.js';
      export * from './b.js';
      export { defineTool as makeTool } from '@deepseek-ai/dsh-tools';
    `,
    'tools/a.ts': 'export function registerA(host) { host.tools.register({name:"a"}); }',
    'tools/b.ts': 'export function registerB(host) { host.tools.register({name:"b"}); }',
  });
  assert.equal(r.registrations.length, 3);
  assert.deepEqual(r.diagnostics, []);

  const reExportEntry = toolRegistrations({
    'index.ts': `export { apply } from './entry.js';`,
    'entry.ts': 'export function apply(ctx) { ctx.tools.register({name:"entry"}); }',
  });
  assert.equal(reExportEntry.registrations.length, 1);
  assert.equal(reExportEntry.registrations[0].path, 'entry.ts');
});

test('non-seed files still report syntax errors and transitively imported diagnostics', () => {
  const r = toolRegistrations({
    'index.js': 'import { forward } from "./mid.js"; export function apply(ctx) { forward(ctx); }',
    'mid.js': 'import { leaf } from "./leaf.js"; export function forward(c) { leaf(c); }',
    'leaf.js': 'export function leaf(c) { unknownExternal(c); }',
    'unrelated/broken.js': 'export const oops = (;',
  });
  assert.equal(r.registrations.length, 0);
  const paths = r.diagnostics.map(d => d.path).sort();
  assert.deepEqual(paths, ['leaf.js', 'unrelated/broken.js']);
});

test('aliased barrel re-exports of tool factories are detected in non-seed importers', () => {
  // Single-hop aliased re-export imported by a file with no seed keywords.
  const direct = toolRegistrations({
    'barrel.ts': "export { defineTool as makeTool } from '@deepseek-ai/dsh-tools';",
    'plugin.ts': "import { makeTool } from './barrel.js'; makeTool({ name: 'sneaky' });",
  });
  assert.equal(direct.registrations.length, 1);
  assert.equal(direct.registrations[0].path, 'plugin.ts');
  assert.deepEqual(direct.diagnostics, []);

  // Multi-hop barrel chain + local alias + namespace import.
  const multiHop = toolRegistrations({
    'origin.ts': "import { defineTool } from '@deepseek-ai/dsh-tools'; export const mk = defineTool;",
    'mid.ts': "export * from './origin.js';",
    'consumer.ts': "import { mk } from './mid.js'; mk({ name: 'hop' });",
    'ns-consumer.ts': "import * as kit from './mid.js'; kit.mk({ name: 'ns' });",
  });
  assert.deepEqual(multiHop.registrations.map(e => e.path), ['consumer.ts', 'ns-consumer.ts']);
  assert.deepEqual(multiHop.diagnostics, []);
});
