"""Discovery regressions and optimization tests: catalog merging, page-1 reuse,
walk completeness, persistent HTTPS rate-limit handling, hybrid GraphQL/REST
search fallback, and concurrent bulk canonical-name verification.
"""
import datetime
import http.client
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import aliases
import discover


def api_repo(node_id, full_name, stars=1, pushed='2026-11-08T00:00:00Z',
             fork=False, archived=False, default_branch='main', size=1):
    """A GitHub REST search API item, as consumed by discover.fetch_all."""
    return {'node_id': node_id, 'full_name': full_name, 'stargazers_count': stars,
            'description': 'd', 'size': size, 'pushed_at': pushed,
            'default_branch': default_branch, 'fork': fork, 'archived': archived}


def gql_repo(node_id, full_name, stars=1, pushed='2026-11-08T00:00:00Z',
             fork=False, archived=False, default_branch='main', size=1):
    """A GitHub GraphQL search Repository node."""
    return {'id': node_id, 'nameWithOwner': full_name, 'stargazerCount': stars,
            'description': 'd', 'diskUsage': size, 'pushedAt': pushed,
            'isFork': fork, 'isArchived': archived,
            'defaultBranchRef': {'name': default_branch} if default_branch else None}


def catalog_repo(node_id, full_name, stars=1, pushed='2026-11-08T00:00:00Z'):
    """A catalog entry, as discover.fetch_all emits and discover.merge consumes."""
    return {'node_id': node_id, 'full_name': full_name, 'stars': stars,
            'description': 'd', 'size_kb': 1, 'pushed_at': pushed,
            'default_branch': 'main'}


class FakeClock:
    def __init__(self, wall=1_700_000_000.0, mono=100.0):
        self.wall = wall
        self.mono = mono
        self.sleeps = []
        self._lock = threading.Lock()

    def time(self):
        with self._lock:
            return self.wall

    def monotonic(self):
        with self._lock:
            return self.mono

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
            self.wall += seconds
            self.mono += seconds


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None, will_close=False):
        self.status = status
        if isinstance(payload, (dict, list)):
            self._body = json.dumps(payload).encode('utf-8')
        elif isinstance(payload, str):
            self._body = payload.encode('utf-8')
        else:
            self._body = payload or b''
        self._headers = list((headers or {}).items())
        self.will_close = will_close

    def read(self):
        return self._body

    def getheaders(self):
        return self._headers


class FakeConnection:
    def __init__(self, handler, log):
        self._handler = handler
        self._log = log
        self._next = None
        self.closed = False
        self.request_count = 0

    def request(self, method, url, body=None, headers=None):
        self.request_count += 1
        entry = (method, url, body, dict(headers or {}))
        self._log.append(entry)
        self._next = self._handler(method, url, body, headers or {})
        if isinstance(self._next, Exception):
            err = self._next
            self._next = None
            raise err

    def getresponse(self):
        resp = self._next
        self._next = None
        if isinstance(resp, Exception):
            raise resp
        return resp

    def close(self):
        self.closed = True


class MergeTests(unittest.TestCase):
    def test_update_lands_on_the_existing_entry(self):
        catalog = [dict(node_id='R_1', full_name='Old/repo', stars=1,
                        pushed_at='2026-01-01T00:00:00Z')]
        updates = [catalog_repo('R_1', 'Old/repo', stars=5)]
        merged = discover.merge(catalog, updates)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['stars'], 5)
        self.assertEqual(merged[0]['pushed_at'], '2026-11-08T00:00:00Z')

    def test_rename_reuses_the_old_entry(self):
        # The search result carries the new name; the node id carries the identity.
        catalog = [dict(node_id='R_1', full_name='Old/repo', stars=1, pushed_at='x')]
        updates = [catalog_repo('R_1', 'Renamed/repo', stars=2)]
        merged = discover.merge(catalog, updates)
        self.assertEqual([r['full_name'] for r in merged], ['Renamed/repo'])

    def test_new_repos_are_appended(self):
        catalog = [dict(node_id='R_1', full_name='Old/repo', stars=1, pushed_at='x')]
        updates = [catalog_repo('R_2', 'New/repo', stars=9)]
        merged = discover.merge(catalog, updates)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]['full_name'], 'New/repo')  # sorted by stars

    def test_legacy_entry_without_node_id_is_matched_by_name(self):
        # Catalogs written before node ids were recorded must not be duplicated.
        catalog = [dict(full_name='Old/repo', stars=1, pushed_at='x')]
        updates = [catalog_repo('R_1', 'Old/repo', stars=4)]
        merged = discover.merge(catalog, updates)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['node_id'], 'R_1')

    def test_sort_is_by_stars_descending(self):
        merged = discover.merge([], [catalog_repo(f'R_{i}', f'o/r{i}', stars=s)
                                     for i, s in enumerate([3, 9, 1])])
        self.assertEqual([r['stars'] for r in merged], [9, 3, 1])


class WalkAndPageReuseTests(unittest.TestCase):
    def test_delta_windows_query_pushed_dates_and_reuse_page_one(self):
        queries = []

        def fake_query(q, page=1):
            queries.append((q, page))
            if page == 1:
                return {'total_count': 2, 'items': [
                    api_repo('R_1', 'o/a'), api_repo('R_2', 'o/b')]}
            return {'total_count': 2, 'items': []}

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.walk('topic:dsh-plugin', '2026-11-06', '2026-11-08',
                          seen, out, field='pushed')
        # Page 1 probe is reused directly by fetch_all: only 1 query, not 2.
        self.assertEqual(len(queries), 1)
        self.assertTrue(all('pushed:2026-11-06..2026-11-08' in q for q, _ in queries))
        self.assertEqual([r['full_name'] for r in out], ['o/a', 'o/b'])

    def test_fetch_all_reuses_first_page_across_multiple_pages(self):
        calls = []
        page1_items = [api_repo(f'R_{i}', f'o/r{i}') for i in range(100)]
        page2_items = [api_repo(f'R_{i}', f'o/r{i}') for i in range(100, 145)]

        def fake_query(q, page=1):
            calls.append((q, page))
            if page == 1:
                return {'total_count': 145, 'items': page1_items}
            if page == 2:
                return {'total_count': 145, 'items': page2_items}
            raise AssertionError(f'unexpected page {page}')

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.walk('topic:dsh-plugin', '2026-11-06', '2026-11-08',
                          seen, out, field='pushed')
        self.assertEqual([p for _, p in calls], [1, 2])
        self.assertEqual(len(out), 145)

    def test_fetch_all_stops_at_exact_100_without_empty_page_2(self):
        calls = []

        def fake_query(q, page=1):
            calls.append(page)
            if page == 1:
                return {'total_count': 100, 'incomplete_results': False,
                        'items': [api_repo(f'R_{i}', f'o/r{i}') for i in range(100)]}
            raise AssertionError('should not fetch empty page 2')

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.fetch_all('topic:dsh-plugin', seen, out)
        self.assertEqual(calls, [1])
        self.assertEqual(len(out), 100)

    def test_walk_propagates_pushed_field_on_recursive_splits(self):
        queries = []

        def fake_query(q, page=1):
            queries.append(q)
            if 'pushed:2026-11-06..2026-11-08' in q:
                return {'total_count': 1500, 'items': []}
            if 'pushed:2026-11-06..2026-11-07' in q:
                return {'total_count': 1, 'items': [api_repo('R_1', 'o/a')]}
            if 'pushed:2026-11-08..2026-11-08' in q:
                return {'total_count': 1, 'items': [api_repo('R_2', 'o/b')]}
            raise AssertionError(f'unexpected query: {q}')

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.walk('topic:dsh-plugin', datetime.date(2026, 11, 6),
                          datetime.date(2026, 11, 8), seen, out, field='pushed')
        self.assertTrue(all('pushed:' in q and 'created:' not in q for q in queries))
        self.assertEqual([r['full_name'] for r in out], ['o/a', 'o/b'])

    def test_walk_splits_overflowing_single_day_into_utc_timestamps(self):
        queries = []

        def fake_query(q, page=1):
            queries.append(q)
            if 'created:2026-03-01..2026-03-01' in q:
                return {'total_count': 1500, 'items': []}
            if 'created:2026-03-01T00:00:00Z..2026-03-01T11:59:59Z' in q:
                return {'total_count': 1, 'items': [api_repo('R_1', 'o/am')]}
            if 'created:2026-03-01T12:00:00Z..2026-03-01T23:59:59Z' in q:
                return {'total_count': 1, 'items': [api_repo('R_2', 'o/pm')]}
            raise AssertionError(f'unexpected query: {q}')

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.walk('topic:dsh-plugin', datetime.date(2026, 3, 1),
                          datetime.date(2026, 3, 1), seen, out)
        self.assertEqual(len(queries), 3)
        self.assertEqual([r['full_name'] for r in out], ['o/am', 'o/pm'])

    def test_star_buckets_partition_all_non_negative_integers(self):
        def matches(bucket, value):
            if bucket.startswith('>='):
                return value >= int(bucket[2:])
            if '..' in bucket:
                lo, hi = (int(x) for x in bucket.split('..'))
                return lo <= value <= hi
            return value == int(bucket)

        for stars in range(0, 500):
            hits = [b for b in discover.STAR_BUCKETS if matches(b, stars)]
            self.assertEqual(len(hits), 1, f'stars={stars} matched {hits}')

    def test_recent_pivot_clears_early_epoch_in_one_probe_and_keeps_2019_repo(self):
        queries = []
        today = datetime.date(2026, 12, 28)
        pivot = today - datetime.timedelta(days=discover.RECENT_WINDOW_DAYS)
        pre_end = pivot - datetime.timedelta(days=1)

        def fake_query(q, page=1):
            queries.append(q)
            if f'created:{discover.EPOCH}..{pre_end}' in q:
                # 1 single probe covers 2008..2025-12-27 and returns the 2019 repo!
                return {'total_count': 1, 'items': [api_repo('R_2019', 'old/from-2019', stars=5)]}
            if f'created:{pivot}..{today}' in q:
                return {'total_count': 1500, 'items': []}
            if f'created:{pivot}..' in q:
                return {'total_count': 1, 'items': [api_repo('R_2026A', 'new/first-half', stars=1)]}
            if f'..{today}' in q:
                return {'total_count': 1, 'items': [api_repo('R_2026B', 'new/second-half', stars=1)]}
            raise AssertionError(f'unexpected query: {q}')

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.walk('topic:dsh-plugin stars:0', discover.EPOCH, today,
                          seen, out, known_over_cap=True)

        # Only 1 pre-pivot probe (no 2008..2017 / 2017..2022 / 2022..2024 empty bisections).
        pre_queries = [q for q in queries if str(discover.EPOCH) in q]
        self.assertEqual(pre_queries, [f'topic:dsh-plugin stars:0 created:{discover.EPOCH}..{pre_end}'])
        self.assertEqual({r['full_name'] for r in out},
                         {'old/from-2019', 'new/first-half', 'new/second-half'})

    def test_recent_pivot_falls_back_to_midpoint_halving_if_pre_pivot_exceeds_cap(self):
        today = datetime.date(2026, 12, 28)
        pivot = today - datetime.timedelta(days=discover.RECENT_WINDOW_DAYS)
        pre_end = pivot - datetime.timedelta(days=1)
        pre_mid = discover.EPOCH + datetime.timedelta(days=(pre_end - discover.EPOCH).days // 2)
        queries = []

        def fake_query(q, page=1):
            queries.append(q)
            if f'created:{discover.EPOCH}..{pre_end}' in q:
                return {'total_count': 1500, 'items': []}
            if f'created:{discover.EPOCH}..{pre_mid}' in q:
                return {'total_count': 1, 'items': [api_repo('R_2012', 'old/from-2012')]}
            if f'created:{pre_mid + datetime.timedelta(days=1)}..{pre_end}' in q:
                return {'total_count': 1, 'items': [api_repo('R_2023', 'old/from-2023')]}
            if f'created:{pivot}..{today}' in q:
                return {'total_count': 1, 'items': [api_repo('R_2026', 'new/from-2026')]}
            raise AssertionError(f'unexpected query: {q}')

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover.walk('topic:dsh-plugin stars:0', discover.EPOCH, today,
                          seen, out, known_over_cap=True)

        self.assertEqual({r['full_name'] for r in out},
                         {'old/from-2012', 'old/from-2023', 'new/from-2026'})
        self.assertEqual(len(queries), 4)

    def test_concurrent_subwindow_splitting_and_thread_safe_dedup(self):
        today = datetime.date(2026, 12, 28)
        lock = threading.Lock()
        active = {'now': 0, 'peak': 0, 'leaf_arrived': 0}
        barrier = threading.Barrier(3, timeout=3)

        def fake_query(q, page=1):
            if 'stars:0' not in q:
                return {'total_count': 0, 'items': []}
            if 'created:' not in q:
                return {'total_count': 5000, 'items': []}
            rng = q.split('created:', 1)[1]
            lo_s, hi_s = rng.split('..')
            lo_d = datetime.date.fromisoformat(lo_s)
            hi_d = datetime.date.fromisoformat(hi_s)
            # Force multi-level splitting inside stars:0 recent year so >=4 leaves run in parallel.
            if lo_d == discover.EPOCH:
                return {'total_count': 1, 'items': [api_repo('R_OLD', 'o/old-2019', stars=0)]}
            if (hi_d - lo_d).days > 100:
                return {'total_count': 2000, 'items': []}
            with lock:
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
                active['leaf_arrived'] += 1
                should_sync = active['leaf_arrived'] <= 3
            try:
                if should_sync:
                    barrier.wait()
                # Emit one unique repo per leaf PLUS a shared duplicate across all leaves.
                return {'total_count': 2, 'items': [
                    api_repo(f'R_{lo_s}', f'o/leaf-{lo_s}', stars=0),
                    api_repo('R_DUP', 'o/shared-dup', stars=0),
                ]}
            finally:
                with lock:
                    active['now'] -= 1

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover._discover_buckets('topic:dsh-plugin archived:false', today, seen, out, workers=4)

        # Single bucket stars:0 fanned out its own sub-windows across >=3 concurrent workers!
        self.assertGreaterEqual(active['peak'], 3)
        names = [r['full_name'] for r in out]
        self.assertEqual(len(names), len(set(names)))  # zero duplicates
        self.assertIn('o/old-2019', seen)
        self.assertIn('o/shared-dup', seen)
        self.assertGreaterEqual(len(out), 6)

    def test_concurrent_search_queue_propagates_worker_error(self):
        def fake_query(q, page=1):
            if 'stars:0' in q:
                raise RuntimeError('boom')
            return {'total_count': 0, 'items': []}

        with patch.object(discover, 'query', fake_query):
            with self.assertRaisesRegex(RuntimeError, 'boom'):
                discover._discover_buckets('topic:dsh-plugin', datetime.date(2026, 12, 28),
                                           set(), [], workers=4)

    def test_discover_delta_fans_out_per_day_windows_concurrently_and_deduplicates(self):
        today = datetime.date(2026, 12, 31)
        start = today - datetime.timedelta(days=2)
        lock = threading.Lock()
        active = {'now': 0, 'peak': 0, 'initial_arrived': 0}
        barrier = threading.Barrier(3, timeout=3)
        queries = []

        def fake_query(q, page=1):
            with lock:
                queries.append(q)
                is_initial = q in (
                    'topic:dsh-plugin archived:false pushed:2026-12-29..2026-12-29',
                    'topic:dsh-plugin archived:false pushed:2026-12-30..2026-12-30',
                    'topic:dsh-plugin archived:false pushed:2026-12-31..2026-12-31',
                )
                if is_initial:
                    active['now'] += 1
                    active['peak'] = max(active['peak'], active['now'])
                    active['initial_arrived'] += 1
                    should_sync = active['initial_arrived'] <= 3
                else:
                    should_sync = False
            try:
                if should_sync:
                    barrier.wait()
                if q == 'topic:dsh-plugin archived:false pushed:2026-12-29..2026-12-29':
                    return {'total_count': 2, 'items': [
                        api_repo('R_29', 'o/day-29'),
                        api_repo('R_DUP', 'o/shared-dup'),
                    ]}
                if q == 'topic:dsh-plugin archived:false pushed:2026-12-30..2026-12-30':
                    return {'total_count': 1500, 'items': []}
                if q == 'topic:dsh-plugin archived:false pushed:2026-12-30T00:00:00Z..2026-12-30T11:59:59Z':
                    return {'total_count': 2, 'items': [
                        api_repo('R_30A', 'o/day-30-am'),
                        api_repo('R_DUP', 'o/shared-dup'),
                    ]}
                if q == 'topic:dsh-plugin archived:false pushed:2026-12-30T12:00:00Z..2026-12-30T23:59:59Z':
                    return {'total_count': 1, 'items': [
                        api_repo('R_30B', 'o/day-30-pm'),
                    ]}
                if q == 'topic:dsh-plugin archived:false pushed:2026-12-31..2026-12-31':
                    return {'total_count': 2, 'items': [
                        api_repo('R_31', 'o/day-31'),
                        api_repo('R_DUP', 'o/shared-dup'),
                    ]}
                raise AssertionError(f'unexpected query: {q}')
            finally:
                if is_initial:
                    with lock:
                        active['now'] -= 1

        with patch.object(discover, 'query', fake_query):
            seen, out = set(), []
            discover._discover_delta(
                'topic:dsh-plugin archived:false', start, today, seen, out, workers=4)

        self.assertGreaterEqual(active['peak'], 3)
        self.assertTrue(all('pushed:' in q for q in queries))
        names = [r['full_name'] for r in out]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(
            set(names),
            {'o/day-29', 'o/day-30-am', 'o/day-30-pm', 'o/day-31', 'o/shared-dup'},
        )


class CanonicalNameTests(unittest.TestCase):
    def setUp(self):
        discover.reset_client()

    def tearDown(self):
        discover.reset_client()

    def test_lookup_accepts_partial_not_found_and_checks_canonical_identity(self):
        repos = [
            catalog_repo('R_1', 'Old/repo'),
            catalog_repo('R_GONE', 'Deleted/with-id'),
            catalog_repo('R_PRIV', 'Private/with-id'),
            catalog_repo(None, 'Gone/repo'),
            catalog_repo(None, 'Legacy/repo'),
        ]
        response = {
            'data': {
                'b0': [{'id': 'R_1', 'nameWithOwner': 'New/repo'}, None, None],
                'r3': None,
                'r4': {'id': 'R_2', 'nameWithOwner': 'New/legacy'},
            },
            'errors': [
                {'type': 'NOT_FOUND', 'path': ['b0', 1]},
                {'type': 'NOT_FOUND', 'path': ['r3']},
            ],
        }
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(discover.subprocess, 'run') as run:
            run.return_value.stdout = json.dumps(response)
            run.return_value.stderr = ''
            run.return_value.returncode = 1
            result = discover.canonical_names(repos)
        self.assertEqual(result, [('Old/repo', 'New/repo', 'R_1'),
                                  ('Legacy/repo', 'New/legacy', 'R_2')])
        sent = json.loads(run.call_args.kwargs['input'])
        self.assertIn('nodes(ids: $ids0)', sent['query'])
        self.assertEqual(sent['variables'], {'ids0': ['R_1', 'R_GONE', 'R_PRIV']})
        self.assertIn('followRenames: true', sent['query'])

    def test_lookup_splits_over_100_node_ids_across_multiple_aliases(self):
        repos = [catalog_repo(f'R_{i}', f'o/r{i}') for i in range(150)]
        b0 = [{'id': f'R_{i}', 'nameWithOwner': f'o/r{i}'} for i in range(100)]
        b1 = [{'id': f'R_{i}', 'nameWithOwner': f'o/r{i}'} for i in range(100, 150)]
        b1[25] = {'id': 'R_125', 'nameWithOwner': 'moved/r125'}
        captured = {}

        def handler(method, url, body, headers):
            captured.update(json.loads(body.decode('utf-8')))
            return FakeResponse(200, {'data': {'b0': b0, 'b1': b1}})

        log = []
        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log))
        discover.reset_client(client)
        result = discover.canonical_names(repos)
        self.assertEqual(result, [('o/r125', 'moved/r125', 'R_125')])
        self.assertEqual(len(captured['variables']['ids0']), 100)
        self.assertEqual(len(captured['variables']['ids1']), 50)
        self.assertEqual(len(log), 1)

    def test_lookup_fails_on_non_missing_api_error(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(discover.subprocess, 'run') as run:
            run.return_value.stdout = json.dumps({'data': {'r0': None},
                                                  'errors': [{'type': 'FORBIDDEN', 'path': ['r0']}]})
            run.return_value.stderr = ''
            run.return_value.returncode = 1
            with self.assertRaisesRegex(RuntimeError, 'FORBIDDEN'):
                discover.canonical_names([catalog_repo(None, 'Old/repo')])

    def test_lookup_fails_on_non_repository_or_mismatched_node_id(self):
        for bad_node in ({}, {'id': 'R_WRONG', 'nameWithOwner': 'o/r'}):
            with patch.dict(os.environ, {}, clear=True), \
                    patch.object(discover.subprocess, 'run') as run:
                run.return_value.stdout = json.dumps({'data': {'b0': [bad_node]}})
                run.return_value.stderr = ''
                run.return_value.returncode = 0
                with self.assertRaisesRegex(RuntimeError, 'unexpected identity'):
                    discover.canonical_names([catalog_repo('R_1', 'o/r')])

    def test_refresh_deduplicates_legacy_and_current_entries(self):
        previous = [catalog_repo(None, 'Old/repo'), catalog_repo('R_1', 'New/repo')]
        current = [catalog_repo('R_1', 'New/repo'), catalog_repo(None, 'Old/repo')]
        with patch.object(discover, 'canonical_names', return_value=[('Old/repo', 'New/repo', 'R_1')]), \
                patch.object(discover, 'gh_json') as gh:
            gh.return_value = api_repo('R_1', 'New/repo', stars=5) | {'topics': ['dsh-plugin']}
            refreshed, moves = discover.refresh_names(previous, current)
        self.assertEqual(refreshed, [catalog_repo('R_1', 'New/repo', stars=5)])
        self.assertEqual(moves, [('Old/repo', 'New/repo')])

    def test_refresh_enriches_legacy_candidates_without_mutating_previous(self):
        previous = [catalog_repo(None, 'Old/repo')]
        current = [catalog_repo('R_1', 'Old/repo')]  # search still has stale name, but carries node_id
        seen_batches = []

        def fake_canonical(batch):
            seen_batches.append(batch)
            return [('Old/repo', 'New/repo', 'R_1')]

        with patch.object(discover, 'canonical_names', fake_canonical), \
                patch.object(discover, 'gh_json',
                             return_value=api_repo('R_1', 'New/repo') | {'topics': ['dsh-plugin']}):
            refreshed, moves = discover.refresh_names(previous, current)
        self.assertEqual(seen_batches[0][0]['node_id'], 'R_1')
        self.assertIsNone(previous[0]['node_id'])  # untouched
        self.assertEqual(refreshed, [catalog_repo('R_1', 'New/repo')])
        self.assertEqual(moves, [('Old/repo', 'New/repo')])

    def test_full_refresh_keeps_a_quiet_rename_missing_from_search(self):
        previous = [catalog_repo('R_1', 'Old/repo')]
        with patch.object(discover, 'canonical_names', return_value=[('Old/repo', 'New/repo', 'R_1')]), \
                patch.object(discover, 'gh_json') as gh:
            gh.return_value = api_repo('R_1', 'New/repo') | {'topics': ['dsh-plugin']}
            refreshed, moves = discover.refresh_names(previous, [])
        self.assertEqual(refreshed, [catalog_repo('R_1', 'New/repo')])
        self.assertEqual(moves, [('Old/repo', 'New/repo')])

    def test_rename_that_left_the_topic_removes_only_the_stale_name(self):
        unrelated = catalog_repo('R_2', 'Other/retained')
        current = [catalog_repo('R_1', 'Old/repo'), unrelated]
        with patch.object(discover, 'gh_json', return_value=api_repo('R_1', 'New/repo') | {'topics': []}):
            refreshed, moves = discover.apply_moves(current, [('Old/repo', 'New/repo', 'R_1')])
        self.assertEqual(refreshed, [unrelated])
        self.assertEqual(moves, [])

    def test_concurrent_refresh_names_batches_and_preserves_deterministic_moves(self):
        # 450 repos with node_ids (3 batches of 200/200/50) + 120 legacy (2 batches of 100/20)
        candidates = ([catalog_repo(f'R_{i}', f'o/r{i}', stars=i) for i in range(450)]
                      + [catalog_repo(None, f'legacy/r{i}', stars=i) for i in range(120)])
        active = {'now': 0, 'peak': 0, 'arrived': 0}
        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=2)

        def fake_canonical(batch):
            with lock:
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
                active['arrived'] += 1
                should_sync = active['arrived'] <= 2
            try:
                # Confirm at least 2 batches execute concurrently without stalling odd batches.
                if should_sync:
                    barrier.wait()
                out = []
                for repo in batch:
                    if repo['full_name'] in ('o/r10', 'o/r350', 'legacy/r110'):
                        nid = repo.get('node_id') or 'R_LEG_110'
                        out.append((repo['full_name'], f'moved/{repo["full_name"].split("/")[1]}', nid))
                return out
            finally:
                with lock:
                    active['now'] -= 1

        def fake_gh_json(path):
            name = path.split('repos/', 1)[1]
            mapping = {
                'moved/r10': api_repo('R_10', 'moved/r10', stars=10) | {'topics': ['dsh-plugin']},
                'moved/r350': api_repo('R_350', 'moved/r350', stars=350) | {'topics': ['dsh-plugin']},
                'moved/r110': api_repo('R_LEG_110', 'moved/r110', stars=110) | {'topics': ['dsh-plugin']},
            }
            return mapping[name]

        with patch.object(discover, 'canonical_names', fake_canonical), \
                patch.object(discover, 'gh_json', fake_gh_json):
            refreshed, moves = discover.refresh_names(candidates, candidates, workers=4)
        self.assertGreaterEqual(active['peak'], 2)
        self.assertEqual(moves, [
            ('o/r10', 'moved/r10'),
            ('o/r350', 'moved/r350'),
            ('legacy/r110', 'moved/r110'),
        ])
        names = {r['full_name'] for r in refreshed}
        self.assertIn('moved/r350', names)
        self.assertNotIn('o/r350', names)
        self.assertNotIn('legacy/r110', names)

    def test_apply_moves_runs_concurrently_and_preserves_deterministic_order(self):
        moves = [(f'old/r{i}', f'new/r{i}', f'R_{i}') for i in range(8)]
        # Include a duplicate move to verify deduplication.
        moves.append(('old/r0', 'new/r0', 'R_0'))
        catalog = [catalog_repo(f'R_{i}', f'old/r{i}', stars=10) for i in range(8)]
        lock = threading.Lock()
        active = {'now': 0, 'peak': 0, 'arrived': 0}
        barrier = threading.Barrier(3, timeout=3)

        def fake_gh_json(path):
            with lock:
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
                active['arrived'] += 1
                should_sync = active['arrived'] <= 3
            try:
                if should_sync:
                    barrier.wait()
                name = path.split('repos/', 1)[1]
                idx = int(name.split('/r', 1)[1])
                # r3 left the topic; remaining entries intentionally share equal stars for tie-breaking.
                topics = [] if idx == 3 else ['dsh-plugin']
                stars = 20 if idx in (5, 2) else 10
                return api_repo(f'R_{idx}', name, stars=stars) | {'topics': topics}
            finally:
                with lock:
                    active['now'] -= 1

        with patch.object(discover, 'gh_json', fake_gh_json):
            refreshed, confirmed = discover.apply_moves(catalog, moves, workers=4)

        self.assertGreaterEqual(active['peak'], 3)
        # Confirmed moves preserve exact input order (minus departed r3 and duplicate r0).
        self.assertEqual(confirmed, [(f'old/r{i}', f'new/r{i}') for i in range(8) if i != 3])
        # Output catalog is deterministically sorted by (-stars, full_name).
        self.assertEqual([r['full_name'] for r in refreshed], [
            'new/r2', 'new/r5', 'new/r0', 'new/r1', 'new/r4', 'new/r6', 'new/r7',
        ])


class ClientAndRateLimitTests(unittest.TestCase):
    def setUp(self):
        discover.reset_client()

    def tearDown(self):
        discover.reset_client()

    def test_persistent_keep_alive_and_reconnect_on_disconnect(self):
        conns = []
        log = []
        calls = {'n': 0}

        def handler(method, url, body, headers):
            calls['n'] += 1
            if calls['n'] == 2:
                return http.client.RemoteDisconnected('peer closed')
            return FakeResponse(200, {'ok': calls['n']})

        def factory(host, timeout):
            conn = FakeConnection(handler, log)
            conns.append(conn)
            return conn

        clock = FakeClock()
        client = discover.GitHubClient('tok', conn_factory=factory,
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        self.assertEqual(client.rest_get('repos/a/b'), {'ok': 1})
        self.assertEqual(client.rest_get('repos/a/c'), {'ok': 3})
        self.assertEqual(client.rest_get('repos/a/d'), {'ok': 4})
        # First conn handled req 1 + dropped on req 2; second conn reused for req 3 + 4.
        self.assertEqual(len(conns), 2)
        self.assertTrue(conns[0].closed)
        self.assertEqual(conns[1].request_count, 2)
        self.assertEqual(clock.sleeps, [3.0])

    def test_rest_search_adaptive_pacing_and_reset_wait(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        # Sequence of responses: high remaining -> paced -> depleted (remaining=1) -> fresh window
        responses = [
            FakeResponse(200, {'total_count': 1, 'items': []}, {
                'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '28', 'X-RateLimit-Reset': '1060'}),
            FakeResponse(200, {'total_count': 1, 'items': []}, {
                'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '20', 'X-RateLimit-Reset': '1060'}),
            FakeResponse(200, {'total_count': 1, 'items': []}, {
                'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '1', 'X-RateLimit-Reset': '1060'}),
            FakeResponse(200, {'total_count': 1, 'items': []}, {
                'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '29', 'X-RateLimit-Reset': '1120'}),
        ]
        idx = {'i': 0}

        def handler(method, url, body, headers):
            resp = responses[idx['i']]
            idx['i'] += 1
            return resp

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        client.rest_get('search/repositories?q=a', pool='search')
        self.assertEqual(clock.sleeps, [])  # call 1: no sleep
        client.rest_get('search/repositories?q=b', pool='search')
        self.assertEqual(clock.sleeps, [])  # remaining=28 > 25: zero burst delay
        client.rest_get('search/repositories?q=c', pool='search')
        # remaining=20 <= 25: smooth interval min(2.5, (1060 - 1000 + 0.5)/20) = 2.5s
        self.assertEqual(len(clock.sleeps), 1)
        self.assertAlmostEqual(clock.sleeps[0], 2.5, places=3)
        client.rest_get('search/repositories?q=d', pool='search')
        # remaining=1: waits until reset + 1.0 = (1060 - 1002.5 + 1.0) = 58.5s
        self.assertEqual(len(clock.sleeps), 2)
        self.assertAlmostEqual(clock.sleeps[1], 58.5, places=3)

    def test_retry_after_and_transient_502_backoff(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        responses = [
            FakeResponse(429, {'message': 'secondary rate limit'}, {'Retry-After': '12'}),
            FakeResponse(502, 'Bad Gateway'),
            FakeResponse(200, {'data': {'b0': [{'id': 'R_1', 'nameWithOwner': 'o/r'}]}}),
        ]
        idx = {'i': 0}

        def handler(method, url, body, headers):
            resp = responses[idx['i']]
            idx['i'] += 1
            return resp

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        result = client.graphql_post('{ b0: nodes(ids: []) { id } }')
        self.assertEqual(result['data']['b0'][0]['id'], 'R_1')
        # 12.5s from Retry-After: 12 (+0.5 buffer), then 10.0s from 502 on attempt 1
        self.assertEqual(clock.sleeps, [12.5, 10.0])

    def test_graphql_200_rate_limited_retries_but_not_found_repo_named_abuse_does_not(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        responses = [
            FakeResponse(200, {'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]},
                         {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1030'}),
            FakeResponse(200, {
                'data': {'r0': None},
                'errors': [{'type': 'NOT_FOUND', 'path': ['r0'],
                            'message': "Could not resolve to a Repository with the name 'alice/anti-abuse-timeout'."}],
            }),
        ]
        idx = {'i': 0}

        def handler(method, url, body, headers):
            resp = responses[idx['i']]
            idx['i'] += 1
            return resp

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        discover.reset_client(client)
        moves = discover.canonical_names([catalog_repo(None, 'alice/anti-abuse-timeout')])
        self.assertEqual(moves, [])
        self.assertEqual(len(log), 2)
        self.assertEqual(clock.sleeps, [31.5])  # 1030 - 1000 + 1.5

    def test_out_of_order_headers_never_inflate_remaining_within_same_window(self):
        client = discover.GitHubClient('tok', conn_factory=lambda h, t: None)
        client._update_pool_headers('graphql', {
            'x-ratelimit-limit': '1000', 'x-ratelimit-remaining': '500', 'x-ratelimit-reset': '2000'})
        client._update_pool_headers('graphql', {
            'x-ratelimit-limit': '1000', 'x-ratelimit-remaining': '505', 'x-ratelimit-reset': '2000'})
        self.assertEqual(client._pools['graphql'].remaining, 500)
        # Stale older window ignored
        client._update_pool_headers('graphql', {
            'x-ratelimit-limit': '1000', 'x-ratelimit-remaining': '10', 'x-ratelimit-reset': '1900'})
        self.assertEqual(client._pools['graphql'].remaining, 500)
        # Newer window resets cleanly
        client._update_pool_headers('graphql', {
            'x-ratelimit-limit': '1000', 'x-ratelimit-remaining': '999', 'x-ratelimit-reset': '2600'})
        self.assertEqual(client._pools['graphql'].remaining, 999)

    def test_hybrid_graphql_search_switches_to_rest_at_reserve_mid_window(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        gql_page1 = [gql_repo(f'R_{i}', f'o/r{i}', stars=200 - i) for i in range(100)]
        rest_page1 = [api_repo(f'R_{i}', f'o/r{i}', stars=200 - i) for i in range(100)]
        rest_page2 = [api_repo(f'R_{i}', f'o/r{i}', stars=200 - i) for i in range(100, 140)]

        def handler(method, url, body, headers):
            if url == '/graphql':
                # Drops remaining right to reserve (250) on page 1!
                return FakeResponse(200, {
                    'data': {'search': {
                        'repositoryCount': 140,
                        'pageInfo': {'hasNextPage': True, 'endCursor': 'CUR_1'},
                        'nodes': gql_page1,
                    }}
                }, {'X-RateLimit-Limit': '1000', 'X-RateLimit-Remaining': '250', 'X-RateLimit-Reset': '4600'})
            if '&page=1' in url:
                return FakeResponse(200, {'total_count': 140, 'items': rest_page1},
                                    {'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '29', 'X-RateLimit-Reset': '1060'})
            if '&page=2' in url:
                return FakeResponse(200, {'total_count': 140, 'items': rest_page2},
                                    {'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '28', 'X-RateLimit-Reset': '1060'})
            raise AssertionError(f'unexpected request: {method} {url}')

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        client.set_graphql_reserve(250)
        client._pools['graphql'].remaining = 251
        discover.reset_client(client)

        seen, out = set(), []
        first = discover.query('topic:dsh-plugin stars:>=100', 1)
        discover.fetch_all('topic:dsh-plugin stars:>=100', seen, out, first_page=first)

        self.assertEqual(len(out), 140)
        self.assertEqual(len({r['full_name'] for r in out}), 140)
        self.assertEqual(client.stats['graphql_search'], 1)
        self.assertEqual(client.stats['rest_search'], 2)
        self.assertFalse(client.can_use_graphql_search())

    def test_graphql_secondary_rate_limit_immediately_yields_to_rest_without_sleeping(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []

        def handler(method, url, body, headers):
            if url == '/graphql':
                return FakeResponse(403, {'message': 'You have exceeded a secondary rate limit'},
                                    {'Retry-After': '60'})
            if url.startswith('/search/repositories'):
                return FakeResponse(200, {'total_count': 1, 'items': [api_repo('R_1', 'o/rest')]},
                                    {'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '29', 'X-RateLimit-Reset': '1060'})
            raise AssertionError(f'unexpected request: {method} {url}')

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        discover.reset_client(client)
        result = discover.query('topic:dsh-plugin', 1)
        self.assertEqual([r['full_name'] for r in result['items']], ['o/rest'])
        self.assertEqual(clock.sleeps, [])  # did NOT sit idle for 60s
        self.assertFalse(client.can_use_graphql_search())

    def test_graphql_cursor_pagination_handles_multi_page_and_filters_forks_archived(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []

        def handler(method, url, body, headers):
            req = json.loads(body.decode('utf-8'))
            cursor = req['variables']['cursor']
            if cursor is None:
                nodes = [
                    gql_repo('R_1', 'o/keep1', stars=50, size=12, default_branch='main'),
                    gql_repo('R_2', 'o/forked', stars=40, fork=True),
                    gql_repo('R_3', 'o/archived', stars=30, archived=True),
                    None,
                ]
                return FakeResponse(200, {'data': {'search': {
                    'repositoryCount': 4,
                    'pageInfo': {'hasNextPage': True, 'endCursor': 'C1'},
                    'nodes': nodes,
                }}}, {'X-RateLimit-Limit': '5000', 'X-RateLimit-Remaining': '4999', 'X-RateLimit-Reset': '4600'})
            self.assertEqual(cursor, 'C1')
            return FakeResponse(200, {'data': {'search': {
                'repositoryCount': 4,
                'pageInfo': {'hasNextPage': False, 'endCursor': 'C2'},
                'nodes': [gql_repo('R_4', 'o/keep2', stars=10, size=0, default_branch=None)],
            }}}, {'X-RateLimit-Limit': '5000', 'X-RateLimit-Remaining': '4998', 'X-RateLimit-Reset': '4600'})

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        discover.reset_client(client)
        seen, out = set(), []
        first = discover.query('topic:dsh-plugin', 1)
        discover.fetch_all('topic:dsh-plugin', seen, out, first_page=first)
        self.assertEqual([r['full_name'] for r in out], ['o/keep1', 'o/keep2'])
        self.assertEqual(out[0]['size_kb'], 12)
        self.assertIsNone(out[1]['default_branch'])
        self.assertEqual(client.stats['graphql_search'], 2)
        self.assertEqual(client.stats['rest_search'], 0)

    def test_probe_rate_limits_seeds_budget_and_skips_graphql_search_when_below_reserve(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []

        def handler(method, url, body, headers):
            if url == '/rate_limit':
                return FakeResponse(200, {'resources': {
                    'core': {'limit': 1000, 'remaining': 950, 'reset': 4600},
                    'search': {'limit': 30, 'remaining': 30, 'reset': 1060},
                    'graphql': {'limit': 1000, 'remaining': 200, 'reset': 4600},
                }})
            if url.startswith('/search/repositories'):
                return FakeResponse(200, {'total_count': 1, 'items': [api_repo('R_1', 'o/from-rest')]},
                                    {'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '29', 'X-RateLimit-Reset': '1060'})
            raise AssertionError(f'should not call GraphQL search when remaining<=reserve: {method} {url}')

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        client.set_graphql_reserve(250)
        discover.reset_client(client)

        result = discover.query('topic:dsh-plugin', 1)
        self.assertEqual([r['full_name'] for r in result['items']], ['o/from-rest'])
        self.assertEqual(client.stats['graphql_search'], 0)
        self.assertEqual(client.stats['rest_search'], 1)
        self.assertEqual(log[0][1], '/rate_limit')

    def test_gh_cli_fallback_when_no_token_env_is_set(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(discover.subprocess, 'run') as run, \
                patch.object(discover.time, 'sleep') as sleep_mock:
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps({'total_count': 1, 'items': [api_repo('R_1', 'o/via-gh')]})
            run.return_value.stderr = ''
            result = discover.query('topic:dsh-plugin', 1)
        self.assertEqual([r['full_name'] for r in result['items']], ['o/via-gh'])
        self.assertEqual(run.call_args.args[0][:2], ['gh', 'api'])
        sleep_mock.assert_called_once_with(discover.PAGE_SLEEP)

    def test_concurrent_workers_share_rate_limit_pause_on_429(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        state = {'calls': 0}
        lock = threading.Lock()

        def handler(method, url, body, headers):
            with lock:
                state['calls'] += 1
                n = state['calls']
            if n == 1:
                return FakeResponse(429, {'message': 'secondary rate limit'}, {'Retry-After': '15'})
            return FakeResponse(200, {'data': {'ok': True}})

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        res = client.graphql_post('{ ok }')
        self.assertEqual(res, {'data': {'ok': True}})
        # Shared pool pause_until was updated to at least mono(50) + 15.5
        self.assertGreaterEqual(client._pools['graphql'].pause_until, 65.5)
        self.assertEqual(clock.sleeps, [15.5])

    def test_concurrent_graphql_search_never_races_past_reserve_and_serializes_rest_fallback(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        lock = threading.Lock()
        state = {
            'gql_remaining': 253,   # only 3 points above reserve=250
            'gql_active': 0,
            'gql_peak': 0,
            'rest_active': 0,
            'rest_peak': 0,
            'gql_arrived': 0,
        }
        gql_barrier = threading.Barrier(2, timeout=3)

        def handler(method, url, body, headers):
            if url == '/graphql':
                with lock:
                    state['gql_active'] += 1
                    state['gql_peak'] = max(state['gql_peak'], state['gql_active'])
                    state['gql_arrived'] += 1
                    should_sync = state['gql_arrived'] <= 2
                try:
                    if should_sync:
                        gql_barrier.wait()
                    req = json.loads(body.decode('utf-8'))
                    tag = req['variables']['q'].split()[0]
                    with lock:
                        state['gql_remaining'] -= 1
                        rem = state['gql_remaining']
                    return FakeResponse(200, {'data': {'search': {
                        'repositoryCount': 1,
                        'pageInfo': {'hasNextPage': False, 'endCursor': None},
                        'nodes': [gql_repo(f'R_{tag}', f'o/{tag}')],
                    }}}, {'X-RateLimit-Limit': '1000', 'X-RateLimit-Remaining': str(rem),
                          'X-RateLimit-Reset': '4600'})
                finally:
                    with lock:
                        state['gql_active'] -= 1

            if url.startswith('/search/repositories'):
                with lock:
                    state['rest_active'] += 1
                    state['rest_peak'] = max(state['rest_peak'], state['rest_active'])
                try:
                    time.sleep(0.005)
                    tag = url.split('q=', 1)[1].split('&', 1)[0]
                    return FakeResponse(200, {'total_count': 1, 'items': [api_repo(f'R_{tag}', f'o/{tag}')]},
                                        {'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '28',
                                         'X-RateLimit-Reset': '1060'})
                finally:
                    with lock:
                        state['rest_active'] -= 1
            raise AssertionError(f'unexpected request: {method} {url}')

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        client.set_graphql_reserve(250)
        client._pools['graphql'].remaining = 253
        client._pools['graphql'].limit = 1000
        client._pools['graphql'].reset = 4600.0
        discover.reset_client(client)

        with discover.cf.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(discover.query, f'win{i}', 1) for i in range(12)]
            results = [f.result() for f in futs]

        # GraphQL ran concurrently (>=2 in flight) and stopped EXACTLY at reserve=250 (3 calls)!
        self.assertGreaterEqual(state['gql_peak'], 2)
        self.assertEqual(client.stats['graphql_search'], 3)
        self.assertEqual(client._pools['graphql'].remaining, 250)
        # Remaining 9 queries fell back cleanly to strictly serialized REST search!
        self.assertEqual(client.stats['rest_search'], 9)
        self.assertEqual(state['rest_peak'], 1)
        self.assertEqual(len(results), 12)

    def test_concurrent_graphql_secondary_limit_steps_down_cap_once_per_wave(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        barrier = threading.Barrier(2, timeout=3)
        lock = threading.Lock()
        state = {'wave': 0}

        def handler(method, url, body, headers):
            if url == '/graphql':
                with lock:
                    state['wave'] += 1
                    n = state['wave']
                if n <= 2:
                    barrier.wait()
                return FakeResponse(403, {'message': 'You have exceeded a secondary rate limit'},
                                    {'Retry-After': '60'})
            if url.startswith('/search/repositories'):
                return FakeResponse(200, {'total_count': 1, 'items': [api_repo('R_1', 'o/rest')]},
                                    {'X-RateLimit-Limit': '30', 'X-RateLimit-Remaining': '29',
                                     'X-RateLimit-Reset': '1060'})
            raise AssertionError(f'unexpected request: {method} {url}')

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        discover.reset_client(client)

        with discover.cf.ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(discover.query, f'q{i}', 1) for i in range(2)]
            results = [f.result() for f in futs]

        self.assertEqual(len(results), 2)
        # Simultaneous 403s in the same wave step cap down once (6 -> 3), not twice (6 -> 1).
        self.assertEqual(client._graphql_search_cap, 3)
        self.assertEqual(client.stats['rest_search'], 2)
        # Advance clock past cooldown; a new wave tripping secondary limit steps cap 3 -> 1.
        clock.mono += 120.0
        discover.query('q2', 1)
        self.assertEqual(client._graphql_search_cap, 1)

    def test_concurrent_startup_probes_rate_limits_only_once(self):
        clock = FakeClock(wall=1000.0, mono=50.0)
        log = []
        lock = threading.Lock()
        probe_calls = {'n': 0}

        def handler(method, url, body, headers):
            if url == '/rate_limit':
                with lock:
                    probe_calls['n'] += 1
                time.sleep(0.01)
                return FakeResponse(200, {'resources': {
                    'core': {'limit': 5000, 'remaining': 5000, 'reset': 4600},
                    'search': {'limit': 30, 'remaining': 30, 'reset': 1060},
                    'graphql': {'limit': 5000, 'remaining': 5000, 'reset': 4600},
                }})
            if url == '/graphql':
                return FakeResponse(200, {'data': {'search': {
                    'repositoryCount': 0,
                    'pageInfo': {'hasNextPage': False, 'endCursor': None},
                    'nodes': [],
                }}}, {'X-RateLimit-Limit': '5000', 'X-RateLimit-Remaining': '4999',
                      'X-RateLimit-Reset': '4600'})
            raise AssertionError(f'unexpected request: {method} {url}')

        client = discover.GitHubClient('tok', conn_factory=lambda h, t: FakeConnection(handler, log),
                                       time_fn=clock.time, monotonic_fn=clock.monotonic,
                                       sleep_fn=clock.sleep)
        client.set_graphql_reserve(250)
        discover.reset_client(client)

        with discover.cf.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(discover.query, f'q{i}', 1) for i in range(6)]
            for f in futs:
                f.result()

        self.assertEqual(probe_calls['n'], 1)
        self.assertEqual(client.stats['graphql_search'], 6)


class DeltaAndFullModeTests(unittest.TestCase):
    def setUp(self):
        discover.reset_client()
        intermediate = pathlib.Path(__file__).resolve().parent.parent / 'tmp'
        intermediate.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=intermediate)
        self.root = pathlib.Path(self.temp.name)
        self.catalog = self.root / 'repos.json'
        self.aliases_file = self.root / 'aliases.json'
        self.catalog.write_text(json.dumps([
            {'node_id': 'R_1', 'full_name': 'Old/repo', 'stars': 1,
             'description': 'old', 'size_kb': 1, 'pushed_at': '2026-10-01T00:00:00Z',
             'default_branch': 'main'}]))
        patches = [patch.object(discover, 'OUT', self.catalog),
                   patch.object(discover, 'ALIASES', self.aliases_file),
                   # keep the committed alias map (the issue #17 backfill) out of the test
                   patch.object(aliases, 'ALIASES', self.aliases_file)]
        for item in patches:
            item.start()
        self.patches = patches

    def tearDown(self):
        discover.reset_client()
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def test_delta_merges_renames_and_new_repos(self):
        def fake_query(q, page=1):
            if page == 1:
                return {'total_count': 2, 'items': [
                    # a rename (same node id, new name) and a brand-new repo
                    api_repo('R_1', 'Renamed/repo', stars=2),
                    api_repo('R_2', 'Fresh/repo', stars=7)]}
            return {'total_count': 2, 'items': []}

        with patch.object(discover, 'query', fake_query):
            discover.main(mode='delta')

        result = json.loads(self.catalog.read_text())
        self.assertEqual([r['full_name'] for r in result], ['Fresh/repo', 'Renamed/repo'])
        self.assertEqual(len(result), 2)  # no duplicate of the pre-rename entry
        self.assertEqual(json.loads(self.aliases_file.read_text()),
                         {'Old__repo': 'Renamed__repo'})

    def test_delta_keeps_repos_that_did_not_push(self):
        def fake_query(q, page=1):
            return {'total_count': 0, 'items': []}

        with patch.object(discover, 'query', fake_query):
            discover.main(mode='delta')
        result = json.loads(self.catalog.read_text())
        self.assertEqual([r['full_name'] for r in result], ['Old/repo'])

    def test_all_mode_reuses_page_one_and_skips_redundant_root_walk_probe(self):
        queries = []

        def fake_query(q, page=1):
            queries.append((q, page))
            if 'stars:>=100' in q:
                return {'total_count': 1, 'items': [api_repo('R_10', 'o/star100', stars=150)]}
            if 'stars:0' in q:
                if 'created:' not in q:
                    return {'total_count': 1500, 'items': []}
                # Root [EPOCH..today] must NOT be probed again when bucket already exceeded CAP!
                self.assertNotIn(f'created:{discover.EPOCH}..{datetime.date.today()}', q)
                return {'total_count': 0, 'items': []}
            return {'total_count': 0, 'items': []}

        with patch.object(discover, 'query', fake_query), \
                patch.object(discover, 'refresh_names', side_effect=lambda prev, cur: (cur, [])):
            discover.main(mode='all')

        # stars:>=100 was queried only ONCE (page 1 reused, no duplicate fetch_all page 1).
        star100_queries = [item for item in queries if 'stars:>=100' in item[0]]
        self.assertEqual(len(star100_queries), 1)
        result = json.loads(self.catalog.read_text())
        self.assertEqual([r['full_name'] for r in result], ['o/star100'])


if __name__ == '__main__':
    unittest.main()
