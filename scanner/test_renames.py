"""Issue #17 regressions: a GitHub rename must not become a dead card URL.

The account behind dsh-archived-chats was renamed Ultronen -> Ultroncn; the
pipeline keyed everything on full_name, so the old card path was swept away
and https://unstone.github.io/dsh-xray/p/Ultronen__dsh-archived-chats.html
started returning 404. These tests pin the alias machinery that keeps such
paths alive.
"""
import json
import pathlib
import re
import tempfile
import unittest
from unittest.mock import patch

import aliases
import discover
import render_pages


def catalog(*specs):
    """Entries as discover.py writes them: (node_id, full_name) pairs."""
    return [{'node_id': n, 'full_name': f} for n, f in specs]


def full_catalog_entry(node_id, full_name, stars=1):
    return {'node_id': node_id, 'full_name': full_name, 'stars': stars,
            'description': 'd', 'size_kb': 1, 'pushed_at': '2026-10-01T00:00:00Z',
            'default_branch': 'main'}


def api_repo(node_id, full_name, stars=1, topics=('dsh-plugin',)):
    return {'node_id': node_id, 'full_name': full_name, 'stargazers_count': stars,
            'description': 'd', 'size': 1, 'pushed_at': '2026-10-01T00:00:00Z',
            'default_branch': 'main', 'topics': list(topics)}


class AliasMapTests(unittest.TestCase):
    def test_rename_detected_by_node_id(self):
        previous = catalog(('R_1', 'Old/repo'))
        current = catalog(('R_1', 'New/repo'), ('R_2', 'Old/other'))
        self.assertEqual(aliases.update(current, previous, {}),
                         {'Old__repo': 'New__repo'})

    def test_recreated_under_same_name_is_not_an_alias(self):
        # A deleted-and-recreated repo mints a new node id; the old card is
        # genuinely gone and must be swept, not redirected.
        previous = catalog(('R_1', 'Old/repo'))
        current = catalog(('R_2', 'Old/repo'))
        self.assertEqual(aliases.update(current, previous, {}), {})

    def test_renamed_again_chains_transitively(self):
        # A->B recorded earlier, now B moved to C: resolve() walks A to C.
        previous = catalog(('R_1', 'B/repo'))
        current = catalog(('R_1', 'C/repo'))
        result = aliases.update(current, previous, {'A__repo': 'B__repo'})
        self.assertEqual(result, {'A__repo': 'B__repo', 'B__repo': 'C__repo'})
        self.assertEqual(aliases.resolve(result, 'A__repo'), 'C__repo')

    def test_pathological_cycle_does_not_loop(self):
        self.assertEqual(aliases.resolve({'A__x': 'B__x', 'B__x': 'A__x'}, 'A__x'), 'A__x')

    def test_repository_can_move_back_to_its_old_name(self):
        previous = catalog(('R_1', 'B/repo'))
        current = catalog(('R_1', 'A/repo'))
        self.assertEqual(aliases.update(current, previous, {'A__repo': 'B__repo'}),
                         {'B__repo': 'A__repo'})

    def test_retired_quotemem_path_does_not_get_a_redirect(self):
        previous = catalog(('R_1', 'edsml-jz2321/QuoteMem'))
        current = catalog(('R_1', 'QuoteMem/QuoteMem'))
        self.assertEqual(aliases.update(current, previous, {}), {})

    def test_detect_ignores_entries_without_node_id(self):
        # Catalogs written before node_id was recorded cannot prove a rename.
        previous = [{'full_name': 'Old/repo'}]
        current = catalog(('R_1', 'New/repo'))
        self.assertEqual(list(aliases.detect(current, previous)), [])


class AliasPageTests(unittest.TestCase):
    def setUp(self):
        intermediate = pathlib.Path(__file__).resolve().parent.parent / 'tmp'
        intermediate.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=intermediate)
        self.out = pathlib.Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def kept(self, *slugs):
        for slug in slugs:
            (self.out / f'{slug}.html').write_text('card')
        return {f'{slug}.html' for slug in slugs}

    def test_rename_leaves_a_redirect_stub(self):
        keep = self.kept('New__repo')
        (self.out / 'Old__repo.html').write_text('stale card')
        written = render_pages.write_alias_pages({'Old__repo': 'New__repo'}, keep, self.out)
        self.assertEqual(written, ['Old__repo'])
        stub = (self.out / 'Old__repo.html').read_text()
        self.assertIn('<link rel="canonical" href="https://unstone.github.io/dsh-xray/p/New__repo.html">', stub)
        self.assertIn('<meta http-equiv="refresh" content="0; url=https://unstone.github.io/dsh-xray/p/New__repo.html">', stub)
        self.assertIn('location.replace', stub)

    def test_backfilled_alias_repairs_an_already_deleted_path(self):
        keep = self.kept('New__repo')  # Old__repo.html no longer exists on disk
        written = render_pages.write_alias_pages({'Old__repo': 'New__repo'}, keep, self.out)
        self.assertEqual(written, ['Old__repo'])
        self.assertIn('canonical', (self.out / 'Old__repo.html').read_text())

    def test_chain_and_missing_target_are_handled(self):
        keep = self.kept('C__repo')
        written = render_pages.write_alias_pages(
            {'A__repo': 'B__repo', 'B__repo': 'C__repo', 'D__repo': 'Gone__repo'}, keep, self.out)
        self.assertEqual(sorted(written), ['A__repo', 'B__repo'])
        self.assertFalse((self.out / 'D__repo.html').exists())

    def test_reused_name_keeps_its_live_card(self):
        # GitHub frees the old name, and an unrelated repository can claim it;
        # that live card must win over the historical alias.
        keep = self.kept('New__repo', 'Old__repo')
        (self.out / 'Old__repo.html').write_text('card for the unrelated new repo')
        written = render_pages.write_alias_pages({'Old__repo': 'New__repo'}, keep, self.out)
        self.assertEqual(written, [])
        self.assertEqual((self.out / 'Old__repo.html').read_text(),
                         'card for the unrelated new repo')

    def test_sweep_removes_stale_but_spares_aliases(self):
        keep = self.kept('New__repo')
        (self.out / 'Old__repo.html').write_text('stale card')
        (self.out / 'Gone__repo.html').write_text('left the topic')
        (self.out / 'Gone__redirect.html').write_text('redirect to a removed card')
        removed = render_pages.sweep_stale(keep, {'Old__repo': 'New__repo',
                                                 'Gone__redirect': 'Gone__repo'}, self.out)
        self.assertEqual(sorted(removed), ['Gone__redirect.html', 'Gone__repo.html'])
        self.assertEqual((self.out / 'Old__repo.html').read_text(), 'stale card')

    def test_feed_compares_renamed_card_with_its_previous_capabilities(self):
        old = {'repo': 'Old/repo', 'level': 1, 'stars': 2, 'flags': []}
        new = dict(old, repo='New/repo', level=2)
        self.assertEqual(render_pages.diff_against([new], [old], {'Old__repo': 'New__repo'}),
                         ([], [(new, 1)]))


class DiscoveryRenameIntegrationTests(unittest.TestCase):
    def setUp(self):
        discover.reset_client()
        intermediate = pathlib.Path(__file__).resolve().parent.parent / 'tmp'
        intermediate.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=intermediate)
        self.root = pathlib.Path(self.temp.name)
        self.catalog = self.root / 'repos.json'
        self.aliases_file = self.root / 'aliases.json'
        self.patches = [
            patch.object(discover, 'OUT', self.catalog),
            patch.object(discover, 'ALIASES', self.aliases_file),
            patch.object(aliases, 'ALIASES', self.aliases_file),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        discover.reset_client()
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def test_all_mode_catches_quiet_renames_across_stale_search_omitted_and_legacy(self):
        previous = [
            full_catalog_entry('R_STALE', 'Old/stale-in-search', stars=10),
            full_catalog_entry('R_QUIET', 'Old/quiet-missing', stars=8),
            full_catalog_entry(None, 'Legacy/stale-in-search', stars=6),
            full_catalog_entry(None, 'Legacy/omitted', stars=4),
        ]
        self.catalog.write_text(json.dumps(previous))

        def fake_query(q, page=1):
            if 'stars:10..19' in q:
                # Search index still serves the old name for R_STALE.
                return {'total_count': 1, 'items': [api_repo('R_STALE', 'Old/stale-in-search', stars=10)]}
            if 'stars:6..9' in q:
                # Search returns legacy repo under old name, now carrying node_id R_LEG1;
                # R_QUIET and Legacy/omitted are completely absent from search.
                return {'total_count': 1, 'items': [api_repo('R_LEG1', 'Legacy/stale-in-search', stars=6)]}
            return {'total_count': 0, 'items': []}

        def fake_gql(query_str, variables=None):
            data = {}
            id_lookup = {
                'R_STALE': {'id': 'R_STALE', 'nameWithOwner': 'New/stale-in-search'},
                'R_QUIET': {'id': 'R_QUIET', 'nameWithOwner': 'New/quiet-missing'},
                'R_LEG1': {'id': 'R_LEG1', 'nameWithOwner': 'New/legacy-stale'},
            }
            for var_name, ids in (variables or {}).items():
                alias = 'b' + var_name[len('ids'):]
                data[alias] = [id_lookup.get(nid) for nid in ids]
            if 'Legacy' in query_str and 'omitted' in query_str:
                # Find the rN alias used for Legacy/omitted.
                for alias in re.findall(r'\b(r\d+):', query_str):
                    data[alias] = {'id': 'R_LEG2', 'nameWithOwner': 'New/legacy-omitted'}
            return {'data': data}, 0, ''

        rest_repos = {
            'repos/New/stale-in-search': api_repo('R_STALE', 'New/stale-in-search', stars=10),
            'repos/New/quiet-missing': api_repo('R_QUIET', 'New/quiet-missing', stars=8),
            'repos/New/legacy-stale': api_repo('R_LEG1', 'New/legacy-stale', stars=6),
            'repos/New/legacy-omitted': api_repo('R_LEG2', 'New/legacy-omitted', stars=4),
        }

        with patch.object(discover, 'query', fake_query), \
                patch.object(discover, '_execute_graphql_lookup', fake_gql), \
                patch.object(discover, 'gh_json', side_effect=lambda p, **kw: rest_repos[p]):
            discover.main(mode='all')

        result = json.loads(self.catalog.read_text())
        self.assertEqual([r['full_name'] for r in result], [
            'New/stale-in-search',
            'New/quiet-missing',
            'New/legacy-stale',
            'New/legacy-omitted',
        ])
        self.assertEqual(json.loads(self.aliases_file.read_text()), {
            'Legacy__omitted': 'New__legacy-omitted',
            'Legacy__stale-in-search': 'New__legacy-stale',
            'Old__quiet-missing': 'New__quiet-missing',
            'Old__stale-in-search': 'New__stale-in-search',
        })

    def test_renames_mode_records_aliases_across_concurrent_multi_batch_lookup(self):
        previous = [full_catalog_entry(f'R_{i}', f'org/repo{i}', stars=i) for i in range(250)]
        self.catalog.write_text(json.dumps(previous))

        def fake_gql(query_str, variables=None):
            data = {}
            for var_name, ids in (variables or {}).items():
                alias = 'b' + var_name[len('ids'):]
                nodes = []
                for nid in ids:
                    if nid == 'R_5':
                        nodes.append({'id': 'R_5', 'nameWithOwner': 'moved/repo5'})
                    elif nid == 'R_240':
                        nodes.append({'id': 'R_240', 'nameWithOwner': 'moved/repo240'})
                    else:
                        idx = nid.split('_')[1]
                        nodes.append({'id': nid, 'nameWithOwner': f'org/repo{idx}'})
                data[alias] = nodes
            return {'data': data}, 0, ''

        rest_repos = {
            'repos/moved/repo5': api_repo('R_5', 'moved/repo5', stars=5),
            'repos/moved/repo240': api_repo('R_240', 'moved/repo240', stars=240),
        }

        with patch.object(discover, '_execute_graphql_lookup', fake_gql), \
                patch.object(discover, 'gh_json', side_effect=lambda p, **kw: rest_repos[p]):
            discover.main(mode='renames')

        result = json.loads(self.catalog.read_text())
        names = {r['full_name'] for r in result}
        self.assertEqual(len(result), 250)
        self.assertIn('moved/repo5', names)
        self.assertIn('moved/repo240', names)
        self.assertNotIn('org/repo5', names)
        self.assertNotIn('org/repo240', names)
        self.assertEqual(json.loads(self.aliases_file.read_text()), {
            'org__repo5': 'moved__repo5',
            'org__repo240': 'moved__repo240',
        })

    def test_renames_mode_concurrent_apply_moves_handles_ties_departures_and_reclaimed_names(self):
        previous = [
            full_catalog_entry('R_1', 'org/a', stars=5),
            full_catalog_entry('R_2', 'org/b', stars=5),
            full_catalog_entry('R_3', 'org/departed', stars=9),
            full_catalog_entry('R_4', 'org/reclaimed-old', stars=4),
            # Unrelated repo now owns org/reclaimed-old with a different node_id R_NEW.
            full_catalog_entry('R_NEW', 'org/reclaimed-old', stars=12),
        ]
        self.catalog.write_text(json.dumps(previous))

        def fake_gql(query_str, variables=None):
            id_map = {
                'R_1': {'id': 'R_1', 'nameWithOwner': 'new/z-moved'},
                'R_2': {'id': 'R_2', 'nameWithOwner': 'new/a-moved'},
                'R_3': {'id': 'R_3', 'nameWithOwner': 'new/departed'},
                'R_4': {'id': 'R_4', 'nameWithOwner': 'new/reclaimed-moved'},
                'R_NEW': {'id': 'R_NEW', 'nameWithOwner': 'org/reclaimed-old'},
            }
            data = {}
            for var_name, ids in (variables or {}).items():
                alias = 'b' + var_name[len('ids'):]
                data[alias] = [id_map[nid] for nid in ids]
            return {'data': data}, 0, ''

        rest_repos = {
            'repos/new/z-moved': api_repo('R_1', 'new/z-moved', stars=5),
            'repos/new/a-moved': api_repo('R_2', 'new/a-moved', stars=5),
            'repos/new/departed': api_repo('R_3', 'new/departed', stars=9, topics=()),
            'repos/new/reclaimed-moved': api_repo('R_4', 'new/reclaimed-moved', stars=4),
        }

        with patch.object(discover, '_execute_graphql_lookup', fake_gql), \
                patch.object(discover, 'gh_json', side_effect=lambda p, **kw: rest_repos[p]):
            discover.main(mode='renames')

        result = json.loads(self.catalog.read_text())
        # Deterministic (-stars, full_name) sort; reclaimed live repo kept; departed repo removed.
        self.assertEqual([r['full_name'] for r in result], [
            'org/reclaimed-old',
            'new/a-moved',
            'new/z-moved',
            'new/reclaimed-moved',
        ])
        self.assertEqual(json.loads(self.aliases_file.read_text()), {
            'org__a': 'new__z-moved',
            'org__b': 'new__a-moved',
            'org__reclaimed-old': 'new__reclaimed-moved',
        })


if __name__ == '__main__':
    unittest.main()
