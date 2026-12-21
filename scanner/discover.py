#!/usr/bin/env python3
"""Enumerate the `dsh-plugin` topic, working around GitHub's 1000-result cap.

GitHub search returns at most 1000 results per query and answers at most 30
requests per minute, so a full enumeration (mode `all`) costs hundreds of
sleep-paced requests. That is why it only runs weekly: on the other days,
mode `delta` searches just the repos pushed since a couple of days back --
a handful of pages -- and merges them into the committed catalog. Deltas
cannot see topic departures, old repositories that only now gained the
topic, or quiet renames. The weekly full sweep checks names missing from
search directly; mode `renames` checks the whole catalog without topic search.

Writes data/repos.json sorted by stars. Requires `gh` CLI auth (or GH_TOKEN).
"""
import datetime
import json
import pathlib
import subprocess
import sys
import time
from urllib.parse import quote

import aliases

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'repos.json'
ALIASES = aliases.ALIASES
TOPIC = 'topic:dsh-plugin'
STAR_BUCKETS = ['>=100', '10..99', '5..9', '2..4', '1', '0']
EPOCH = datetime.date(2008, 1, 1)
PAGE_SLEEP = 2.2          # search API allows 30 req/min authenticated
CAP = 1000
LOOKUP_BATCH = 100


def gh_json(path):
    failure = ''
    for attempt in range(4):
        r = subprocess.run(['gh', 'api', path], capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        failure = r.stderr.strip()
        if attempt < 3:
            time.sleep(20 * (attempt + 1) if 'rate limit' in failure.lower() else 3)
    raise RuntimeError(f'GitHub API {path}: {failure[:200]}')


def query(q, page=1):
    time.sleep(PAGE_SLEEP)
    return gh_json(f'search/repositories?q={quote(q)}&sort=stars&order=desc&per_page=100&page={page}')


def catalog_entry(repo):
    return {
        'full_name': repo['full_name'], 'node_id': repo['node_id'],
        'stars': repo['stargazers_count'], 'description': (repo.get('description') or '')[:200],
        'size_kb': repo.get('size', 0), 'pushed_at': repo.get('pushed_at'),
        'default_branch': repo.get('default_branch'),
    }


def repository_query(fields):
    command = ['gh', 'api', 'graphql', '-f', 'query={ ' + ' '.join(fields) + ' }']
    for attempt in range(4):
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as error:
            if attempt == 3:
                raise RuntimeError('GitHub repository lookup timed out after four attempts') from error
        else:
            error_text = result.stderr.strip().lower()
            if attempt == 3 or not any(term in error_text for term in (
                    'rate limit', 'eof', 'http 502', 'http 503', 'http 504')):
                return result
        time.sleep(20 * (attempt + 1))


def canonical_names(repos):
    """Find moves even when repository search still returns the previous name."""
    fields = []
    for index, repo in enumerate(repos):
        node_id = repo.get('node_id')
        if node_id:
            lookup = f'node(id: {json.dumps(node_id)})'
        else:
            owner, name = repo['full_name'].split('/')
            lookup = (f'repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}, '
                      'followRenames: true)')
        fields.append(f'r{index}: {lookup} {{ ... on Repository {{ id nameWithOwner }} }}')

    result = repository_query(fields)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f'GitHub repository lookup failed: {result.stderr.strip()}') from error
    data = payload.get('data') or {}
    errors = payload.get('errors', [])
    missing = set()
    for error in errors:
        path = error.get('path', [])
        if error.get('type') != 'NOT_FOUND' or len(path) != 1 or path[0] not in data or data[path[0]] is not None:
            raise RuntimeError(f'GitHub repository lookup failed: {error}')
        missing.add(path[0])
    expected = {f'r{index}' for index in range(len(repos))}
    if set(data) != expected or (result.returncode and not missing):
        raise RuntimeError(f'GitHub repository lookup incomplete: {result.stderr.strip()}')

    moves = []
    for index, repo in enumerate(repos):
        key = f'r{index}'
        if key in missing:
            continue
        found = data[key]
        if not found or (repo.get('node_id') and found['id'] != repo['node_id']):
            raise RuntimeError(f'GitHub repository lookup returned an unexpected identity for {repo["full_name"]}: {found}')
        canonical = found['nameWithOwner']
        if canonical != repo['full_name']:
            moves.append((repo['full_name'], canonical, found['id']))
    return moves


def refresh_names(candidates, catalog):
    moves = []
    for offset in range(0, len(candidates), LOOKUP_BATCH):
        batch = candidates[offset:offset + LOOKUP_BATCH]
        moves.extend(canonical_names(batch))
        if (offset // LOOKUP_BATCH + 1) % 25 == 0:
            print(f'checked {offset + len(batch)}/{len(candidates)} repository names', flush=True)
    return apply_moves(catalog, moves)


def apply_moves(catalog, moves):
    by_name = {repo['full_name']: repo for repo in catalog}
    updates = {}
    confirmed = []
    for old, canonical, node_id in moves:
        repo = gh_json(f'repos/{quote(canonical)}')
        new = repo['full_name']
        if new != canonical or repo['node_id'] != node_id:
            raise RuntimeError(f'GitHub repository {canonical} ({node_id}) changed during lookup: '
                               f'{new} ({repo["node_id"]})')
        if by_name.get(old, {}).get('node_id') in (None, node_id):
            by_name.pop(old, None)
        if (repo.get('private') or repo.get('archived') or repo.get('fork')
                or 'dsh-plugin' not in repo['topics']):
            print(f'left catalog after rename: {old} -> {new}', flush=True)
            continue
        updates[new] = catalog_entry(repo)
        confirmed.append((old, new))
        print(f'renamed: {old} -> {new}', flush=True)
    by_name.update(updates)
    return sorted(by_name.values(), key=lambda repo: -repo['stars']), confirmed


def fetch_all(q, seen, out):
    """Pull every page of a query known to be under the result cap."""
    for page in range(1, 11):
        data = query(q, page)
        items = data.get('items', [])
        for r in items:
            if r['full_name'] in seen or r.get('fork') or r.get('archived'):
                continue
            seen.add(r['full_name'])
            out.append(catalog_entry(r))
        if len(items) < 100:
            return


def walk(base_q, lo, hi, seen, out, depth=0, field='created'):
    """Enumerate base_q within [lo, hi] on a date field, halving while over the cap."""
    q = f'{base_q} {field}:{lo}..{hi}'
    total = query(q).get('total_count', 0)
    if total == 0:
        return
    if total <= CAP or lo == hi or depth > 12:
        if total > CAP:
            print(f'  ! {q} has {total} (>cap) and cannot split further; taking first {CAP}')
        fetch_all(q, seen, out)
        return
    mid = lo + (hi - lo) / 2
    walk(base_q, lo, mid, seen, out, depth + 1)
    walk(base_q, mid + datetime.timedelta(days=1), hi, seen, out, depth + 1)


def merge(catalog, updates):
    """Fold freshly discovered entries into the catalog, matching by node id.

    Search results carry the current full_name, so a renamed repository that
    was pushed recently arrives here under its new name and lands on the old
    entry -- which is exactly what makes rename aliases work on delta days.
    Entries recorded before node ids were kept match by name instead, so a
    delta run cannot duplicate them.
    """
    by_node, by_name = {}, {}
    for r in catalog:
        if r.get('node_id'):
            by_node[r['node_id']] = r
        by_name[r['full_name']] = r
    for u in updates:
        target = by_node.get(u.get('node_id')) or by_name.get(u['full_name'])
        if target is None:
            catalog.append(u)
            target = u
        target.update(u)
        if u.get('node_id'):
            by_node[u['node_id']] = target
        by_name[u['full_name']] = target
    catalog.sort(key=lambda r: -r['stars'])
    return catalog


def main(limit=None, mode='all'):
    today = datetime.date.today()
    # The catalog on disk is the previous run's view; the node-id diff against
    # it is what records renames while they are still fresh.
    try:
        previous = json.loads(OUT.read_text())
    except FileNotFoundError:
        previous = []
    moves = []
    if mode == 'delta':
        # A repo that merely changed name without pushing is invisible here;
        # the weekly full sweep picks those renames up. The catalog is re-read
        # (rather than reusing `previous`) because merge() mutates its entries
        # in place, and `previous` must stay the untouched pre-merge view for
        # the node-id rename diff below.
        catalog = [repo.copy() for repo in previous]
        updates = []
        walk(TOPIC, today - datetime.timedelta(days=2), today, set(), updates, field='pushed')
        out = merge(catalog, updates)
        print(f'delta: {len(updates)} pushed repo(s) merged into {len(out)}')
    elif mode == 'renames':
        out, moves = refresh_names(previous, previous)
    else:
        seen, out = set(), []
        for bucket in STAR_BUCKETS:
            base = f'{TOPIC} stars:{bucket}'
            total = query(base).get('total_count', 0)
            before = len(out)
            if total <= CAP:
                fetch_all(base, seen, out)
            else:
                walk(base, EPOCH, today, seen, out)
            print(f'stars:{bucket:8} reported={total:5} collected={len(out) - before:5} running={len(out)}')
        # Search may omit a quiet rename, or show both paths while it catches up.
        out, moves = refresh_names(previous, out)
    if limit:
        out = out[:limit]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    added = aliases.load()
    previous_count = len(added)
    aliases.update(out, previous, added)
    for old, new in moves:
        aliases.record(added, old.replace('/', '__'), new.replace('/', '__'))
    if len(added) > previous_count:
        print(f'aliased {len(added) - previous_count} renamed repos -> {ALIASES}')
    ALIASES.parent.mkdir(parents=True, exist_ok=True)
    ALIASES.write_text(json.dumps(added, ensure_ascii=False, indent=1, sort_keys=True))
    print(f'discovered {len(out)} repos ({mode}) -> {OUT}')


if __name__ == '__main__':
    args = list(sys.argv[1:])
    mode = 'all'
    if args and args[0] in ('all', 'delta', 'renames'):
        mode = args.pop(0)
    limit = int(args[0]) if args and args[0] != 'all' else None
    main(limit, mode)
