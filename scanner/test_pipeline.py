import io
import json
import os
import pathlib
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import analysis
import archive_input
import pipeline
import render_pages
import scan_core


def archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as output:
        for path, content in files.items():
            member = tarfile.TarInfo('repo/' + path)
            data = content.encode()
            member.size = len(data)
            output.addfile(member, io.BytesIO(data))
    buffer.seek(0)
    return buffer


class ArchiveTests(unittest.TestCase):
    def test_collects_paths_and_nested_ignore_metadata(self):
        source = archive_input.read_archive(archive({
            'package.json': '{"name":"p","files":["scripts"]}',
            'scripts/.npmignore': 'private/\n', 'scripts/private/a.mjs': 'execSync("ls")',
            'assets/photo.png': 'not-code',
        }))
        self.assertIn('scripts/.npmignore', source.files)
        self.assertIn({'path': 'assets/photo.png', 'type': 'file'}, source.entries)
        card = scan_core.scan_files(source.files, source.entries, source.notes)
        self.assertIn('exec_tooling', {f['id'] for f in card['flags']})

    def test_code_cap_never_truncates_metadata_or_hides_incomplete_count(self):
        with patch.object(archive_input, 'MAX_FILES', 1):
            source = archive_input.read_archive(archive({
                'a.js': 'const a = 1', 'b.js': 'const b = 2',
                'package.json': '{"name":"p"}', 'scripts/.npmignore': 'private/',
            }))
        self.assertIn('package.json', source.files)
        self.assertIn('scripts/.npmignore', source.files)
        self.assertTrue(source.notes)
        self.assertEqual(scan_core.scan_files(source.files, source.entries, source.notes)
                         ['tool_reg_analysis']['status'], 'partial')

    def test_incomplete_metadata_fails_instead_of_claiming_files_are_absent(self):
        with patch.object(archive_input, 'MAX_ENTRIES', 1):
            with self.assertRaisesRegex(ValueError, 'metadata incomplete'):
                archive_input.read_archive(archive({'package.json': '{}', 'index.js': ''}))

    def test_rejects_archive_path_traversal(self):
        with self.assertRaisesRegex(ValueError, 'Unsafe archive path'):
            archive_input.read_archive(archive({'../outside.js': 'danger'}))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=analysis.ROOT / 'tmp')
        self.root = pathlib.Path(self.temp.name)
        (self.root / 'data').mkdir()
        (self.root / 'docs').mkdir()
        self.patches = [patch.object(pipeline, 'ROOT', self.root),
                        patch.object(pipeline, 'SCANS', self.root / 'data/scans'),
                        patch.object(pipeline, 'DOCS', self.root / 'docs')]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def test_old_schema_is_refetched_even_when_push_time_is_unchanged(self):
        repo = {'full_name': 'owner/plugin', 'stars': 1, 'description': 'current', 'pushed_at': 'same'}
        (self.root / 'data/repos.json').write_text(json.dumps([repo]))
        (self.root / 'data/scans').mkdir()
        old = {'repo': repo['full_name'], 'pushed_at': 'same', 'collect': 3,
               'status': 'ok', 'first_seen': '2026-01-01'}
        (self.root / 'data/scans/owner__plugin.json').write_text(json.dumps(old))
        source = archive_input.ScanInput({'package.json': '{"name":"p"}',
                                        'index.js': 'export function apply(ctx) { ctx.tools.register({}); }'}, [], [])
        with patch.object(pipeline, 'fetch_files', return_value=source) as download:
            pipeline.main(workers=1)
        self.assertEqual(download.call_count, 1)
        card = json.loads((self.root / 'docs/data.json').read_text())['plugins'][0]
        self.assertEqual(card['collect'], scan_core.COLLECT_VERSION)
        self.assertEqual(card['tool_regs'], 1)
        self.assertEqual(card['first_seen'], '2026-01-01')
        with patch.object(pipeline, 'fetch_files', side_effect=AssertionError('fresh cache was refetched')):
            pipeline.main(workers=1)

    def test_deterministic_skip_is_cached_until_push_or_schema_change(self):
        repos = [
            {'full_name': 'owner/no-code', 'stars': 1, 'description': 'empty', 'pushed_at': 't1'},
            {'full_name': 'owner/bad-pkg', 'stars': 2, 'description': 'bom', 'pushed_at': 't1'},
        ]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))

        def fail_deterministic(full_name, branch=None):
            if full_name == 'owner/no-code':
                raise ValueError('no scannable code')
            raise ValueError('package.json: invalid package.json: Unexpected UTF-8 BOM')

        with patch.object(pipeline, 'fetch_files', side_effect=fail_deterministic):
            pipeline.main(workers=1)

        first = json.loads((self.root / 'docs/data.json').read_text())
        self.assertEqual(first['scanned'], 0)
        self.assertEqual(first['total'], 2)
        for plugin in first['plugins']:
            self.assertEqual(plugin['level'], -1)
            self.assertEqual(plugin['collect'], scan_core.COLLECT_VERSION)
            self.assertEqual(plugin['refresh_status'], 'current')

        repos[0]['stars'] = 9
        repos[0]['description'] = 'updated empty'
        repos[1]['stars'] = 5
        repos[1]['description'] = 'updated bom'
        (self.root / 'data/repos.json').write_text(json.dumps(repos))

        with patch.object(pipeline, 'fetch_files',
                          side_effect=AssertionError('deterministic skip was refetched')):
            pipeline.main(workers=1)

        second = json.loads((self.root / 'docs/data.json').read_text())
        self.assertEqual(second['scanned'], 0)
        self.assertEqual(second['total'], 2)
        by_repo = {p['repo']: p for p in second['plugins']}
        self.assertEqual(by_repo['owner/no-code']['stars'], 9)
        self.assertEqual(by_repo['owner/no-code']['description'], 'updated empty')
        self.assertEqual(by_repo['owner/bad-pkg']['stars'], 5)
        self.assertEqual(by_repo['owner/bad-pkg']['level'], -1)

        # Sharded finalize must also skip scan_core.finalize() on cached skipped cards.
        pipeline.finalize_dataset()

        # A new push invalidates the cached skip and triggers a re-scan.
        repos[0]['pushed_at'] = 't2'
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        valid_source = archive_input.ScanInput({'package.json': '{"name":"fixed"}'}, [], [])
        with patch.object(pipeline, 'fetch_files', return_value=valid_source) as download:
            pipeline.main(workers=1)
        self.assertEqual(download.call_count, 1)
        self.assertEqual(download.call_args.args[0], 'owner/no-code')
        third = json.loads((self.root / 'docs/data.json').read_text())
        self.assertEqual(third['scanned'], 1)
        by_repo = {p['repo']: p for p in third['plugins']}
        self.assertEqual(by_repo['owner/no-code']['status'], 'ok')
        self.assertEqual(by_repo['owner/bad-pkg']['level'], -1)

    def test_transient_skip_is_always_retried(self):
        repo = {'full_name': 'owner/flaky', 'stars': 1, 'description': 'flaky', 'pushed_at': 't1'}
        (self.root / 'data/repos.json').write_text(json.dumps([repo]))
        with patch.object(pipeline, 'fetch_files',
                          side_effect=ValueError('download failed for owner/flaky: refs/heads/main: curl exited 22')):
            pipeline.main(workers=1)
        first = json.loads((self.root / 'docs/data.json').read_text())
        self.assertEqual(first['scanned'], 0)

        valid_source = archive_input.ScanInput({'package.json': '{"name":"ok"}'}, [], [])
        with patch.object(pipeline, 'fetch_files', return_value=valid_source) as download:
            pipeline.main(workers=1)
        self.assertEqual(download.call_count, 1)
        second = json.loads((self.root / 'docs/data.json').read_text())
        self.assertEqual(second['scanned'], 1)
        self.assertEqual(second['plugins'][0]['status'], 'ok')
        self.assertFalse(pipeline._is_cacheable_skip('skipped: analysis timeout after retry: timed out'))

    def test_budget_retains_old_version_and_marks_deferred_summary(self):
        repos = [{'full_name': f'owner/p{i}', 'stars': 2 - i, 'description': 'new', 'pushed_at': 'same'} for i in range(2)]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        published = {'repo': 'owner/p1', 'stars': 1, 'level': 2, 'flags': [], 'status': 'ok',
                     'tool_regs': 0, 'files_scanned': 1}
        (self.root / 'docs/data.json').write_text(json.dumps({'plugins': [published]}))
        source = archive_input.ScanInput({'package.json': '{"name":"p"}'}, [], [])
        with patch.object(pipeline, 'fetch_files', return_value=source):
            pipeline.main(workers=1, budget=1)
        deferred = json.loads((self.root / 'docs/data.json').read_text())['plugins'][1]
        self.assertIsNone(deferred['collect'])
        self.assertEqual(deferred['refresh_status'], 'deferred')

    def test_cold_cache_prioritizes_a_move_over_an_unrelated_refresh(self):
        repos = [{'full_name': 'owner/popular', 'stars': 40, 'description': '', 'pushed_at': 'same'},
                 {'full_name': 'new/plugin', 'stars': 1, 'description': '', 'pushed_at': 'same'}]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        published = {'repo': 'old/plugin', 'first_seen': '2026-01-01', 'status': 'ok'}
        (self.root / 'docs/data.json').write_text(json.dumps({'plugins': [published]}))
        source = archive_input.ScanInput({'package.json': '{"name":"p"}'}, [], [])
        with patch.object(pipeline.aliases, 'load', return_value={'old__plugin': 'new__plugin'}), \
                patch.object(pipeline, 'fetch_files', return_value=source) as download:
            pipeline.main(workers=1, budget=1)
        self.assertEqual(download.call_args.args[0], 'new/plugin')
        card = json.loads((self.root / 'docs/data.json').read_text())['plugins'][0]
        self.assertEqual(card['repo'], 'new/plugin')
        self.assertEqual(card['first_seen'], '2026-01-01')

    def test_environment_failure_is_not_written_as_a_successful_card(self):
        (self.root / 'data/scans').mkdir()
        repo = {'full_name': 'owner/plugin', 'stars': 1, 'description': '', 'pushed_at': 'same'}
        with patch.object(pipeline, 'fetch_files', side_effect=analysis.AnalysisRuntimeError('worker stopped')):
            with self.assertRaises(analysis.AnalysisRuntimeError):
                pipeline.scan_repo(repo)
        self.assertFalse((self.root / 'data/scans/owner__plugin.json').exists())

    def test_batch_worker_failure_does_not_publish_partial_dataset(self):
        repos = [{'full_name': f'owner/p{i}', 'stars': i, 'description': '', 'pushed_at': 'same'} for i in range(3)]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        published = '{"plugins":[],"generated_at":"previous"}'
        (self.root / 'docs/data.json').write_text(published)
        with patch.object(pipeline, 'fetch_files', side_effect=analysis.AnalysisRuntimeError('worker stopped')):
            with self.assertRaisesRegex(analysis.AnalysisRuntimeError, 'worker stopped'):
                pipeline.main(workers=1)
        self.assertEqual((self.root / 'docs/data.json').read_text(), published)

    def test_cli_parse_args_backwards_compatible_and_shard_flags(self):
        self.assertEqual(pipeline.parse_args([]), {
            'limit': None, 'workers': 8, 'budget': None, 'analysis_workers': None,
            'shard': None, 'scan_only': False, 'shard_out': None,
            'finalize_only': False, 'merge_dirs': [], 'merge_only': False,
        })
        legacy = pipeline.parse_args(['all', '16', '2500'])
        self.assertIsNone(legacy['limit'])
        self.assertEqual(legacy['workers'], 16)
        self.assertEqual(legacy['budget'], 2500)
        probe = pipeline.parse_args(['100', '8'])
        self.assertEqual((probe['limit'], probe['workers'], probe['budget']), (100, 8, None))
        sharded = pipeline.parse_args([
            'all', '20', '2500', '--shard', '2/4', '--scan-only',
            '--shard-out', 'out/s2', '--analysis-workers', '4',
        ])
        self.assertEqual(sharded['shard'], '2/4')
        self.assertTrue(sharded['scan_only'])
        self.assertEqual(sharded['shard_out'], pathlib.Path('out/s2'))
        self.assertEqual(sharded['analysis_workers'], 4)
        for bad in ('4/4', '-1/4', '0/0', 'abc', '1/2/3'):
            with self.assertRaises(ValueError):
                pipeline.parse_shard(bad)

    def test_sharded_scan_and_finalize_matches_non_sharded_output_exactly(self):
        repos = [
            {'full_name': 'owner/cached-ok', 'stars': 50, 'description': 'updated desc', 'pushed_at': 't1'},
            {'full_name': 'owner/tie-b', 'stars': 30, 'description': 'b', 'pushed_at': 't2'},
            {'full_name': 'owner/tie-a', 'stars': 30, 'description': 'a', 'pushed_at': 't2'},
            {'full_name': 'owner/fail-dl', 'stars': 25, 'description': 'broken', 'pushed_at': 't2'},
            {'full_name': 'owner/fresh-1', 'stars': 20, 'description': 'f1', 'pushed_at': 't2'},
            {'full_name': 'owner/fresh-2', 'stars': 15, 'description': 'f2', 'pushed_at': 't2'},
            {'full_name': 'owner/deferred-pub', 'stars': 10, 'description': 'd1', 'pushed_at': 't2'},
            {'full_name': 'owner/deferred-new', 'stars': 5, 'description': 'd2', 'pushed_at': 't2'},
            {'full_name': 'new/moved', 'stars': 1, 'description': 'renamed', 'pushed_at': 't2'},
        ]
        sources = {
            'owner/tie-a': archive_input.ScanInput({'package.json': '{"name":"a"}'}, [], []),
            'owner/tie-b': archive_input.ScanInput({
                'package.json': '{"name":"b"}',
                'index.js': 'export function apply(ctx) { ctx.tools.register({}); }',
            }, [], []),
            'owner/fresh-1': archive_input.ScanInput({'package.json': '{"name":"f1"}'}, [], []),
            'owner/fresh-2': archive_input.ScanInput({'package.json': '{"name":"f2"}'}, [], []),
            'new/moved': archive_input.ScanInput({'package.json': '{"name":"m"}'}, [], []),
        }
        cached_card = scan_core.scan_files({'package.json': '{"name":"c"}'}, [], [])
        cached_card.update({
            'repo': 'owner/cached-ok', 'stars': 10, 'description': 'old desc',
            'pushed_at': 't1', 'status': 'ok', 'first_seen': '2026-01-02',
        })
        published_doc = {'plugins': [
            {'repo': 'old/moved', 'stars': 1, 'level': 0, 'flags': [], 'status': 'ok',
             'first_seen': '2026-01-01', 'tool_regs': 0, 'files_scanned': 0},
            {'repo': 'owner/deferred-pub', 'stars': 10, 'level': 2, 'flags': [], 'status': 'ok',
             'first_seen': '2026-01-03', 'tool_regs': 0, 'files_scanned': 1},
        ]}
        alias_map = {'old__moved': 'new__moved'}

        def fake_fetch(full_name, branch=None):
            if full_name == 'owner/fail-dl':
                raise ValueError('download failed 404')
            return sources[full_name]

        def init_workspace(base):
            (base / 'data/scans').mkdir(parents=True)
            (base / 'docs').mkdir(parents=True)
            (base / 'data/repos.json').write_text(json.dumps(repos))
            (base / 'data/scans/owner__cached-ok.json').write_text(json.dumps(cached_card))
            (base / 'docs/data.json').write_text(json.dumps(published_doc))

        single_root = self.root / 'single'
        sharded_root = self.root / 'sharded'
        init_workspace(single_root)
        init_workspace(sharded_root)

        with patch.object(pipeline, 'ROOT', single_root), \
                patch.object(pipeline, 'SCANS', single_root / 'data/scans'), \
                patch.object(pipeline, 'DOCS', single_root / 'docs'), \
                patch.object(pipeline.aliases, 'load', return_value=alias_map), \
                patch.object(pipeline, 'fetch_files', side_effect=fake_fetch):
            pipeline.main(workers=2, budget=6)

        shard_dirs = [self.root / f'shard-{i}' for i in range(3)]
        with patch.object(pipeline, 'ROOT', sharded_root), \
                patch.object(pipeline, 'SCANS', sharded_root / 'data/scans'), \
                patch.object(pipeline, 'DOCS', sharded_root / 'docs'), \
                patch.object(pipeline.aliases, 'load', return_value=alias_map), \
                patch.object(pipeline, 'fetch_files', side_effect=fake_fetch):
            for i, out_dir in enumerate(shard_dirs):
                pipeline.main(workers=2, budget=6, shard=f'{i}/3', scan_only=True, shard_out=out_dir)
            # Shards must not overwrite docs/data.json before finalize
            self.assertEqual(json.loads((sharded_root / 'docs/data.json').read_text()), published_doc)
            # Each shard only emits its own slice, disjoint and summing to budget=6
            per_shard = [{p.name for p in d.glob('*.json')} for d in shard_dirs]
            self.assertEqual(sum(len(s) for s in per_shard), 6)
            self.assertEqual(len(set().union(*per_shard)), 6)
            with patch.object(pipeline, 'fetch_files', side_effect=AssertionError('finalize must not download')):
                pipeline.main(budget=6, finalize_only=True, merge_dirs=shard_dirs)

        single_data = json.loads((single_root / 'docs/data.json').read_text())
        sharded_data = json.loads((sharded_root / 'docs/data.json').read_text())
        single_data.pop('generated_at')
        sharded_data.pop('generated_at')
        self.assertEqual(sharded_data, single_data)

        single_badges = {p.name: p.read_text() for p in (single_root / 'docs/badge').glob('*.json')}
        sharded_badges = {p.name: p.read_text() for p in (sharded_root / 'docs/badge').glob('*.json')}
        self.assertEqual(sharded_badges, single_badges)
        self.assertIn('old__moved.json', sharded_badges)

    def test_single_repo_timeout_retries_once_and_recovers_without_refetching(self):
        (self.root / 'data/scans').mkdir()
        repo = {'full_name': 'owner/slow-once', 'stars': 5, 'description': '', 'pushed_at': 'same'}
        source = archive_input.ScanInput({'package.json': '{"name":"p"}'}, [], [])
        good_card = scan_core.scan_files(source.files, source.entries, source.notes)
        with patch.object(pipeline, 'fetch_files', return_value=source) as download, \
                patch.object(pipeline.scan_core, 'scan_files',
                             side_effect=[analysis.AnalysisTimeoutError('timed out'), good_card]) as analyze:
            card = pipeline.scan_repo(repo)
        self.assertEqual(download.call_count, 1)
        self.assertEqual(analyze.call_count, 2)
        self.assertEqual(card['status'], 'ok')
        self.assertEqual(card['refresh_status'], 'current')

    def test_persistent_single_repo_timeout_isolates_repo_when_worker_is_healthy(self):
        repos = [
            {'full_name': 'owner/bad-timeout', 'stars': 10, 'description': '', 'pushed_at': 'same'},
            {'full_name': 'owner/good-repo', 'stars': 5, 'description': '', 'pushed_at': 'same'},
        ]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        bad_src = archive_input.ScanInput({'package.json': '{"name":"bad"}', 'bad.js': 'const x = 1;'}, [], [])
        good_src = archive_input.ScanInput({'package.json': '{"name":"good"}'}, [], [])
        good_card = scan_core.scan_files(good_src.files, good_src.entries, good_src.notes)

        def fake_fetch(full_name, branch=None):
            return bad_src if full_name == 'owner/bad-timeout' else good_src

        def fake_scan(files, entries, notes):
            if 'bad.js' in files:
                raise analysis.AnalysisTimeoutError('timed out after 90s')
            return dict(good_card)

        with patch.object(pipeline, 'fetch_files', side_effect=fake_fetch), \
                patch.object(pipeline.scan_core, 'scan_files', side_effect=fake_scan), \
                patch.object(analysis, 'ping', return_value={'version': 1, 'node': '24.17.0'}) as health:
            pipeline.main(workers=2)
        self.assertTrue(any(call.kwargs.get('fresh') is True for call in health.call_args_list))
        published = json.loads((self.root / 'docs/data.json').read_text())
        self.assertEqual(published['total'], 2)
        self.assertEqual(published['scanned'], 1)
        by_repo = {p['repo']: p for p in published['plugins']}
        self.assertTrue(by_repo['owner/bad-timeout']['status'].startswith('skipped: analysis timeout after retry'))
        self.assertEqual(by_repo['owner/bad-timeout']['level'], -1)
        self.assertEqual(by_repo['owner/good-repo']['status'], 'ok')

    def test_timeout_with_unhealthy_worker_aborts_batch_without_publishing(self):
        repos = [{'full_name': 'owner/bad-timeout', 'stars': 10, 'description': '', 'pushed_at': 'same'}]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        previous = '{"plugins":[],"generated_at":"previous"}'
        (self.root / 'docs/data.json').write_text(previous)
        src = archive_input.ScanInput({'package.json': '{"name":"bad"}'}, [], [])

        def fake_ping(fresh=False, deadline=60):
            if fresh:
                raise analysis.AnalysisRuntimeError('node crashed on ping')
            return {'version': 1, 'node': '24.17.0'}

        with patch.object(pipeline, 'fetch_files', return_value=src), \
                patch.object(pipeline.scan_core, 'scan_files',
                             side_effect=analysis.AnalysisTimeoutError('timed out')), \
                patch.object(analysis, 'ping', side_effect=fake_ping):
            with self.assertRaisesRegex(analysis.AnalysisRuntimeError, 'health check failed'):
                pipeline.main(workers=1)
        self.assertFalse((self.root / 'data/scans/owner__bad-timeout.json').exists())
        self.assertEqual((self.root / 'docs/data.json').read_text(), previous)

    def test_analysis_workers_bounded_by_cpu_and_pool_closed_on_exit(self):
        repos = [{'full_name': 'owner/p0', 'stars': 1, 'description': '', 'pushed_at': 'same'}]
        (self.root / 'data/repos.json').write_text(json.dumps(repos))
        src = archive_input.ScanInput({'package.json': '{"name":"p"}'}, [], [])
        with patch.object(os, 'cpu_count', return_value=4), \
                patch.object(analysis, 'configure', wraps=analysis.configure) as cfg, \
                patch.object(analysis, 'close_pool', wraps=analysis.close_pool) as close_pool, \
                patch.object(pipeline, 'fetch_files', return_value=src):
            pipeline.main(workers=16)
        cfg.assert_called_once_with(max_workers=4)
        self.assertEqual(close_pool.call_count, 1)

    def test_write_badge_skips_unchanged_files(self):
        (self.root / 'docs/badge').mkdir(parents=True)
        card = {'repo': 'new/plugin', 'level': 2, 'flags': [{'id': 'exec', 'evidence': 'a.js:1'}]}
        aliases_map = {'new__plugin': ['old__plugin']}
        self.assertEqual(pipeline.write_badge(card, aliases_map), 2)
        paths = [self.root / 'docs/badge/new__plugin.json', self.root / 'docs/badge/old__plugin.json']
        old_ts = 1_700_000_000
        for p in paths:
            os.utime(p, (old_ts, old_ts))
        self.assertEqual(pipeline.write_badge(card, aliases_map), 0)
        for p in paths:
            self.assertEqual(int(p.stat().st_mtime), old_ts)
        card['level'] = 3
        self.assertEqual(pipeline.write_badge(card, aliases_map), 2)
        self.assertIn('C3', paths[0].read_text())

    def test_merge_only_and_corrupt_shard_card_rejected(self):
        shard_dir = self.root / 'shard-in'
        shard_dir.mkdir()
        (shard_dir / 'owner__p1.json').write_text(json.dumps({'repo': 'owner/p1', 'status': 'ok'}))
        pipeline.main(merge_only=True, merge_dirs=[shard_dir])
        self.assertTrue((self.root / 'data/scans/owner__p1.json').exists())
        self.assertFalse((self.root / 'docs/data.json').exists())

        bad_dir = self.root / 'shard-bad'
        bad_dir.mkdir()
        (bad_dir / 'bad.json').write_text('{not json')
        with self.assertRaisesRegex(ValueError, 'Corrupt shard card'):
            pipeline.merge_shard_dirs([bad_dir])


class PresentationTests(unittest.TestCase):
    def test_partial_and_deferred_are_visible_and_evidence_is_escaped(self):
        page = render_pages.page({'repo': 'owner/plugin', 'level': 2, 'type': 'plugin',
                                  'flags': [], 'tool_regs': 0, 'refresh_status': 'deferred',
                                  'tool_reg_analysis': {'status': 'partial', 'diagnostics': [
                                      {'path': '<index>.js', 'line': 7, 'reason': '<script>alert(1)</script>'}]}})
        self.assertIn('analysis is incomplete', page)
        self.assertIn('Refresh pending', page)
        self.assertIn('&lt;script&gt;', page)
        self.assertNotIn('<script>alert(1)</script>', page)

    def test_render_pages_skips_unchanged_files(self):
        intermediate = analysis.ROOT / 'tmp'
        intermediate.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=intermediate) as temp_dir:
            out = pathlib.Path(temp_dir)
            plugin = {'repo': 'owner/plugin', 'level': 1, 'stars': 12, 'type': 'plugin',
                      'flags': [], 'tool_regs': 0, 'first_seen': '2026-01-01', 'description': 'hi'}
            page_path = out / 'owner__plugin.html'
            self.assertTrue(render_pages.write_if_changed(page_path, render_pages.page(plugin)))
            coll_dir = out / 'c'
            coll_dir.mkdir()
            render_pages.write_collections([plugin], coll_dir)
            feed_path = out / 'feed.xml'
            render_pages.write_feed([plugin], feed_path, '2026-12-28')

            tracked = [page_path, feed_path, *coll_dir.glob('*.html')]
            old_ts = 1_700_000_000
            for path in tracked:
                os.utime(path, (old_ts, old_ts))

            self.assertFalse(render_pages.write_if_changed(page_path, render_pages.page(plugin)))
            render_pages.write_collections([plugin], coll_dir)
            render_pages.write_feed([plugin], feed_path, '2026-12-28')
            for path in tracked:
                self.assertEqual(int(path.stat().st_mtime), old_ts)

            plugin['description'] = 'changed'
            self.assertTrue(render_pages.write_if_changed(page_path, render_pages.page(plugin)))
            self.assertIn('changed', page_path.read_text())


if __name__ == '__main__':
    unittest.main()
