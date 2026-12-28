import io
import json
import tarfile
import unittest
from unittest.mock import patch

import archive_input
import scan_core


def make_archive(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as out:
        for path, content in files.items():
            member = tarfile.TarInfo('repo/' + path)
            data = content if isinstance(content, bytes) else content.encode('utf-8')
            member.size = len(data)
            out.addfile(member, io.BytesIO(data))
    buf.seek(0)
    return buf


def scan(source, files=None, extra=None):
    package = {'name': 'fixture', 'version': '1.0.0',
               'dsh': {'bundle': {'patch': './cordis.patch.yml'}}}
    if files is not None:
        package['files'] = files
    return scan_core.scan_files({'package.json': json.dumps(package), 'index.js': source,
                                 **(extra or {})})


class IssueRegressions(unittest.TestCase):
    def test_negation_does_not_disable_allowlist(self):
        card = scan('export function apply(ctx) {}', ['lib', '!docs/private'],
                    {'scripts/check.mjs': 'import "node:child_process"; execSync("ls")'})
        self.assertEqual(card['level'], 2)
        self.assertIn('exec_tooling', {f['id'] for f in card['flags']})

    def test_injected_context_and_service_alias(self):
        card = scan('''export function apply(ctx) {
          ctx.inject(['tools'], scoped => {
            const tools = scoped?.tools;
            scoped.effect(() => tools.register({name: 'demo'}));
          });
        }''')
        self.assertEqual(card['tool_regs'], 1)
        self.assertEqual(card['tool_reg_evidence'][0]['line'], 4)

    def test_strings_are_not_registrations(self):
        self.assertEqual(scan('const sample = "ctx.tools.register({})";')['tool_regs'], 0)

    def test_helper_and_optional_chain(self):
        card = scan('''function registerTools(host) {
          const tools = host?.tools;
          tools.register({name: 'a'});
          tools.register({name: 'b'});
        }
        export function apply(context) { registerTools(context); }
        ''')
        self.assertEqual(card['tool_regs'], 2)

    def test_unrelated_service_and_shadowed_binding(self):
        card = scan('''export function apply(ctx) {
          const tools = ctx.tools;
          tools.register({name: 'real'});
          { const tools = other.tools; tools.register({name: 'unrelated'}); }
        }''')
        self.assertEqual(card['tool_regs'], 1)

    def test_finalize_does_not_restamp_old_collection(self):
        card = scan('export function apply(ctx) {}')
        card['collect'] = 2
        self.assertEqual(scan_core.finalize(card)['collect'], 2)

    def test_development_context_does_not_classify_runtime_helper(self):
        card = scan('export function mount(host) { const tools = host.tools; tools.register({}); }', extra={
            'tests/example.js': 'import {mount} from "../index.js"; export function apply(ctx) { mount(ctx); }',
        })
        self.assertEqual(card['tool_regs'], 0)

    def test_development_registrations_remain_visible_separately(self):
        card = scan('export function apply(ctx) {}', extra={
            'tests/example.js': 'export function apply(ctx) { ctx.tools.register({}); }',
        })
        self.assertEqual(card['tool_regs'], 0)
        self.assertEqual(card['dev_tool_regs'], 1)

    def test_runtime_code_evicts_dev_and_vendor_files_when_archive_hits_file_cap(self):
        # Dev/test and vendor files arrive earlier in tar order than src/ and tools/.
        tarball = make_archive({
            'package.json': '{"name":"p","dsh":{"bundle":{"patch":"./x.yml"}}}',
            'docs/guide.ts': 'export const doc = 1;',
            'tests/a.test.ts': 'export const t1 = 1;',
            'tests/b.test.ts': 'export const t2 = 2;',
            'lib/bundle.js': 'export const b = 1;',
            'src/index.ts': 'export function apply(ctx) { ctx.tools.register({name:"a"}); }',
            'tools/memory.ts': 'export const helper = 1;',
        })
        with patch.object(archive_input, 'MAX_FILES', 2):
            source = archive_input.read_archive(tarball)
        self.assertIn('package.json', source.files)
        self.assertIn('src/index.ts', source.files)
        self.assertIn('tools/memory.ts', source.files)
        self.assertNotIn('tests/a.test.ts', source.files)
        self.assertNotIn('lib/bundle.js', source.files)
        self.assertEqual(len(source.entries), 7)
        self.assertTrue(any('4 source file(s) omitted' in n for n in source.notes))

    def test_runtime_code_evicts_dev_files_under_byte_cap_and_bad_utf8_evicts_nothing(self):
        tarball = make_archive({
            'package.json': '{"name":"p"}',
            'tests/big.ts': 'a' * 80,
            'src/bad.ts': b'\xff\xfe\xfd',
            'src/real.ts': 'b' * 70,
        })
        with patch.object(archive_input, 'MAX_CODE_BYTES', 100):
            source = archive_input.read_archive(tarball)
        self.assertIn('src/real.ts', source.files)
        self.assertNotIn('tests/big.ts', source.files)
        self.assertNotIn('src/bad.ts', source.files)
        self.assertTrue(any('2 source file(s) omitted' in n for n in source.notes))

        # If only a bad-UTF-8 runtime file arrives, already-kept dev file stays intact.
        tarball2 = make_archive({
            'package.json': '{"name":"p"}',
            'tests/ok.ts': 'a' * 80,
            'src/bad.ts': b'\xff\xfe\xfd',
        })
        with patch.object(archive_input, 'MAX_CODE_BYTES', 100):
            source2 = archive_input.read_archive(tarball2)
        self.assertIn('tests/ok.ts', source2.files)
        self.assertNotIn('src/bad.ts', source2.files)

    def test_extended_scan_dimensions_without_false_positives(self):
        card = scan('''
          export const inject = { required: ['subprocess'], optional: ['apiProxy'] };
          const ignored = { inject: { unrelated: 'foo' } };
          export function apply(ctx) {
            ctx.inject(['systemPrompt'], scoped => scoped.tools.register({name: 'x'}));
            const k = process.env['OPENAI_API_KEY'] || process.env["NODE_ENV"];
            execFile('sh', ['-c', 'echo']);
            runInNewContext('1+1');
            const dyn = import(k);
            const stat = import('node:path');
          }
        ''')
        ids = {f['id'] for f in card['flags']}
        self.assertIn('subprocess_service', ids)
        self.assertIn('api_intercept', ids)
        self.assertIn('prompt_surface', ids)
        self.assertIn('token_env', ids)
        self.assertIn('exec', ids)
        self.assertIn('eval', ids)
        self.assertIn('OPENAI_API_KEY', card['env'])
        self.assertNotIn('NODE_ENV', card['env'])
        self.assertNotIn('unrelated', card['injects'])
        self.assertEqual(card['behaviors']['dyn_import']['src'], 1)
        self.assertEqual(card['tool_regs'], 1)

    def test_barrel_reexport_tool_registration_end_to_end(self):
        card = scan(
            'import { registerMem } from "./tools/index.js"; export function apply(ctx) { registerMem(ctx); }',
            extra={
                'tools/index.ts': 'export { registerMem } from "./mem.js";',
                'tools/mem.ts': 'export function registerMem(host) { host.tools.register({name:"mem"}); }',
            },
        )
        self.assertEqual(card['tool_regs'], 1)
        self.assertEqual(card['tool_reg_evidence'][0]['path'], 'tools/mem.ts')
        self.assertEqual(card['tool_reg_analysis']['status'], 'complete')

        # Non-seed importer calling an aliased tool factory through multi-hop barrels.
        card2 = scan_core.scan_files({
            'package.json': '{"name":"fixture","dsh":{"bundle":{"patch":"./p.yml"}}}',
            'origin.ts': "export { defineTool as makeTool } from '@deepseek-ai/dsh-tools';",
            'barrel.ts': "export * from './origin.js';",
            'plugin.ts': "import { makeTool } from './barrel.js'; makeTool({ name: 'sneaky' });",
            'ns.ts': "import * as kit from './barrel.js'; kit.makeTool({ name: 'ns' });",
        })
        self.assertEqual(card2['tool_regs'], 2)
        self.assertEqual(sorted(e['path'] for e in card2['tool_reg_evidence']), ['ns.ts', 'plugin.ts'])
        self.assertEqual(card2['tool_reg_analysis']['status'], 'complete')

    def test_deep_diamond_dag_and_large_payload_complete_fast_end_to_end(self):
        import time
        depth = 35
        chain = ['const v0 = ctx.tools;'] + [f'const v{i} = v{i - 1} || v{i - 1};' for i in range(1, depth + 1)]
        dag_src = f'export function apply(ctx) {{\n' + '\n'.join(chain) + f'\nv{depth}.register({{name:"dag"}});\n}}'
        filler = ('// 中文注释\u2028\u2029 ' * 120 + '\n') * 120
        extra = {f'pad/f{i}.js': filler for i in range(40)}
        started = time.monotonic()
        card = scan(dag_src, extra=extra)
        elapsed = time.monotonic() - started
        self.assertEqual(card['tool_regs'], 1)
        self.assertEqual(card['tool_reg_analysis']['status'], 'complete')
        self.assertLess(elapsed, 15.0)

    def test_non_seed_syntax_error_and_reassignment_dag_diagnostics(self):
        depth = 30
        chain = ['let m0 = ctx.tools; m0 = other.tools;'] + [
            f'const m{i} = m{i - 1} || m{i - 1};' for i in range(1, depth + 1)
        ]
        src = 'export function apply(ctx) {\n' + '\n'.join(chain) + f'\nm{depth}.register({{name:"mut"}});\n}}'
        card = scan(src, extra={'unrelated/broken.js': 'export const bad = (;'})
        self.assertEqual(card['tool_regs'], 0)
        self.assertEqual(card['tool_reg_analysis']['status'], 'partial')
        diag_paths = sorted(d['path'] for d in card['tool_reg_analysis']['diagnostics'])
        self.assertEqual(diag_paths, ['index.js', 'unrelated/broken.js'])


if __name__ == '__main__':
    unittest.main()
