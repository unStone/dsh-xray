#!/usr/bin/env python3
"""Enumerate the `dsh-plugin` topic, working around GitHub's 1000-result cap.

GitHub search returns at most 1000 results per query. A full enumeration
(mode `all`) partitions by star buckets and date/timestamp ranges, reusing
page-1 probes and using GraphQL search (with a reserved GraphQL budget for
canonical-name verification) before automatically falling back to
header-paced REST search if the GraphQL budget approaches the reserve or
hits a secondary rate limit.

Mode `delta` searches only repositories pushed recently and merges them into
the committed catalog by node id. Deltas cannot see topic departures, old
repositories that only now gained the topic, or quiet renames. The weekly
full sweep checks canonical repository names via batched GraphQL `nodes(ids:)`
lookups over persistent HTTPS connections; mode `renames` checks the whole
catalog without topic search.

Writes data/repos.json sorted by stars. Requires `GH_TOKEN` / `GITHUB_TOKEN`
or `gh` CLI auth.
"""
import atexit
import collections
import concurrent.futures as cf
import datetime
import email.utils
import http.client
import json
import math
import os
import pathlib
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import quote

import aliases

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'repos.json'
ALIASES = aliases.ALIASES
TOPIC = 'topic:dsh-plugin'
SEARCH_QUERY = f'{TOPIC} archived:false'
STAR_BUCKETS = ['>=100', '20..99', '10..19', '6..9', '4..5', '3', '2', '1', '0']
EPOCH = datetime.date(2008, 1, 1)
PAGE_SLEEP = 2.2          # fallback pacing when gh CLI hides rate-limit headers
CAP = 1000
LOOKUP_BATCH = 100        # max legacy repository() aliases per GraphQL call
NODES_PER_ALIAS = 100     # GitHub GraphQL hard cap per nodes(ids:) field
NODE_LOOKUP_BATCH = 200   # 2x100 nodes(ids:) aliases per 1-point GraphQL call
SEARCH_WORKERS = 6        # bounded concurrency for GraphQL topic search
REFRESH_WORKERS = 6       # bounded concurrency for canonical-name / move batches
GH_FALLBACK_WORKERS = 4
RECENT_WINDOW_DAYS = 365  # initial pivot to clear empty early-epoch years in 1 probe
GRAPHQL_SEARCH_MIN_INTERVAL = 0.2
GRAPHQL_RESERVE_MARGIN = 40
GRAPHQL_SECONDARY_COOLDOWN = 60.0
MAX_WALK_DEPTH = 30
API_HOST = 'api.github.com'
HTTP_TIMEOUT = 60
MAX_HTTP_ATTEMPTS = 5

GRAPHQL_SEARCH_QUERY = """query($q: String!, $cursor: String) {
  search(query: $q, type: REPOSITORY, first: 100, after: $cursor) {
    repositoryCount
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on Repository {
        id
        nameWithOwner
        stargazerCount
        description
        diskUsage
        pushedAt
        isFork
        isArchived
        defaultBranchRef { name }
      }
    }
  }
}"""


class _GraphQLSearchThrottled(Exception):
    """Raised when GraphQL search should yield to REST search."""


def _parse_int(value):
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _parse_retry_after(value, now):
    if not value:
        return None
    text = str(value).strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return max(0.0, dt.timestamp() - now)
    except Exception:
        return None


def _is_graphql_rate_limit(errors):
    for err in errors or ():
        if not isinstance(err, dict):
            continue
        etype = str(err.get('type') or '').upper()
        if etype == 'NOT_FOUND':
            continue
        msg = str(err.get('message') or '').lower()
        if etype == 'RATE_LIMITED':
            return True
        if 'rate limit' in msg or 'secondary rate' in msg or 'abuse detection' in msg:
            return True
    return False


def _is_graphql_transient(errors):
    for err in errors or ():
        if not isinstance(err, dict):
            continue
        etype = str(err.get('type') or '').upper()
        if etype == 'NOT_FOUND':
            continue
        msg = str(err.get('message') or '').lower()
        if etype in ('INTERNAL', 'SERVICE_UNAVAILABLE'):
            return True
        if 'something went wrong' in msg or 'timed out' in msg:
            return True
    return False


class _PoolState:
    def __init__(self):
        self.limit = None
        self.remaining = None
        self.reset = None
        self.pause_until = 0.0
        self.last_request_at = 0.0


class GitHubClient:
    """Thread-safe persistent HTTPS client with per-resource rate-limit pacing."""

    def __init__(self, token, *, host=API_HOST, timeout=HTTP_TIMEOUT,
                 conn_factory=None, time_fn=time.time, monotonic_fn=time.monotonic,
                 sleep_fn=time.sleep):
        self.token = token
        self.host = host
        self.timeout = timeout
        self._conn_factory = conn_factory
        self._time = time_fn
        self._monotonic = monotonic_fn
        self._sleep = sleep_fn
        self._ssl_context = ssl.create_default_context() if conn_factory is None else None
        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._conns = []
        self._state_lock = threading.Lock()
        self._probe_lock = threading.Lock()
        self._rest_search_lock = threading.Lock()
        self._graphql_search_cond = threading.Condition(self._state_lock)
        self._pools = {
            'core': _PoolState(),
            'search': _PoolState(),
            'graphql': _PoolState(),
        }
        self._graphql_search_cooldown_until = 0.0
        self._graphql_search_last_at = 0.0
        self._graphql_search_cap = SEARCH_WORKERS
        self._inflight_graphql_search = 0
        self._graphql_reserve = 0
        self._probed_limits = False
        self.stats = {'graphql_search': 0, 'rest_search': 0, 'graphql_lookup': 0, 'rest_core': 0}

    def close(self):
        with self._conns_lock:
            conns = list(self._conns)
            self._conns.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass

    def _get_conn(self):
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            if self._conn_factory is not None:
                conn = self._conn_factory(self.host, self.timeout)
            else:
                conn = http.client.HTTPSConnection(
                    self.host, timeout=self.timeout, context=self._ssl_context)
            self._local.conn = conn
            with self._conns_lock:
                self._conns.append(conn)
        return conn

    def _drop_conn(self):
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            self._local.conn = None
            try:
                conn.close()
            except Exception:
                pass
            with self._conns_lock:
                try:
                    self._conns.remove(conn)
                except ValueError:
                    pass

    def _headers(self, extra=None):
        headers = {
            'Authorization': f'Bearer {self.token}',
            'User-Agent': 'dsh-xray-discover',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
            'Connection': 'keep-alive',
        }
        if extra:
            headers.update(extra)
        return headers

    def set_graphql_reserve(self, points):
        with self._state_lock:
            self._graphql_reserve = max(0, int(points))

    def probe_rate_limits(self):
        """Fetch /rate_limit (zero rate-limit cost) to seed pool budgets."""
        with self._state_lock:
            self._probed_limits = True
        try:
            data = self.rest_get('rate_limit', pool='core', count_stat=False)
        except Exception:
            return None
        resources = (data or {}).get('resources') or {}
        with self._state_lock:
            for name in ('core', 'search', 'graphql'):
                info = resources.get(name)
                if not isinstance(info, dict):
                    continue
                pool = self._pools[name]
                if info.get('limit') is not None:
                    pool.limit = int(info['limit'])
                if info.get('remaining') is not None:
                    pool.remaining = int(info['remaining'])
                if info.get('reset') is not None:
                    pool.reset = float(info['reset'])
        return resources

    def ensure_rate_limits_probed(self):
        with self._state_lock:
            if (self._probed_limits or self._graphql_reserve <= 0
                    or self._pools['graphql'].remaining is not None):
                return
        with self._probe_lock:
            with self._state_lock:
                should_probe = (not self._probed_limits and self._graphql_reserve > 0
                                and self._pools['graphql'].remaining is None)
                reserve = self._graphql_reserve
            if not should_probe:
                return
            resources = self.probe_rate_limits()
            if resources:
                gql = resources.get('graphql') or {}
                srch = resources.get('search') or {}
                print(f'rate limits: graphql={gql.get("remaining")}/{gql.get("limit")} '
                      f'(reserve={reserve}), search={srch.get("remaining")}/{srch.get("limit")}',
                      flush=True)

    def can_use_graphql_search(self):
        self.ensure_rate_limits_probed()
        now_mono = self._monotonic()
        with self._state_lock:
            if now_mono < self._graphql_search_cooldown_until:
                return False
            pool = self._pools['graphql']
            if (pool.remaining is not None
                    and (pool.remaining - self._inflight_graphql_search) <= self._graphql_reserve):
                return False
            return True

    def _update_pool_headers(self, pool_name, headers):
        limit = _parse_int(headers.get('x-ratelimit-limit'))
        remaining = _parse_int(headers.get('x-ratelimit-remaining'))
        reset = _parse_int(headers.get('x-ratelimit-reset'))
        if limit is None and remaining is None and reset is None:
            return
        with self._state_lock:
            pool = self._pools[pool_name]
            if limit is not None:
                pool.limit = limit
            if reset is not None:
                reset_f = float(reset)
                if pool.reset is None or reset_f > pool.reset:
                    pool.reset = reset_f
                    if remaining is not None:
                        pool.remaining = remaining
                elif reset_f == pool.reset and remaining is not None:
                    pool.remaining = (
                        remaining if pool.remaining is None
                        else min(pool.remaining, remaining)
                    )
            elif remaining is not None:
                pool.remaining = remaining

    def _set_pause(self, pool_name, delay_seconds):
        delay = max(0.0, float(delay_seconds))
        target = self._monotonic() + delay
        with self._state_lock:
            pool = self._pools[pool_name]
            if target > pool.pause_until:
                pool.pause_until = target

    def _wait_pool(self, pool_name):
        waited_reset = None
        while True:
            delay = 0.0
            expected_end = 0.0
            with self._state_lock:
                pool = self._pools[pool_name]
                now_mono = self._monotonic()
                if pool.pause_until > now_mono:
                    delay = pool.pause_until - now_mono
                    expected_end = pool.pause_until
                elif (pool.remaining is not None and pool.remaining <= 1
                      and pool.reset and pool.reset != waited_reset):
                    wait = pool.reset - self._time() + 1.0
                    if wait > 0:
                        delay = wait
                        pool.pause_until = now_mono + wait
                        expected_end = pool.pause_until
                        waited_reset = pool.reset
            if delay <= 0:
                return
            self._sleep(delay)
            with self._state_lock:
                if self._pools[pool_name].pause_until <= expected_end:
                    return

    def _pace_rest_search(self):
        self._wait_pool('search')
        with self._state_lock:
            pool = self._pools['search']
            now_mono = self._monotonic()
            delay = 0.0
            if (pool.remaining is not None and pool.limit is not None
                    and pool.reset is not None and pool.remaining > 1
                    and pool.remaining <= max(pool.limit - 5, 1)
                    and pool.last_request_at > 0.0):
                window_left = max(0.0, pool.reset - self._time() + 0.5)
                interval = min(2.5, window_left / pool.remaining)
                target = pool.last_request_at + interval
                if target > now_mono:
                    delay = target - now_mono
        if delay > 0:
            self._sleep(delay)
        with self._state_lock:
            self._pools['search'].last_request_at = self._monotonic()

    def _acquire_graphql_search_slot(self):
        self.ensure_rate_limits_probed()
        self._wait_pool('graphql')
        with self._graphql_search_cond:
            while True:
                now_mono = self._monotonic()
                if now_mono < self._graphql_search_cooldown_until:
                    raise _GraphQLSearchThrottled('GraphQL search in cooldown')
                pool = self._pools['graphql']
                if (pool.remaining is not None
                        and (pool.remaining - self._inflight_graphql_search) <= self._graphql_reserve):
                    raise _GraphQLSearchThrottled('GraphQL budget reached reserve')
                if self._inflight_graphql_search < self._graphql_search_cap:
                    break
                self._graphql_search_cond.wait(timeout=0.5)
            now_mono = self._monotonic()
            if self._graphql_search_last_at > 0.0:
                slot_at = max(now_mono, self._graphql_search_last_at + GRAPHQL_SEARCH_MIN_INTERVAL)
            else:
                slot_at = now_mono
            self._graphql_search_last_at = slot_at
            self._inflight_graphql_search += 1
            delay = max(0.0, slot_at - now_mono)
        if delay > 0:
            try:
                self._sleep(delay)
            except BaseException:
                self._release_graphql_search_slot()
                raise

    def _release_graphql_search_slot(self):
        with self._graphql_search_cond:
            if self._inflight_graphql_search > 0:
                self._inflight_graphql_search -= 1
            self._graphql_search_cond.notify_all()

    def _trip_graphql_search_cooldown(self, delay):
        with self._graphql_search_cond:
            now_mono = self._monotonic()
            new_cooldown_wave = now_mono >= self._graphql_search_cooldown_until
            self._graphql_search_cooldown_until = max(
                self._graphql_search_cooldown_until,
                now_mono + max(delay, GRAPHQL_SECONDARY_COOLDOWN),
            )
            if new_cooldown_wave:
                self._graphql_search_cap = max(1, self._graphql_search_cap // 2)
            self._graphql_search_cond.notify_all()

    def _request_once(self, method, url_path, body=None, extra_headers=None):
        conn = self._get_conn()
        conn.request(method, url_path, body=body, headers=self._headers(extra_headers))
        resp = conn.getresponse()
        raw = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        if resp.will_close or headers.get('connection', '').lower() == 'close':
            self._drop_conn()
        return resp.status, headers, raw

    def _rate_limit_delay(self, headers, attempt):
        now = self._time()
        retry_after = _parse_retry_after(headers.get('retry-after'), now)
        if retry_after is not None:
            return max(1.0, retry_after + 0.5)
        remaining = _parse_int(headers.get('x-ratelimit-remaining'))
        reset = _parse_int(headers.get('x-ratelimit-reset'))
        if remaining == 0 and reset is not None:
            return max(1.0, reset - now + 1.5)
        return min(120.0, 20.0 * (attempt + 1))

    def rest_get(self, path, *, pool='core', count_stat=True):
        url_path = path if path.startswith('/') else '/' + path
        lock = self._rest_search_lock if pool == 'search' else None
        if lock is not None:
            lock.acquire()
        try:
            failure = ''
            for attempt in range(MAX_HTTP_ATTEMPTS):
                if pool == 'search':
                    self._pace_rest_search()
                else:
                    self._wait_pool(pool)
                try:
                    status, headers, raw = self._request_once('GET', url_path)
                except (http.client.HTTPException, OSError, TimeoutError) as error:
                    self._drop_conn()
                    failure = str(error)
                    if attempt < MAX_HTTP_ATTEMPTS - 1:
                        self._sleep(3.0 * (attempt + 1))
                        continue
                    raise RuntimeError(f'GitHub API {path}: {failure[:200]}') from error

                self._update_pool_headers(pool, headers)
                text = raw.decode('utf-8', errors='replace')
                if status == 200:
                    if count_stat:
                        key = 'rest_search' if pool == 'search' else 'rest_core'
                        with self._state_lock:
                            self.stats[key] += 1
                    return json.loads(text)

                lower = text.lower()
                is_rl = (status == 429 or (status == 403 and (
                    'rate limit' in lower or 'secondary' in lower or 'abuse' in lower
                    or headers.get('retry-after')
                    or _parse_int(headers.get('x-ratelimit-remaining')) == 0
                )))
                failure = f'HTTP {status}: {text.strip()}'
                if is_rl:
                    if attempt < MAX_HTTP_ATTEMPTS - 1:
                        delay = self._rate_limit_delay(headers, attempt)
                        self._set_pause(pool, delay)
                        self._sleep(delay)
                        continue
                    raise RuntimeError(f'GitHub API {path}: {failure[:200]}')
                if status in (500, 502, 503, 504):
                    if attempt < MAX_HTTP_ATTEMPTS - 1:
                        self._sleep(3.0 * (attempt + 1))
                        continue
                    raise RuntimeError(f'GitHub API {path}: {failure[:200]}')
                raise RuntimeError(f'GitHub API {path}: {failure[:200]}')
            raise RuntimeError(f'GitHub API {path}: {failure[:200]}')
        finally:
            if lock is not None:
                lock.release()

    def graphql_post(self, query_str, variables=None, *, is_search=False):
        payload_dict = {'query': query_str}
        if variables is not None:
            payload_dict['variables'] = variables
        body = json.dumps(payload_dict).encode('utf-8')
        extra = {'Content-Type': 'application/json'}
        failure = ''
        for attempt in range(MAX_HTTP_ATTEMPTS):
            retry_sleep = None
            slot_held = False
            try:
                if is_search:
                    self._acquire_graphql_search_slot()
                    slot_held = True
                else:
                    self._wait_pool('graphql')
                try:
                    status, headers, raw = self._request_once('POST', '/graphql', body=body, extra_headers=extra)
                except (http.client.HTTPException, OSError, TimeoutError) as error:
                    self._drop_conn()
                    failure = str(error)
                    if attempt < MAX_HTTP_ATTEMPTS - 1:
                        retry_sleep = 5.0 * (attempt + 1)
                    elif is_search:
                        raise _GraphQLSearchThrottled(failure) from error
                    else:
                        raise RuntimeError(f'GitHub GraphQL request failed: {failure[:200]}') from error
                else:
                    self._update_pool_headers('graphql', headers)
                    text = raw.decode('utf-8', errors='replace')

                    if status == 200:
                        try:
                            parsed = json.loads(text)
                        except json.JSONDecodeError as error:
                            if attempt < MAX_HTTP_ATTEMPTS - 1:
                                retry_sleep = 5.0 * (attempt + 1)
                            elif is_search:
                                raise _GraphQLSearchThrottled('invalid JSON') from error
                            else:
                                raise RuntimeError('GitHub repository lookup failed: invalid JSON') from error
                        else:
                            errors = parsed.get('errors') or []
                            if _is_graphql_rate_limit(errors):
                                delay = self._rate_limit_delay(headers, attempt)
                                if is_search:
                                    self._trip_graphql_search_cooldown(delay)
                                    raise _GraphQLSearchThrottled('GraphQL rate limit')
                                if attempt < MAX_HTTP_ATTEMPTS - 1:
                                    self._set_pause('graphql', delay)
                                    retry_sleep = delay
                                else:
                                    raise RuntimeError(f'GitHub repository lookup failed: {errors[0]}')
                            elif _is_graphql_transient(errors):
                                if attempt < MAX_HTTP_ATTEMPTS - 1:
                                    retry_sleep = 5.0 * (attempt + 1)
                                elif is_search:
                                    raise _GraphQLSearchThrottled(str(errors[0]))
                                else:
                                    stat_key = 'graphql_lookup'
                                    with self._state_lock:
                                        self.stats[stat_key] += 1
                                    return parsed
                            else:
                                stat_key = 'graphql_search' if is_search else 'graphql_lookup'
                                with self._state_lock:
                                    self.stats[stat_key] += 1
                                return parsed
                    else:
                        lower = text.lower()
                        is_rl = (status == 429 or (status == 403 and (
                            'rate limit' in lower or 'secondary' in lower or 'abuse' in lower
                            or headers.get('retry-after')
                            or _parse_int(headers.get('x-ratelimit-remaining')) == 0
                        )))
                        failure = f'HTTP {status}: {text.strip()}'
                        if is_rl:
                            delay = self._rate_limit_delay(headers, attempt)
                            if is_search:
                                self._trip_graphql_search_cooldown(delay)
                                raise _GraphQLSearchThrottled(failure)
                            if attempt < MAX_HTTP_ATTEMPTS - 1:
                                self._set_pause('graphql', delay)
                                retry_sleep = delay
                            else:
                                raise RuntimeError(f'GitHub GraphQL rate limit: {failure[:200]}')
                        elif status in (500, 502, 503, 504):
                            if attempt < MAX_HTTP_ATTEMPTS - 1:
                                retry_sleep = 5.0 * (attempt + 1)
                            elif is_search:
                                raise _GraphQLSearchThrottled(failure)
                            else:
                                raise RuntimeError(f'GitHub GraphQL failed: {failure[:200]}')
                        else:
                            raise RuntimeError(f'GitHub GraphQL failed: {failure[:200]}')
            finally:
                if slot_held:
                    self._release_graphql_search_slot()

            if retry_sleep is not None:
                self._sleep(retry_sleep)
        raise RuntimeError(f'GitHub GraphQL failed: {failure[:200]}')


_CLIENT_LOCK = threading.Lock()
_GH_SEARCH_LOCK = threading.Lock()
_CLIENT = None
_CLIENT_TOKEN = None
_CLIENT_SOURCE = None
_ALLOW_GH_AUTH = False
_GRAPHQL_RESERVE = 0


def _env_token():
    token = (os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN') or '').strip()
    return token or None


def _try_gh_auth_token():
    """Resolve a token once from `gh auth token` for local interactive runs."""
    try:
        r = subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True, timeout=10)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    lines = [line.strip() for line in r.stdout.splitlines() if line.strip()]
    if len(lines) != 1 or any(ch in lines[0] for ch in (' ', '{', '"')):
        return None
    return lines[0]


def get_client(allow_gh_auth=None):
    """Return the shared persistent HTTPS client, or None when using `gh` fallback."""
    global _CLIENT, _CLIENT_TOKEN, _CLIENT_SOURCE
    if allow_gh_auth is None:
        allow_gh_auth = _ALLOW_GH_AUTH
    token = _env_token()
    with _CLIENT_LOCK:
        if _CLIENT is not None and _CLIENT_SOURCE == 'injected':
            if _GRAPHQL_RESERVE:
                _CLIENT.set_graphql_reserve(_GRAPHQL_RESERVE)
            return _CLIENT
        if token is not None:
            if _CLIENT is None or _CLIENT_TOKEN != token or _CLIENT_SOURCE != 'env':
                if _CLIENT is not None:
                    _CLIENT.close()
                _CLIENT = GitHubClient(token)
                _CLIENT_TOKEN = token
                _CLIENT_SOURCE = 'env'
            if _GRAPHQL_RESERVE:
                _CLIENT.set_graphql_reserve(_GRAPHQL_RESERVE)
            return _CLIENT
        if allow_gh_auth:
            if _CLIENT is not None and _CLIENT_SOURCE == 'gh_auth':
                if _GRAPHQL_RESERVE:
                    _CLIENT.set_graphql_reserve(_GRAPHQL_RESERVE)
                return _CLIENT
            gh_token = _try_gh_auth_token()
            if gh_token is not None:
                if _CLIENT is not None:
                    _CLIENT.close()
                _CLIENT = GitHubClient(gh_token)
                _CLIENT_TOKEN = gh_token
                _CLIENT_SOURCE = 'gh_auth'
                if _GRAPHQL_RESERVE:
                    _CLIENT.set_graphql_reserve(_GRAPHQL_RESERVE)
                return _CLIENT
        return None


def reset_client(client=None):
    """Close and replace the module-level client (primarily for tests)."""
    global _CLIENT, _CLIENT_TOKEN, _CLIENT_SOURCE
    with _CLIENT_LOCK:
        if _CLIENT is not None and _CLIENT is not client:
            _CLIENT.close()
        _CLIENT = client
        _CLIENT_TOKEN = client.token if client is not None else None
        _CLIENT_SOURCE = 'injected' if client is not None else None


atexit.register(reset_client)


def _gh_rest_json(path):
    failure = ''
    for attempt in range(4):
        r = subprocess.run(['gh', 'api', path], capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        failure = r.stderr.strip()
        if attempt < 3:
            time.sleep(20 * (attempt + 1) if 'rate limit' in failure.lower() else 3)
    raise RuntimeError(f'GitHub API {path}: {failure[:200]}')


def gh_json(path, pool='core'):
    client = get_client()
    if client is not None:
        return client.rest_get(path, pool=pool)
    return _gh_rest_json(path)


def _rest_search_page(q, page=1):
    path = f'search/repositories?q={quote(q)}&sort=stars&order=desc&per_page=100&page={page}'
    client = get_client()
    if client is not None:
        return client.rest_get(path, pool='search')
    with _GH_SEARCH_LOCK:
        time.sleep(PAGE_SLEEP)
        return _gh_rest_json(path)


def _normalize_graphql_search(payload):
    data = payload.get('data')
    if not isinstance(data, dict) or not isinstance(data.get('search'), dict):
        raise _GraphQLSearchThrottled(f'unexpected GraphQL search response: {payload.get("errors")}')
    search = data['search']
    page_info = search.get('pageInfo') or {}
    items = []
    for node in search.get('nodes') or ():
        if not isinstance(node, dict) or not node.get('nameWithOwner'):
            continue
        branch_ref = node.get('defaultBranchRef')
        items.append({
            'full_name': node['nameWithOwner'],
            'node_id': node.get('id'),
            'stargazers_count': node.get('stargazerCount', 0),
            'description': node.get('description'),
            'size': node.get('diskUsage') or 0,
            'pushed_at': node.get('pushedAt'),
            'default_branch': branch_ref.get('name') if isinstance(branch_ref, dict) else None,
            'fork': bool(node.get('isFork')),
            'archived': bool(node.get('isArchived')),
        })
    return {
        'total_count': search.get('repositoryCount', 0),
        'items': items,
        '_engine': 'graphql',
        '_cursor': page_info.get('endCursor'),
        '_has_next': bool(page_info.get('hasNextPage')),
    }


def _try_graphql_search(q, cursor=None):
    client = get_client()
    if client is None or not client.can_use_graphql_search():
        return None
    gql_q = q if 'sort:' in q else f'{q} sort:stars-desc'
    try:
        payload = client.graphql_post(
            GRAPHQL_SEARCH_QUERY, {'q': gql_q, 'cursor': cursor}, is_search=True)
        return _normalize_graphql_search(payload)
    except _GraphQLSearchThrottled:
        return None


def query(q, page=1):
    if page == 1:
        gql = _try_graphql_search(q, cursor=None)
        if gql is not None:
            return gql
    return _rest_search_page(q, page)


def catalog_entry(repo):
    return {
        'full_name': repo['full_name'], 'node_id': repo['node_id'],
        'stars': repo['stargazers_count'], 'description': (repo.get('description') or '')[:200],
        'size_kb': repo.get('size', 0), 'pushed_at': repo.get('pushed_at'),
        'default_branch': repo.get('default_branch'),
    }


def _gh_graphql_query(query_str, variables=None):
    payload = {'query': query_str}
    if variables is not None:
        payload['variables'] = variables
    body = json.dumps(payload)
    command = ['gh', 'api', 'graphql', '--input', '-']
    for attempt in range(4):
        try:
            result = subprocess.run(command, input=body, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as error:
            if attempt == 3:
                raise RuntimeError('GitHub repository lookup timed out after four attempts') from error
        else:
            error_text = result.stderr.strip().lower()
            if attempt == 3 or not any(term in error_text for term in (
                    'rate limit', 'eof', 'http 502', 'http 503', 'http 504')):
                return result
        time.sleep(20 * (attempt + 1))


def repository_query(fields):
    """Legacy wrapper retained for callers/tests issuing raw aliased queries."""
    query_str = '{ ' + ' '.join(fields) + ' }'
    client = get_client()
    if client is not None:
        payload = client.graphql_post(query_str)
        return subprocess.CompletedProcess(
            ['https', '/graphql'], 0, stdout=json.dumps(payload), stderr='')
    return _gh_graphql_query(query_str)


def _execute_graphql_lookup(query_str, variables=None):
    client = get_client()
    if client is not None:
        return client.graphql_post(query_str, variables), 0, ''
    result = _gh_graphql_query(query_str, variables)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f'GitHub repository lookup failed: {result.stderr.strip()}') from error
    return payload, result.returncode, result.stderr.strip()


def canonical_names(repos):
    """Find moves even when repository search still returns the previous name.

    Repositories carrying a `node_id` are resolved in bulk via GraphQL
    `nodes(ids:)` (up to 100 IDs per alias); legacy entries without a `node_id`
    fall back to aliased `repository(owner, name, followRenames: true)`.
    """
    if not repos:
        return []

    id_items = []
    name_items = []
    for index, repo in enumerate(repos):
        if repo.get('node_id'):
            id_items.append((index, repo))
        else:
            name_items.append((index, repo))

    var_decls = []
    variables = {}
    fields = []
    node_groups = {}
    for group_idx, offset in enumerate(range(0, len(id_items), NODES_PER_ALIAS)):
        chunk = id_items[offset:offset + NODES_PER_ALIAS]
        alias = f'b{group_idx}'
        var_name = f'ids{group_idx}'
        var_decls.append(f'${var_name}: [ID!]!')
        variables[var_name] = [repo['node_id'] for _, repo in chunk]
        fields.append(f'{alias}: nodes(ids: ${var_name}) {{ ... on Repository {{ id nameWithOwner }} }}')
        node_groups[alias] = chunk

    name_aliases = {}
    for index, repo in name_items:
        owner, name = repo['full_name'].split('/')
        alias = f'r{index}'
        fields.append(
            f'{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}, '
            'followRenames: true) { id nameWithOwner }'
        )
        name_aliases[alias] = (index, repo)

    if var_decls:
        query_str = f'query({", ".join(var_decls)}) {{ {" ".join(fields)} }}'
    else:
        query_str = '{ ' + ' '.join(fields) + ' }'

    payload, returncode, stderr = _execute_graphql_lookup(query_str, variables or None)
    data = payload.get('data')
    if not isinstance(data, dict):
        raise RuntimeError(f'GitHub repository lookup failed: {payload.get("errors") or stderr}')

    expected = set(node_groups) | set(name_aliases)
    if set(data) != expected:
        raise RuntimeError(f'GitHub repository lookup incomplete: {stderr or sorted(expected ^ set(data))}')
    for alias, chunk in node_groups.items():
        if not isinstance(data[alias], list) or len(data[alias]) != len(chunk):
            raise RuntimeError(f'GitHub repository lookup incomplete for {alias}')

    errors = payload.get('errors') or []
    missing_repos = set()
    missing_nodes = set()
    for error in errors:
        path = error.get('path') or []
        if error.get('type') != 'NOT_FOUND':
            raise RuntimeError(f'GitHub repository lookup failed: {error}')
        if len(path) == 2 and path[0] in node_groups:
            pos = path[1]
            if not isinstance(pos, int) or not (0 <= pos < len(data[path[0]])) or data[path[0]][pos] is not None:
                raise RuntimeError(f'GitHub repository lookup failed: {error}')
            missing_nodes.add((path[0], pos))
        elif len(path) == 1 and path[0] in name_aliases and data[path[0]] is None:
            missing_repos.add(path[0])
        else:
            raise RuntimeError(f'GitHub repository lookup failed: {error}')

    if returncode and not (missing_repos or missing_nodes):
        raise RuntimeError(f'GitHub repository lookup incomplete: {stderr}')

    indexed_moves = []
    for alias, chunk in node_groups.items():
        results = data[alias]
        for pos, (index, repo) in enumerate(chunk):
            found = results[pos]
            if found is None:
                # Deleted (NOT_FOUND) or made private (null without error).
                continue
            if (not isinstance(found, dict)
                    or not found.get('id')
                    or not found.get('nameWithOwner')
                    or found['id'] != repo['node_id']):
                raise RuntimeError(
                    f'GitHub repository lookup returned an unexpected identity '
                    f'for {repo["full_name"]}: {found}')
            canonical = found['nameWithOwner']
            if canonical != repo['full_name']:
                indexed_moves.append((index, (repo['full_name'], canonical, found['id'])))

    for alias, (index, repo) in name_aliases.items():
        if alias in missing_repos:
            continue
        found = data[alias]
        if not isinstance(found, dict) or not found.get('id') or not found.get('nameWithOwner'):
            raise RuntimeError(
                f'GitHub repository lookup returned an unexpected identity '
                f'for {repo["full_name"]}: {found}')
        canonical = found['nameWithOwner']
        if canonical != repo['full_name']:
            indexed_moves.append((index, (repo['full_name'], canonical, found['id'])))

    indexed_moves.sort(key=lambda pair: pair[0])
    return [move for _, move in indexed_moves]


def estimate_refresh_points(candidates):
    """Conservative GraphQL point budget to reserve for refresh_names()."""
    if not candidates:
        return 0
    with_id = sum(1 for repo in candidates if repo.get('node_id'))
    without_id = len(candidates) - with_id
    return (math.ceil(with_id / NODE_LOOKUP_BATCH)
            + math.ceil(without_id / LOOKUP_BATCH)
            + GRAPHQL_RESERVE_MARGIN)


def _plan_refresh_batches(candidates, catalog):
    """Deduplicate candidates, enrich legacy entries with known node_ids, and batch."""
    catalog_ids = {repo['full_name']: repo['node_id']
                   for repo in catalog if repo.get('node_id')}
    targets = []
    seen = set()
    for repo in candidates:
        full_name = repo['full_name']
        node_id = repo.get('node_id') or catalog_ids.get(full_name)
        key = (node_id, full_name)
        if key in seen:
            continue
        seen.add(key)
        if node_id and not repo.get('node_id'):
            targets.append({'full_name': full_name, 'node_id': node_id})
        else:
            targets.append(repo)

    if not targets:
        return []
    if len(targets) <= LOOKUP_BATCH:
        return [targets]

    with_id = [repo for repo in targets if repo.get('node_id')]
    without_id = [repo for repo in targets if not repo.get('node_id')]
    batches = [with_id[offset:offset + NODE_LOOKUP_BATCH]
               for offset in range(0, len(with_id), NODE_LOOKUP_BATCH)]
    batches.extend(without_id[offset:offset + LOOKUP_BATCH]
                   for offset in range(0, len(without_id), LOOKUP_BATCH))
    return batches


def refresh_names(candidates, catalog, workers=None):
    batches = _plan_refresh_batches(candidates, catalog)
    if not batches:
        return apply_moves(catalog, [])

    total = sum(len(batch) for batch in batches)
    if workers is None:
        workers = (REFRESH_WORKERS if (_CLIENT is not None or _env_token() is not None)
                   else GH_FALLBACK_WORKERS)
    workers = max(1, min(workers, len(batches)))

    batch_results = [None] * len(batches)
    if workers == 1 or len(batches) == 1:
        checked = 0
        for idx, batch in enumerate(batches):
            batch_results[idx] = canonical_names(batch)
            checked += len(batch)
            if (idx + 1) % 25 == 0 or idx + 1 == len(batches):
                if len(batches) > 1:
                    print(f'checked {checked}/{total} repository names', flush=True)
    else:
        checked = 0
        completed = 0
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(canonical_names, batch): (idx, len(batch))
                for idx, batch in enumerate(batches)
            }
            for future in cf.as_completed(futures):
                idx, size = futures[future]
                try:
                    batch_results[idx] = future.result()
                except Exception:
                    for pending in futures:
                        pending.cancel()
                    raise
                checked += size
                completed += 1
                if completed % 25 == 0 or completed == len(batches):
                    print(f'checked {checked}/{total} repository names', flush=True)

    moves = []
    seen_moves = set()
    for part in batch_results:
        for move in part or ():
            if move not in seen_moves:
                seen_moves.add(move)
                moves.append(move)
    return apply_moves(catalog, moves)


def apply_moves(catalog, moves, workers=None):
    by_name = {repo['full_name']: repo for repo in catalog}
    unique_moves = []
    seen_moves = set()
    for old, canonical, node_id in moves:
        key = (old, canonical, node_id)
        if key not in seen_moves:
            seen_moves.add(key)
            unique_moves.append(key)

    if not unique_moves:
        return sorted(by_name.values(), key=lambda repo: (-repo['stars'], repo['full_name'])), []

    if workers is None:
        workers = (REFRESH_WORKERS if (_CLIENT is not None or _env_token() is not None)
                   else GH_FALLBACK_WORKERS)
    workers = max(1, min(workers, len(unique_moves)))

    if workers == 1 or len(unique_moves) == 1:
        fetched = [gh_json(f'repos/{quote(canonical)}') for _, canonical, _ in unique_moves]
    else:
        fetched = [None] * len(unique_moves)
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(gh_json, f'repos/{quote(canonical)}'): idx
                for idx, (_, canonical, _) in enumerate(unique_moves)
            }
            for future in cf.as_completed(futures):
                idx = futures[future]
                try:
                    fetched[idx] = future.result()
                except Exception:
                    for pending in futures:
                        pending.cancel()
                    raise

    updates = {}
    confirmed = []
    for (old, canonical, node_id), repo in zip(unique_moves, fetched):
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
    return sorted(by_name.values(), key=lambda repo: (-repo['stars'], repo['full_name'])), confirmed


def _collect_items(items, seen, out):
    for r in items:
        if r['full_name'] in seen or r.get('fork') or r.get('archived'):
            continue
        seen.add(r['full_name'])
        out.append(catalog_entry(r))


def fetch_all(q, seen, out, first_page=None):
    """Pull every page of a query known to be under the result cap."""
    data = first_page if first_page is not None else query(q, 1)
    items = data.get('items', [])
    _collect_items(items, seen, out)

    if data.get('_engine') == 'graphql':
        page = 1
        while page < 10 and data.get('_has_next') and data.get('_cursor'):
            next_data = _try_graphql_search(q, cursor=data['_cursor'])
            if next_data is None:
                # GraphQL budget hit reserve or secondary rate limit mid-window:
                # resume via REST search overlapping the previous page so rank
                # drift across the switch cannot skip a repository.
                for rest_page in range(max(1, page), 11):
                    rest_data = _rest_search_page(q, rest_page)
                    rest_items = rest_data.get('items', [])
                    _collect_items(rest_items, seen, out)
                    rest_total = rest_data.get('total_count')
                    if len(rest_items) < 100 or (
                            not rest_data.get('incomplete_results')
                            and rest_total is not None
                            and rest_page * 100 >= rest_total):
                        return
                return
            data = next_data
            page += 1
            _collect_items(data.get('items', []), seen, out)
        return

    total = data.get('total_count')
    if len(items) < 100 or (
            not data.get('incomplete_results')
            and total is not None and total <= 100):
        return
    for page in range(2, 11):
        data = query(q, page)
        items = data.get('items', [])
        _collect_items(items, seen, out)
        total = data.get('total_count', total)
        if len(items) < 100 or (
                not data.get('incomplete_results')
                and total is not None and page * 100 >= total):
            return


def _parse_bound(bound):
    if isinstance(bound, datetime.datetime):
        return bound
    if isinstance(bound, datetime.date):
        return bound
    text = str(bound)
    if 'T' in text:
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        return datetime.datetime.fromisoformat(text)
    return datetime.date.fromisoformat(text)


def _format_bound(bound):
    if isinstance(bound, datetime.datetime):
        utc = bound.astimezone(datetime.timezone.utc) if bound.tzinfo else bound
        return utc.strftime('%Y-%m-%dT%H:%M:%SZ')
    if isinstance(bound, datetime.date):
        return bound.isoformat()
    return str(bound)


def _split_bounds(lo, hi, *, depth=0):
    """Split [lo, hi] into two disjoint contiguous sub-ranges, or None if atomic.

    When splitting the initial full-history window starting at EPOCH, first
    peel off [EPOCH .. hi - RECENT_WINDOW_DAYS - 1] so empty historical years
    are confirmed in a single probe instead of 4-5 empty bisections. If that
    historical slice ever exceeds CAP, subsequent splits fall back to O(log N)
    midpoint halving with zero loss of completeness.
    """
    lo_v, hi_v = _parse_bound(lo), _parse_bound(hi)
    if isinstance(lo_v, datetime.datetime) or isinstance(hi_v, datetime.datetime):
        if not isinstance(lo_v, datetime.datetime):
            lo_v = datetime.datetime(lo_v.year, lo_v.month, lo_v.day, 0, 0, 0, tzinfo=datetime.timezone.utc)
        if not isinstance(hi_v, datetime.datetime):
            hi_v = datetime.datetime(hi_v.year, hi_v.month, hi_v.day, 23, 59, 59, tzinfo=datetime.timezone.utc)
        span_secs = int((hi_v - lo_v).total_seconds())
        if span_secs <= 0:
            return None
        mid = lo_v + datetime.timedelta(seconds=span_secs // 2)
        return (lo_v, mid), (mid + datetime.timedelta(seconds=1), hi_v)

    span_days = (hi_v - lo_v).days
    if span_days <= 0:
        # Single day exceeded CAP: refine into UTC timestamp halves.
        day_start = datetime.datetime(lo_v.year, lo_v.month, lo_v.day, 0, 0, 0, tzinfo=datetime.timezone.utc)
        day_end = datetime.datetime(lo_v.year, lo_v.month, lo_v.day, 23, 59, 59, tzinfo=datetime.timezone.utc)
        mid = day_start + datetime.timedelta(seconds=(24 * 3600 - 1) // 2)
        return (day_start, mid), (mid + datetime.timedelta(seconds=1), day_end)

    if depth == 0 and lo_v == EPOCH and span_days > RECENT_WINDOW_DAYS + 30:
        pivot = hi_v - datetime.timedelta(days=RECENT_WINDOW_DAYS)
        return (lo_v, pivot - datetime.timedelta(days=1)), (pivot, hi_v)

    mid = lo_v + datetime.timedelta(days=span_days // 2)
    return (lo_v, mid), (mid + datetime.timedelta(days=1), hi_v)


def _execute_search_task(task):
    kind = task[0]
    if kind == 'bucket':
        _, bucket_idx, base_q, lo, hi, field = task
        first = query(base_q, 1)
        total = first.get('total_count', 0)
        if total == 0:
            return ('bucket_empty', bucket_idx, total)
        if total <= CAP:
            local_out = []
            fetch_all(base_q, set(), local_out, first_page=first)
            return ('bucket_leaf', bucket_idx, total, local_out)
        children = _split_bounds(lo, hi, depth=0)
        if children is None:
            print(f'  ! {base_q} has {total} (>cap) and cannot split further; taking first {CAP}',
                  flush=True)
            local_out = []
            fetch_all(base_q, set(), local_out, first_page=first)
            return ('bucket_leaf', bucket_idx, total, local_out)
        next_tasks = [
            ('window', bucket_idx, base_q, c_lo, c_hi, 1, field)
            for c_lo, c_hi in children
        ]
        return ('bucket_split', bucket_idx, total, next_tasks)

    _, bucket_idx, base_q, lo, hi, depth, field = task
    lo_str, hi_str = _format_bound(lo), _format_bound(hi)
    q = f'{base_q} {field}:{lo_str}..{hi_str}'
    first = query(q, 1)
    total = first.get('total_count', 0)
    if total == 0:
        return ('window_leaf', bucket_idx, [])
    if total <= CAP or depth >= MAX_WALK_DEPTH:
        if total > CAP:
            print(f'  ! {q} has {total} (>cap) and cannot split further; taking first {CAP}',
                  flush=True)
        local_out = []
        fetch_all(q, set(), local_out, first_page=first)
        return ('window_leaf', bucket_idx, local_out)
    children = _split_bounds(lo, hi, depth=depth)
    if children is None:
        print(f'  ! {q} has {total} (>cap) and cannot split further; taking first {CAP}',
              flush=True)
        local_out = []
        fetch_all(q, set(), local_out, first_page=first)
        return ('window_leaf', bucket_idx, local_out)
    next_tasks = [
        ('window', bucket_idx, base_q, c_lo, c_hi, depth + 1, field)
        for c_lo, c_hi in children
    ]
    return ('window_split', bucket_idx, next_tasks)


def _run_search_queue(initial_tasks, seen, out, workers=1, *, on_bucket_done=None):
    """Run search buckets and dynamic date splits through a shared worker queue."""
    if not initial_tasks:
        return
    reported = {}
    collected = {}
    pending = {}
    for task in initial_tasks:
        bidx = task[1]
        pending[bidx] = pending.get(bidx, 0) + 1
        collected.setdefault(bidx, 0)

    def absorb(bidx, items):
        added = 0
        for entry in items:
            name = entry['full_name']
            if name in seen:
                continue
            seen.add(name)
            out.append(entry)
            added += 1
        collected[bidx] = collected.get(bidx, 0) + added

    def complete_task(bidx):
        pending[bidx] -= 1
        if pending[bidx] == 0 and on_bucket_done is not None:
            on_bucket_done(bidx, reported.get(bidx, 0), collected.get(bidx, 0), len(out))

    pending_queue = collections.deque(initial_tasks)
    if workers <= 1:
        while pending_queue:
            result = _execute_search_task(pending_queue.popleft())
            kind, bidx = result[0], result[1]
            if kind == 'bucket_empty':
                reported[bidx] = result[2]
            elif kind == 'bucket_leaf':
                reported[bidx] = result[2]
                absorb(bidx, result[3])
            elif kind == 'bucket_split':
                reported[bidx] = result[2]
                next_tasks = result[3]
                pending[bidx] += len(next_tasks)
                for child in reversed(next_tasks):
                    pending_queue.appendleft(child)
            elif kind == 'window_leaf':
                absorb(bidx, result[2])
            elif kind == 'window_split':
                next_tasks = result[2]
                pending[bidx] += len(next_tasks)
                for child in reversed(next_tasks):
                    pending_queue.appendleft(child)
            complete_task(bidx)
        return

    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        in_flight = set()
        try:
            while pending_queue or in_flight:
                while pending_queue and len(in_flight) < workers:
                    in_flight.add(pool.submit(_execute_search_task, pending_queue.popleft()))
                done, in_flight = cf.wait(in_flight, return_when=cf.FIRST_COMPLETED)
                for future in done:
                    result = future.result()
                    kind, bidx = result[0], result[1]
                    if kind == 'bucket_empty':
                        reported[bidx] = result[2]
                    elif kind == 'bucket_leaf':
                        reported[bidx] = result[2]
                        absorb(bidx, result[3])
                    elif kind == 'bucket_split':
                        reported[bidx] = result[2]
                        next_tasks = result[3]
                        pending[bidx] += len(next_tasks)
                        for child in reversed(next_tasks):
                            pending_queue.appendleft(child)
                    elif kind == 'window_leaf':
                        absorb(bidx, result[2])
                    elif kind == 'window_split':
                        next_tasks = result[2]
                        pending[bidx] += len(next_tasks)
                        for child in reversed(next_tasks):
                            pending_queue.appendleft(child)
                    complete_task(bidx)
        except Exception:
            pending_queue.clear()
            for pending_future in in_flight:
                pending_future.cancel()
            raise


def _discover_buckets(search_q, today, seen, out, workers=None):
    if workers is None:
        workers = SEARCH_WORKERS
    # Submit largest buckets (stars:0, stars:1) first so their date splits
    # fan out across all workers immediately instead of tail-straggling.
    initial_tasks = [
        ('bucket', idx, f'{search_q} stars:{bucket}', EPOCH, today, 'created')
        for idx, bucket in reversed(list(enumerate(STAR_BUCKETS)))
    ]

    def log_bucket(idx, total, got, running):
        bucket = STAR_BUCKETS[idx]
        print(f'stars:{bucket:8} reported={total:5} collected={got:5} running={running}',
              flush=True)

    _run_search_queue(initial_tasks, seen, out, workers=workers, on_bucket_done=log_bucket)


def _discover_delta(search_q, start_day, end_day, seen, out, workers=None):
    if workers is None:
        workers = SEARCH_WORKERS
    # Seed one window per calendar day so delta fans out across workers at t=0
    # instead of burning serial probe rounds splitting the multi-day span.
    days = max(0, (end_day - start_day).days)
    initial_tasks = [
        ('window', idx, search_q, start_day + datetime.timedelta(days=idx),
         start_day + datetime.timedelta(days=idx), 0, 'pushed')
        for idx in range(days + 1)
    ]
    _run_search_queue(initial_tasks, seen, out, workers=workers)


def walk(base_q, lo, hi, seen, out, depth=0, field='created', known_over_cap=False, workers=1):
    """Enumerate base_q within [lo, hi] on a date/datetime field, halving while over the cap."""
    if workers > 1:
        if known_over_cap:
            children = _split_bounds(lo, hi, depth=depth)
            if children is None:
                tasks = [('window', 0, base_q, lo, hi, depth, field)]
            else:
                tasks = [('window', 0, base_q, c_lo, c_hi, depth + 1, field)
                         for c_lo, c_hi in children]
        else:
            tasks = [('window', 0, base_q, lo, hi, depth, field)]
        _run_search_queue(tasks, seen, out, workers=workers)
        return

    lo_str, hi_str = _format_bound(lo), _format_bound(hi)
    q = f'{base_q} {field}:{lo_str}..{hi_str}'
    data = None
    if not known_over_cap:
        data = query(q, 1)
        total = data.get('total_count', 0)
        if total == 0:
            return
        if total <= CAP or depth >= MAX_WALK_DEPTH:
            if total > CAP:
                print(f'  ! {q} has {total} (>cap) and cannot split further; taking first {CAP}',
                      flush=True)
            fetch_all(q, seen, out, first_page=data)
            return

    children = _split_bounds(lo, hi, depth=depth)
    if children is None:
        if data is None:
            data = query(q, 1)
        print(f'  ! {q} has {data.get("total_count", 0)} (>cap) and cannot split further; '
              f'taking first {CAP}', flush=True)
        fetch_all(q, seen, out, first_page=data)
        return

    for c_lo, c_hi in children:
        walk(base_q, c_lo, c_hi, seen, out, depth + 1, field=field)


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
    global _ALLOW_GH_AUTH, _GRAPHQL_RESERVE
    today = datetime.date.today()
    # The catalog on disk is the previous run's view; the node-id diff against
    # it is what records renames while they are still fresh.
    try:
        previous = json.loads(OUT.read_text())
    except FileNotFoundError:
        previous = []

    prev_allow, prev_reserve = _ALLOW_GH_AUTH, _GRAPHQL_RESERVE
    _ALLOW_GH_AUTH = True
    _GRAPHQL_RESERVE = estimate_refresh_points(previous) if mode == 'all' else 0
    try:
        moves = []
        if mode == 'delta':
            # A repo that merely changed name without pushing is invisible here;
            # the weekly full sweep picks those renames up. The catalog is copied
            # (rather than reusing `previous`) because merge() mutates its entries
            # in place, and `previous` must stay the untouched pre-merge view for
            # the node-id rename diff below.
            catalog = [repo.copy() for repo in previous]
            updates = []
            _discover_delta(
                SEARCH_QUERY, today - datetime.timedelta(days=2), today,
                set(), updates, workers=SEARCH_WORKERS)
            out = merge(catalog, updates)
            print(f'delta: {len(updates)} pushed repo(s) merged into {len(out)}', flush=True)
        elif mode == 'renames':
            out, moves = refresh_names(previous, previous)
        else:
            seen, out = set(), []
            _discover_buckets(SEARCH_QUERY, today, seen, out, workers=SEARCH_WORKERS)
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
            print(f'aliased {len(added) - previous_count} renamed repos -> {ALIASES}', flush=True)
        ALIASES.parent.mkdir(parents=True, exist_ok=True)
        ALIASES.write_text(json.dumps(added, ensure_ascii=False, indent=1, sort_keys=True))
        if _CLIENT is not None and any(_CLIENT.stats.values()):
            print(f'api calls: {_CLIENT.stats}', flush=True)
        print(f'discovered {len(out)} repos ({mode}) -> {OUT}', flush=True)
    finally:
        _ALLOW_GH_AUTH = prev_allow
        _GRAPHQL_RESERVE = prev_reserve


if __name__ == '__main__':
    args = list(sys.argv[1:])
    mode = 'all'
    if args and args[0] in ('all', 'delta', 'renames'):
        mode = args.pop(0)
    limit = int(args[0]) if args and args[0] != 'all' else None
    main(limit, mode)
