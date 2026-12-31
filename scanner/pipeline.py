#!/usr/bin/env python3
"""Batch scan: download repo tarballs (no git clone), run scan_core, emit site data.

Outputs:
  data/scans/<owner>__<repo>.json   full capability card
  docs/data.json                    summary array consumed by the site
  docs/badge/<owner>__<repo>.json   shields.io endpoint JSON
"""
import argparse
import concurrent.futures as cf
import datetime
import json
import os
import pathlib
import sys
import time

import scan_core
import analysis
import aliases
from archive_input import fetch_files

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCANS = ROOT / 'data' / 'scans'
DOCS = ROOT / 'docs'
LEVEL_COLORS = {0: 'brightgreen', 1: 'green', 2: 'yellow', 3: 'orange'}


def _write_if_changed(path, text):
    data = text.encode('utf-8')
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.write_bytes(data)
    return True


_DETERMINISTIC_SKIP_PREFIXES = (
    'skipped: no scannable code',
    'skipped: Archive metadata ',
    'skipped: Unsafe archive path:',
    'skipped: Unsupported hard link in archive:',
    'skipped: Archive has ',
)


def _is_cacheable_skip(status):
    """True for content-deterministic skips that cannot succeed until a new push or schema bump."""
    if not isinstance(status, str) or not status.startswith('skipped: '):
        return False
    if status.startswith(_DETERMINISTIC_SKIP_PREFIXES):
        return True
    return (
        'invalid package.json:' in status
        or 'package.json must contain an object' in status
        or 'is not valid JSON' in status
    )


def _mark_skipped(out, reason):
    out['status'] = f'skipped: {reason}'
    out.update({'type': 'unknown', 'level': -1, 'flags': [], 'injects': [], 'hooks': [],
                'tool_regs': 0, 'domains': {}, 'env': {}, 'files_scanned': 0,
                'manifest': None, 'install_scripts': {}, 'behaviors': {},
                'collect': scan_core.COLLECT_VERSION, 'refresh_status': 'current'})
    return out


def _analyze_source(repo_name, source):
    timeout_cls = getattr(analysis, 'AnalysisTimeoutError', None)
    try:
        return scan_core.scan_files(source.files, source.entries, source.notes)
    except analysis.AnalysisRuntimeError as first_error:
        if not (timeout_cls and isinstance(first_error, timeout_cls)):
            raise analysis.AnalysisRuntimeError(f'{repo_name}: {first_error}') from first_error
        print(f'retry after timeout: {repo_name}: {first_error}', flush=True)
        try:
            return scan_core.scan_files(source.files, source.entries, source.notes)
        except analysis.AnalysisRuntimeError as second_error:
            if not isinstance(second_error, timeout_cls):
                raise analysis.AnalysisRuntimeError(f'{repo_name}: {second_error}') from second_error
            try:
                analysis.ping(fresh=True)
            except analysis.AnalysisRuntimeError as health_error:
                raise analysis.AnalysisRuntimeError(
                    f'{repo_name}: {second_error} (worker health check failed: {health_error})'
                ) from health_error
            raise TimeoutError(f'analysis timeout after retry: {second_error}') from second_error


def scan_repo(repo, first_seen=None, out_dir=None):
    slug = repo['full_name'].replace('/', '__')
    out = {'repo': repo['full_name'], 'stars': repo['stars'], 'description': repo['description'],
           'pushed_at': repo['pushed_at'], 'status': 'ok',
           # Kept from the first card we ever wrote for this repo, so the feed can
           # answer "what showed up in the ecosystem this week".
           'first_seen': first_seen or datetime.date.today().isoformat()}
    try:
        source = fetch_files(repo['full_name'], repo.get('default_branch'))
        card = _analyze_source(repo['full_name'], source)
        out.update(card)
        out['refresh_status'] = 'current'
    except analysis.AnalysisRuntimeError as error:
        prefix = f'{repo["full_name"]}: '
        message = str(error) if str(error).startswith(prefix) else f'{prefix}{error}'
        raise analysis.AnalysisRuntimeError(message) from error
    except Exception as e:
        _mark_skipped(out, e)
    target_dir = pathlib.Path(out_dir) if out_dir is not None else SCANS
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / f'{slug}.json').write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=list))
    return out


def top_counted(counts):
    # A card holds {value: count}. An entry recovered from an already published
    # data.json has been through summarize once, so it is a ranked list and the
    # counts are gone -- take it as it stands rather than re-ranking nothing.
    counts = counts or {}
    return (sorted(counts, key=counts.get, reverse=True)
            if isinstance(counts, dict) else list(counts))[:10]


def summarize(card):
    return {k: card.get(k) for k in (
        'repo', 'stars', 'description', 'type', 'level', 'status', 'flags', 'injects', 'hooks',
        'tool_regs', 'files_scanned', 'pushed_at', 'first_seen', 'collect',
        'refresh_status', 'tool_reg_evidence', 'tool_reg_analysis')} | {
        'domains': top_counted(card.get('domains')),
        'env': top_counted(card.get('env')),
        'has_patch': any(f['id'] == 'runtime_patch' for f in card.get('flags', [])),
    }


def write_badge(card, alias_sources=None):
    slug = card['repo'].replace('/', '__')
    level = card['level']
    msg = f"C{level} · {len(card['flags'])} flags" if level >= 0 else 'unscanned'
    body = json.dumps({
        'schemaVersion': 1, 'label': 'dsh-xray',
        'message': msg, 'color': LEVEL_COLORS.get(level, 'lightgrey')})
    # Badge paths are never swept, so a pre-rename badge would otherwise serve
    # a level frozen at rename time forever; mirror it under the old slugs
    # (issue #17).
    written = 0
    for s in [slug] + (alias_sources or {}).get(slug, []):
        if _write_if_changed(DOCS / 'badge' / f'{s}.json', body):
            written += 1
    return written


def first_seen(slug, old_slugs, published):
    """The card's original first_seen, falling back across renames.

    The cache is keyed by slug, so after a rename the new card would otherwise
    carry the rename date and the feed would re-announce the plugin as new.
    """
    for candidate in [slug, *old_slugs]:
        for card in (load_cached(candidate), published.get(candidate)):
            if card and card.get('first_seen'):
                return card['first_seen']
    return None


def load_cached(slug):
    f = SCANS / f'{slug}.json'
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text())
    except Exception:
        return None


def _is_fresh(cached, repo):
    # Re-fetch when we have no card, when the repo moved on, when a
    # previous run failed transiently -- a transient failure should not be
    # permanent -- or when the card was collected under an older raw-field
    # schema, which a re-derive below could not repair.
    return bool(
        cached
        and cached.get('pushed_at') == repo['pushed_at']
        and (cached.get('status') == 'ok' or _is_cacheable_skip(cached.get('status')))
        and cached.get('collect') == scan_core.COLLECT_VERSION
    )


def _badge_aliases(alias_map):
    result = {}
    for old_slug, target in alias_map.items():
        target = aliases.resolve(alias_map, target)
        if old_slug != target:
            result.setdefault(target, []).append(old_slug)
    return result


def parse_shard(spec):
    if spec is None:
        return None
    if isinstance(spec, tuple) and len(spec) == 2:
        index, total = spec
    else:
        parts = str(spec).split('/')
        if len(parts) != 2:
            raise ValueError(f'Invalid shard {spec!r}: expected INDEX/TOTAL')
        try:
            index, total = int(parts[0]), int(parts[1])
        except ValueError as error:
            raise ValueError(f'Invalid shard {spec!r}: expected integer INDEX/TOTAL') from error
    if total < 1 or index < 0 or index >= total:
        raise ValueError(f'Invalid shard {index}/{total}: require 0 <= INDEX < TOTAL and TOTAL >= 1')
    return index, total


def merge_shard_dirs(merge_dirs):
    """Merge shard card JSON files into SCANS and return merged repository slugs."""
    SCANS.mkdir(parents=True, exist_ok=True)
    merged = set()
    for raw_dir in merge_dirs or ():
        directory = pathlib.Path(raw_dir)
        if not directory.exists():
            continue
        for path in sorted(directory.rglob('*.json')):
            if not path.is_file():
                continue
            data = path.read_bytes()
            try:
                card = json.loads(data)
            except (ValueError, UnicodeDecodeError) as error:
                raise ValueError(f'Corrupt shard card {path}: {error}') from error
            if not isinstance(card, dict) or not isinstance(card.get('repo'), str):
                raise ValueError(f'Invalid shard card {path}: missing repo field')
            repo_name = card['repo']
            if '/' not in repo_name or '..' in repo_name or '\\' in repo_name:
                raise ValueError(f'Invalid shard card {path}: unsafe repo {repo_name!r}')
            slug = repo_name.replace('/', '__')
            dest = SCANS / f'{slug}.json'
            try:
                same = dest.read_bytes() == data
            except FileNotFoundError:
                same = False
            if not same:
                dest.write_bytes(data)
            merged.add(slug)
    return merged


def _load_published():
    prev = DOCS / 'data.json'
    if not prev.exists():
        return {}
    return {p['repo'].replace('/', '__'): p for p in json.loads(prev.read_text())['plugins']}


def _emit_site_data(repos, results, badge_aliases, dropped=0, budget=None):
    (DOCS / 'badge').mkdir(parents=True, exist_ok=True)
    badges_written = 0
    for card in results:
        badges_written += write_badge(card, badge_aliases)
    results.sort(key=lambda c: (-c['stars'], c['repo']))
    ok = [c for c in results if c['status'] == 'ok']
    (DOCS / 'data.json').write_text(json.dumps({
        'generated_at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
        # discovered = repositories in the topic; total = repositories we hold a
        # card for; scanned = cards that actually parsed. Publishing all three
        # keeps real coverage visible instead of implying we cover everything.
        'discovered': len(repos), 'total': len(results), 'scanned': len(ok),
        'plugins': [summarize(c) for c in results],
    }, ensure_ascii=False))
    lv = {}
    for c in ok:
        lv[c['level']] = lv.get(c['level'], 0) + 1
    print(f"done: {len(ok)}/{len(results)} scanned, levels={dict(sorted(lv.items()))}, "
          f"badges_updated={badges_written}", flush=True)
    if dropped:
        detail = f' (budget {budget})' if budget else ''
        print(f'NOTE: {dropped} repositories were not fetched this run{detail}; '
              f'they carry stale or missing cards until a later run picks them up.', flush=True)


def finalize_dataset(limit=None, budget=None, merge_dirs=None):
    """Merge any shard cards and emit docs/data.json and badges without scanning."""
    merged_slugs = merge_shard_dirs(merge_dirs)
    if merge_dirs:
        print(f'merged {len(merged_slugs)} shard card(s) into {SCANS}', flush=True)
    repos = json.loads((ROOT / 'data' / 'repos.json').read_text())
    if limit:
        repos = repos[:limit]
    SCANS.mkdir(parents=True, exist_ok=True)
    badge_aliases = _badge_aliases(aliases.load())
    published = _load_published()

    results, dropped = [], 0
    for r in repos:
        slug = r['full_name'].replace('/', '__')
        cached = load_cached(slug)
        if _is_fresh(cached, r):
            cached['stars'] = r['stars']
            cached['description'] = r['description']
            cached['refresh_status'] = 'current'
            results.append(scan_core.finalize(cached) if cached.get('status') == 'ok' else cached)
        elif slug in merged_slugs and cached is not None:
            results.append(cached)
        else:
            dropped += 1
            stale = cached or published.get(slug)
            if stale:
                if (stale.get('status') == 'ok'
                        and stale.get('collect') == scan_core.COLLECT_VERSION
                        and 'behaviors' in stale):
                    stale = scan_core.finalize(stale)
                stale['refresh_status'] = 'deferred'
                results.append(stale)

    _emit_site_data(repos, results, badge_aliases, dropped=dropped, budget=budget)
    return results


def main(limit=None, workers=8, budget=None, analysis_workers=None, shard=None,
         scan_only=False, shard_out=None, finalize_only=False, merge_dirs=None,
         merge_only=False):
    """Scan repos.json.

    limit            -- only consider the top N repositories by stars (None = all)
    workers          -- concurrent download/orchestration threads
    budget           -- cap how many repos are actually fetched this run; unchanged repos
                        reuse their cached card for free, so a daily run converges toward
                        full coverage without re-downloading the whole ecosystem.
    analysis_workers -- cap concurrent Node analysis workers (default: min(workers, cpu_count))
    shard            -- optional 'INDEX/TOTAL' (or (index, total)) deterministic slice
    scan_only        -- scan cards only without writing docs/data.json or badges
    shard_out        -- directory to write newly scanned cards (for shard artifact upload)
    finalize_only    -- skip scanning, merge merge_dirs into SCANS, and emit site data
    merge_dirs       -- directories of shard cards to merge into SCANS
    merge_only       -- merge merge_dirs into SCANS and return immediately
    """
    if merge_only:
        if finalize_only or scan_only or shard is not None:
            raise ValueError('--merge-only cannot be combined with --finalize, --scan-only, or --shard')
        merged = merge_shard_dirs(merge_dirs)
        print(f'merged {len(merged)} shard card(s) into {SCANS}', flush=True)
        return
    if finalize_only:
        if scan_only or shard is not None:
            raise ValueError('--finalize cannot be combined with --scan-only or --shard')
        finalize_dataset(limit=limit, budget=budget, merge_dirs=merge_dirs)
        return

    parsed_shard = parse_shard(shard)
    if parsed_shard is not None:
        scan_only = True
    if workers < 1:
        raise ValueError(f'workers must be >= 1, got {workers}')
    resolved_analysis_workers = (
        analysis_workers if analysis_workers is not None else min(workers, os.cpu_count() or 4)
    )
    if resolved_analysis_workers < 1:
        raise ValueError(f'analysis_workers must be >= 1, got {resolved_analysis_workers}')

    repos = json.loads((ROOT / 'data' / 'repos.json').read_text())
    if limit:
        repos = repos[:limit]
    SCANS.mkdir(parents=True, exist_ok=True)
    if shard_out is not None:
        pathlib.Path(shard_out).mkdir(parents=True, exist_ok=True)

    badge_aliases = _badge_aliases(aliases.load())

    results, todo = [], []
    for r in repos:
        cached = load_cached(r['full_name'].replace('/', '__'))
        if _is_fresh(cached, r):
            if not scan_only:
                cached['stars'] = r['stars']          # stars drift without a push
                cached['description'] = r['description']
                cached['refresh_status'] = 'current'
                # The card caches what was collected, not what it means: re-derive
                # type/flags/level so a rule change reaches unchanged repositories
                # on the next run instead of being trapped inside the cache.
                results.append(scan_core.finalize(cached) if cached.get('status') == 'ok' else cached)
        else:
            todo.append(r)

    published = _load_published() if todo else {}

    dropped = 0
    if budget and len(todo) > budget:
        dropped = len(todo) - budget
        # Give a moved card priority while the previous snapshot still has its
        # old slug. Otherwise a cold cache can make the old URL lose its card
        # before the new URL has been scanned.
        moved = {target for target, sources in badge_aliases.items()
                 if any(source in published for source in sources)}
        todo.sort(key=lambda r: (r['full_name'].replace('/', '__') not in moved, -r['stars'], r['full_name']))
        if not scan_only:
            # Anything deferred keeps whatever we last published, so a cold cache or a
            # tight budget delays a refresh instead of deleting the plugin's page.
            for r in todo[budget:]:
                slug = r['full_name'].replace('/', '__')
                stale = load_cached(slug) or published.get(slug)
                if stale:
                    if (stale.get('status') == 'ok'
                            and stale.get('collect') == scan_core.COLLECT_VERSION
                            and 'behaviors' in stale):
                        stale = scan_core.finalize(stale)
                    stale['refresh_status'] = 'deferred'
                    results.append(stale)
        todo = todo[:budget]

    prefix = ''
    if parsed_shard is not None:
        shard_index, shard_total = parsed_shard
        prefix = f'shard {shard_index}/{shard_total}: '
        # Round-robin striding spreads high-star (heavier) repos evenly across shards.
        todo = todo[shard_index::shard_total]

    cached_count = len(repos) - dropped - (len(todo) if parsed_shard is None else 0)
    if parsed_shard is not None:
        print(f'{prefix}{len(todo)} to fetch (workers={workers}, analysis_workers={resolved_analysis_workers})',
              flush=True)
    else:
        print(f'{len(results) if not scan_only else cached_count} cached, {len(todo)} to fetch'
              + (f', {dropped} deferred to a later run (budget {budget})' if dropped else '')
              + f' (workers={workers}, analysis_workers={resolved_analysis_workers})', flush=True)

    started = time.monotonic()
    skipped_count = 0
    analysis.configure(max_workers=resolved_analysis_workers)
    try:
        analysis.ping(fresh=False)
        if todo:
            with cf.ThreadPoolExecutor(workers) as pool:
                futures = {}
                for repo in todo:
                    slug = repo['full_name'].replace('/', '__')
                    seen_at = first_seen(slug, badge_aliases.get(slug, []), published)
                    futures[pool.submit(scan_repo, repo, seen_at, shard_out)] = repo
                for i, fut in enumerate(cf.as_completed(futures), 1):
                    try:
                        card = fut.result()
                    except analysis.AnalysisRuntimeError:
                        # Executor context cleanup waits for queued work by default.
                        # Cancel it so an environment failure cannot start more downloads.
                        for pending in futures:
                            pending.cancel()
                        raise
                    if card.get('status') != 'ok':
                        skipped_count += 1
                    if not scan_only:
                        results.append(card)
                    if i % 50 == 0 or i == len(todo):
                        elapsed = time.monotonic() - started
                        print(f'{prefix}[{i}/{len(todo)}] fetched ({skipped_count} skipped, {elapsed:.1f}s)',
                              flush=True)
    finally:
        analysis.close_pool()

    if scan_only:
        elapsed = time.monotonic() - started
        ok_count = len(todo) - skipped_count
        print(f'{prefix}done: {ok_count}/{len(todo)} scanned ({skipped_count} skipped) in {elapsed:.1f}s',
              flush=True)
        return

    _emit_site_data(repos, results, badge_aliases, dropped=dropped, budget=budget)


def _int_or_all(value, default):
    if value is None or value == 'all':
        return default
    return int(value)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Batch scan repositories and emit site data.')
    parser.add_argument('limit', nargs='?', default='all', help='Top N repos by stars or "all"')
    parser.add_argument('workers', nargs='?', default='8', help='Concurrent download/scan threads')
    parser.add_argument('budget', nargs='?', default='all', help='Max repos to fetch this run or "all"')
    parser.add_argument('--analysis-workers', type=int, default=None,
                        help='Max concurrent Node analysis workers (default: min(workers, cpu_count))')
    parser.add_argument('--shard', default=None, help='Deterministic shard slice INDEX/TOTAL (0-based)')
    parser.add_argument('--scan-only', action='store_true',
                        help='Scan and write cards only; do not emit docs/data.json or badges')
    parser.add_argument('--shard-out', type=pathlib.Path, default=None,
                        help='Write newly scanned cards to this directory (for shard artifact upload)')
    parser.add_argument('--finalize', action='store_true',
                        help='Merge shard cards and emit docs/data.json and badges without scanning')
    parser.add_argument('--merge-only', action='store_true',
                        help='Merge shard cards into data/scans and exit without finalizing')
    parser.add_argument('--merge-dir', action='append', type=pathlib.Path, default=[],
                        help='Directory of shard card JSON files to merge into data/scans (repeatable)')
    args = parser.parse_args(argv)
    return {
        'limit': _int_or_all(args.limit, None),
        'workers': _int_or_all(args.workers, 8),
        'budget': _int_or_all(args.budget, None),
        'analysis_workers': args.analysis_workers,
        'shard': args.shard,
        'scan_only': args.scan_only,
        'shard_out': args.shard_out,
        'finalize_only': args.finalize,
        'merge_dirs': args.merge_dir,
        'merge_only': args.merge_only,
    }


if __name__ == '__main__':
    main(**parse_args())
