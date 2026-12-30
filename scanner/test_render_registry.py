import gzip
import json
import os
import pathlib
import tempfile
import unittest

import render_registry


def dataset(count=123):
    return {
        'generated_at': '2026-10-28T00:00:00+00:00',
        'total': count, 'scanned': count - 1, 'discovered': count + 2,
        'plugins': [{
            'repo': f'owner/plugin-{i}', 'stars': count - i,
            'description': '</script><script>alert(1)</script>' if i == 0 else (
                'x' * 220 if i == 1 else f'Plugin {i}'
            ),
            'level': -1 if i == count - 1 else i % 4,
            'type': 'plugin' if i % 2 else 'skill', 'injects': ['tools', f'service-{i}'],
            'flags': [{'id': 'exec', 'evidence': f'index.js:{i + 1}'}],
            'tool_regs': 1, 'tool_reg_evidence': [{'path': 'index.js', 'line': i + 1}],
            'tool_reg_analysis': {'status': 'partial', 'diagnostics': [{'reason': 'unresolved'}]},
            'refresh_status': 'deferred', 'status': 'ok',
        } for i in range(count)],
    }


def unpack_shard(payload):
    if isinstance(payload, dict) and payload.get('v') == 2:
        return [{
            'repo': r[0], 'stars': r[1], 'description': r[2],
            'type': r[3], 'level': r[4], 'injects': r[5], 'flags': r[6],
        } for r in payload['rows']]
    return payload


class RegistryBuildTests(unittest.TestCase):
    def setUp(self):
        intermediate = pathlib.Path(__file__).resolve().parent.parent / 'tmp'
        intermediate.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=intermediate)
        self.docs = pathlib.Path(self.temp.name)
        (self.docs / 'registry.html').write_text(
            '<head><!--REGISTRY_STYLE_START--><!--REGISTRY_STYLE_END--></head>'
            '<body><!--REGISTRY_BOOTSTRAP_START--><!--REGISTRY_BOOTSTRAP_END--></body>')
        (self.docs / 'index.html').write_text(
            '<head><!--HOME_STYLE_START--><!--HOME_STYLE_END--></head>'
            '<body><span id="liveStat"><!--HOME_STAT_START--><!--HOME_STAT_END--></span>'
            '<!--HOME_BOOTSTRAP_START--><!--HOME_BOOTSTRAP_END--></body>')
        (self.docs / 'registry.js').write_text('window.registryReady = true;')
        (self.docs / 'home.js').write_text('window.homeReady = true;')
        (self.docs / 'i18n.js').write_text('window.xray = {};')
        (self.docs / 'style.css').write_text('body { margin: 0; }')

    def tearDown(self):
        self.temp.cleanup()

    def build(self, data):
        (self.docs / 'data.json').write_text(json.dumps(data))
        return render_registry.build(self.docs)

    def test_compact_shards_preserve_every_repo_and_cap_list_descriptions(self):
        data = dataset()
        manifest = self.build(data)
        self.assertEqual(manifest['shard_format'], 2)
        raw_shards = [json.loads((self.docs / path).read_text()) for path in manifest['indexes']]
        self.assertTrue(all(isinstance(s, dict) and s.get('v') == 2 for s in raw_shards))
        index = [row for shard in raw_shards for row in unpack_shard(shard)]
        self.assertEqual([p['repo'] for p in index], [p['repo'] for p in data['plugins']])
        self.assertEqual(index[-1]['injects'], data['plugins'][-1]['injects'])
        self.assertEqual(index[0]['flags'], ['exec'])
        self.assertLessEqual(len(index[1]['description']), 160)
        restored = {}
        for path in manifest['details'].values():
            restored.update(json.loads((self.docs / path).read_text()))
        self.assertEqual(restored, {p['repo']: p for p in data['plugins']})
        self.assertEqual(len(restored['owner/plugin-1']['description']), 220)
        for repo in restored:
            path = manifest['details'][render_registry.bucket(repo)]
            self.assertIn(repo, json.loads((self.docs / path).read_text()))
        stats = json.loads((self.docs / 'stats.json').read_text())
        self.assertEqual(stats['levels']['3'], 30)
        self.assertEqual(stats['scanned'], 122)
        self.assertEqual(stats['total'], 123)

    def test_bootstrap_includes_preloaded_filter_slices_and_counts(self):
        data = dataset(260)
        manifest = self.build(data)
        page = (self.docs / 'registry.html').read_text()
        self.assertNotIn('</script><script>alert', page)
        self.assertIn('\\u003c/script>', page)
        content = page.split('<script type="application/json" id="registryBootstrap">')[1].split('</script>')[0]
        boot = json.loads(content)
        self.assertEqual(len(boot['initial']), 50)
        self.assertEqual(boot['index'], manifest['index'])
        self.assertEqual(boot['details'], manifest['details'])
        self.assertIn('pool', boot)
        self.assertIn('slices', boot)
        self.assertIn('counts', boot)
        pool = unpack_shard({'v': 2, 'rows': boot['pool']})
        # Verify instant slices match exact filter predicates from source data.
        c3_repos = [pool[idx]['repo'] for idx in boot['slices']['3']]
        expected_c3 = [p['repo'] for p in data['plugins'] if p['level'] == 3][:50]
        self.assertEqual(c3_repos, expected_c3)
        low_repos = [pool[idx]['repo'] for idx in boot['slices']['low']]
        expected_low = [p['repo'] for p in data['plugins'] if p['level'] in (0, 1)][:50]
        self.assertEqual(low_repos, expected_low)
        plugin_repos = [pool[idx]['repo'] for idx in boot['slices']['plugin']]
        expected_plugins = [p['repo'] for p in data['plugins'] if p['type'] == 'plugin'][:50]
        self.assertEqual(plugin_repos, expected_plugins)
        self.assertEqual(boot['counts']['low'], sum(1 for p in data['plugins'] if p['level'] in (0, 1)))
        self.assertEqual(boot['counts']['plugin'], sum(1 for p in data['plugins'] if p['type'] == 'plugin'))
        self.assertIn(f'<script src="{manifest["app"]}">', page)
        self.assertIn(f'<script src="{manifest["i18n"]}">', page)
        self.assertIn(f'<link rel="stylesheet" href="{manifest["style"]}">', page)
        self.assertLess(len(gzip.compress(content.encode())), 16000)

    def test_home_bootstrap_and_ssr_stats_are_stamped_when_markers_exist(self):
        data = dataset(260)
        manifest = self.build(data)
        home = (self.docs / 'index.html').read_text()
        self.assertIn(f'<link rel="stylesheet" href="{manifest["style"]}">', home)
        self.assertIn(f'<script src="{manifest["home"]}">', home)
        self.assertIn('259', home)
        content = home.split('<script type="application/json" id="homeBootstrap">')[1].split('</script>')[0]
        hboot = json.loads(content)
        self.assertEqual(hboot['scanned'], 259)
        self.assertEqual(hboot['indexes'], manifest['indexes'])
        self.assertEqual(hboot['details'], manifest['details'])
        self.assertGreaterEqual(len(hboot['featured']), 4)
        self.assertIn('low', hboot['tabs'])
        self.assertIn('high', hboot['tabs'])

    def test_deterministic_outputs_and_one_previous_generation_survives(self):
        data = dataset()
        first = self.build(data)
        self.assertEqual(first, self.build(data))
        data['plugins'][0]['description'] = 'updated'
        second = self.build(data)
        self.assertNotEqual(first['index'], second['index'])
        self.assertTrue((self.docs / first['index']).exists())
        data['plugins'][0]['description'] = 'updated again'
        third = self.build(data)
        self.assertFalse((self.docs / first['index']).exists())
        self.assertTrue((self.docs / second['index']).exists())
        self.assertTrue((self.docs / third['index']).exists())

    def test_invalid_snapshot_cannot_overwrite_bootstrap(self):
        self.build(dataset())
        before = (self.docs / 'registry.html').read_bytes()
        data = dataset()
        data['plugins'].append(data['plugins'][0])
        with self.assertRaisesRegex(ValueError, 'total|duplicate'):
            self.build(data)
        self.assertEqual((self.docs / 'registry.html').read_bytes(), before)

    def test_rename_expires_search_and_detail_assets_with_the_old_name(self):
        data = dataset()
        before = self.build(data)
        old_repo = data['plugins'][0]['repo']
        data['plugins'][0]['repo'] = 'new-owner/plugin-0'
        after = self.build(data)
        self.assertFalse((self.docs / before['index']).exists())
        self.assertFalse((self.docs / before['indexes'][0]).exists())
        self.assertFalse((self.docs / before['details'][render_registry.bucket(old_repo)]).exists())
        self.assertTrue((self.docs / after['index']).exists())
        self.assertEqual(after, self.build(data))

    def test_missing_bootstrap_marker_fails_explicitly(self):
        (self.docs / 'registry.html').write_text('<html></html>')
        with self.assertRaisesRegex(ValueError, 'marker'):
            self.build(dataset())

    def test_search_chunks_use_coarse_5000_shards_and_client_code_is_content_addressed(self):
        first = self.build(dataset(6200))
        self.assertEqual(len(first['indexes']), 2)
        for path in first['indexes']:
            payload = json.loads((self.docs / path).read_text())
            self.assertLessEqual(len(unpack_shard(payload)), 5000)
        (self.docs / 'registry.js').write_text('window.registryReady = 2;')
        second = self.build(dataset(6200))
        self.assertNotEqual(first['app'], second['app'])
        self.assertTrue((self.docs / first['app']).exists())
        self.assertEqual((self.docs / second['app']).read_text(), 'window.registryReady = 2;')

    def test_repeated_build_skips_rewriting_unchanged_files(self):
        data = dataset()
        self.build(data)
        tracked = [
            self.docs / 'registry.html',
            self.docs / 'index.html',
            self.docs / 'stats.json',
            self.docs / 'registry-manifest.json',
            *(self.docs / 'registry').iterdir(),
        ]
        old_ts = 1_700_000_000
        for path in tracked:
            os.utime(path, (old_ts, old_ts))
        self.build(data)
        for path in tracked:
            self.assertEqual(int(path.stat().st_mtime), old_ts)


if __name__ == '__main__':
    unittest.main()
