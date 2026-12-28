import atexit
import json
import os
import pathlib
import selectors
import subprocess
import threading
import time
import uuid
import weakref

ROOT = pathlib.Path(__file__).resolve().parent.parent
TIMEOUT = 90
RECYCLE_AFTER = 300      # analyses per node process; caps RSS growth over a day
STDERR_LIMIT = 8192      # bounded stderr tail per worker to prevent 64 KiB pipe deadlocks
LOCAL = threading.local()

_LIVE_LOCK = threading.Lock()
_LIVE_WORKERS = weakref.WeakSet()
_POOL_LOCK = threading.Lock()
_POOL = None
_MAX_WORKERS = None


class AnalysisRuntimeError(RuntimeError):
    pass


class AnalysisTimeoutError(AnalysisRuntimeError):
    pass


class RepositoryAnalysisError(ValueError):
    pass


def _drain_stderr(stream, tail, lock):
    """Continuously drain worker stderr into a bounded ring buffer.

    A persistent worker serves up to RECYCLE_AFTER requests; if libraries emit
    warnings over time and nobody reads stderr, the 64 KiB OS pipe fills up and
    deadlocks Node mid-request. Keeping the latest STDERR_LIMIT bytes avoids
    the deadlock while preserving crash diagnostics.
    """
    try:
        fd = stream.fileno()
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            with lock:
                tail.extend(chunk)
                if len(tail) > STDERR_LIMIT:
                    del tail[:-STDERR_LIMIT]
    except (OSError, ValueError):
        pass


class Worker:
    """One persistent node analysis process, driven one request at a time.

    The one-shot design paid a node start plus the babel/pack-membership
    imports for every repository; a day's ~2000 analyses re-paid that ~2000
    times per pool thread. The process here answers line-delimited requests
    sequentially, so exactly one request is ever in flight on its pipes --
    which is why a Worker must not be shared concurrently across threads.
    """

    def __init__(self):
        self.process = None
        self.buffer = bytearray()
        self.served = 0
        self._stderr_tail = bytearray()
        self._stderr_lock = threading.Lock()
        self._stderr_thread = None
        self._nonblocking_stdin = False
        self._spawn_deadline = 60
        with _LIVE_LOCK:
            _LIVE_WORKERS.add(self)

    def _spawn(self):
        # Unbuffered stdout: responses are read straight off the fd under a
        # deadline; the write side is line-framed and written via a non-blocking
        # write-all loop under the same deadline, while a daemon thread drains
        # stderr continuously so pipes can never deadlock.
        try:
            self.process = subprocess.Popen(
                ['node', '--max-old-space-size=512', '--expose-gc', str(ROOT / 'scanner/js/worker.mjs')],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0)
        except OSError as error:
            raise AnalysisRuntimeError(f'Scanner analysis failed: {error}') from error
        self._nonblocking_stdin = False
        if hasattr(os, 'set_blocking'):
            try:
                os.set_blocking(self.process.stdin.fileno(), False)
                self._nonblocking_stdin = True
            except (OSError, ValueError, AttributeError):
                self._nonblocking_stdin = False
        self._stderr_tail = bytearray()
        self._stderr_thread = threading.Thread(
            target=_drain_stderr,
            args=(self.process.stderr, self._stderr_tail, self._stderr_lock),
            daemon=True,
        )
        self._stderr_thread.start()
        result = self.request({'version': 1, 'operation': 'ping'}, deadline=self._spawn_deadline, count=False)
        version = tuple(int(part) for part in result['node'].split('.'))
        if version < (24, 17, 0) or version[0] != 24:
            self.close()
            raise AnalysisRuntimeError(f'Scanner needs Node 24.17+ (24.x), got {result["node"]}; run fnm use')
        # Reset the recycle budget for the new process: after a recycle the
        # counter still holds the retired process's total, and without this
        # every request would pay a fresh spawn.
        self.served = 0

    def close(self):
        process, self.process, self.buffer = self.process, None, bytearray()
        thread, self._stderr_thread = self._stderr_thread, None
        self._nonblocking_stdin = False
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except OSError:
                pass

    def _write_all(self, data, limit, timeout=TIMEOUT):
        stream = self.process.stdin
        view = memoryview(data)
        sent = 0
        if self._nonblocking_stdin:
            fd = stream.fileno()
            selector = selectors.DefaultSelector()
            selector.register(fd, selectors.EVENT_WRITE)
            try:
                while sent < len(view):
                    remaining = limit - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired('node analysis request', timeout)
                    if not selector.select(timeout=remaining):
                        raise subprocess.TimeoutExpired('node analysis request', timeout)
                    try:
                        written = os.write(fd, view[sent:])
                    except BlockingIOError:
                        continue
                    if written == 0:
                        raise BrokenPipeError('analysis worker closed stdin')
                    sent += written
            finally:
                selector.close()
            return
        while sent < len(view):
            if time.monotonic() >= limit:
                raise subprocess.TimeoutExpired('node analysis request', timeout)
            written = stream.write(view[sent:])
            if written is None:
                continue
            if written == 0:
                raise BrokenPipeError('analysis worker closed stdin')
            sent += written
        stream.flush()

    def _readline(self, limit, timeout=TIMEOUT):
        selector = selectors.DefaultSelector()
        selector.register(self.process.stdout, selectors.EVENT_READ)
        try:
            while True:
                index = self.buffer.find(b'\n')
                if index != -1:
                    line = bytes(self.buffer[:index])
                    del self.buffer[:index + 1]
                    return line
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired('node analysis response', timeout)
                if not selector.select(timeout=remaining):
                    raise subprocess.TimeoutExpired('node analysis response', timeout)
                chunk = os.read(self.process.stdout.fileno(), 1 << 16)
                if not chunk:
                    if self._stderr_thread is not None:
                        self._stderr_thread.join(timeout=0.2)
                    detail = self._stderr_detail()
                    raise EOFError(f'analysis worker exited{": " + detail if detail else ""}')
                self.buffer += chunk
        finally:
            selector.close()

    def _stderr_detail(self):
        with self._stderr_lock:
            if not self._stderr_tail:
                return ''
            return bytes(self._stderr_tail).decode(errors='replace').strip()[-500:]

    def request(self, payload, deadline=None, count=True):
        if self.process is None:
            self._spawn()
        request_id = uuid.uuid4().hex
        # ensure_ascii (the default) keeps the wire pure ASCII: the worker
        # frames on 0x0A and JSON guarantees no raw newline inside a string,
        # so one request is always exactly one frame.
        message = json.dumps({**payload, 'requestId': request_id}, separators=(',', ':')).encode() + b'\n'
        timeout = deadline if deadline is not None else TIMEOUT
        limit = time.monotonic() + timeout
        try:
            self._write_all(message, limit, timeout)
            line = self._readline(limit, timeout)
        except subprocess.TimeoutExpired as error:
            # A wedged worker must not poison later requests: drop the process
            # and let the next call spawn a fresh one.
            self.close()
            raise AnalysisTimeoutError(f'Scanner analysis timed out: {error}') from error
        except (OSError, ValueError, EOFError) as error:
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=0.2)
            detail = self._stderr_detail()
            self.close()
            suffix = f': {detail}' if detail and detail not in str(error) else ''
            raise AnalysisRuntimeError(f'Scanner analysis failed: {error}{suffix}') from error
        if len(line) > 32 * 1024 * 1024:
            self.close()
            raise AnalysisRuntimeError('Node analysis response exceeded 32 MiB')
        try:
            envelope = json.loads(line)
        except (ValueError, UnicodeDecodeError) as error:
            self.close()
            raise AnalysisRuntimeError(f'Invalid Node analysis JSON: {error}') from error
        if envelope.get('requestId') != request_id:
            self.close()
            raise AnalysisRuntimeError(f'Node analysis response request ID does not match {request_id}')
        if 'error' in envelope:
            # Per-repository failure; the worker itself stays healthy.
            raise RepositoryAnalysisError(envelope['error'])
        result = envelope.get('result')
        if not isinstance(result, dict) or result.get('version') != 1:
            self.close()
            raise AnalysisRuntimeError('Invalid scanner analysis response: expected protocol version 1')
        # The spawn ping passes count=False: the budget counts analyses on one
        # process, and a recycle must never fire for the request that warmed it.
        if count:
            self.served += 1
            if self.served >= RECYCLE_AFTER:
                self.close()
        return result


class AnalysisPool:
    """Bounded pool of persistent Node analysis workers.

    Decouples high I/O download concurrency (e.g. 16-24 threads) from CPU- and
    memory-bound Node processes (matching vCPU count). Each checked-out Worker
    handles strictly one request at a time, preserving single-flight pipe
    isolation while capping active Node VMs.
    """

    def __init__(self, max_workers=None):
        target = _default_max_workers() if max_workers is None else int(max_workers)
        if target < 1:
            raise ValueError(f'max_workers must be >= 1, got {target}')
        self.max_workers = target
        self._semaphore = threading.Semaphore(target)
        self._lock = threading.Lock()
        self._idle = []
        self._closed = False

    def request(self, payload, deadline=None, count=True):
        self._semaphore.acquire()
        client = None
        try:
            with self._lock:
                if self._closed:
                    raise AnalysisRuntimeError('Scanner analysis pool is closed')
                client = self._idle.pop() if self._idle else Worker()
            return client.request(payload, deadline=deadline, count=count)
        finally:
            if client is not None:
                should_close = False
                with self._lock:
                    if self._closed or client.process is None:
                        should_close = True
                    else:
                        self._idle.append(client)
                if should_close:
                    client.close()
            self._semaphore.release()

    def close(self):
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, []
        for client in idle:
            client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _default_max_workers():
    return max(1, os.cpu_count() or 4)


def _pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = AnalysisPool(_MAX_WORKERS if _MAX_WORKERS is not None else _default_max_workers())
        return _POOL


def configure(max_workers=None):
    """Configure the module-level bounded Node analysis worker pool size."""
    global _POOL, _MAX_WORKERS
    target = _default_max_workers() if max_workers is None else int(max_workers)
    if target < 1:
        raise ValueError(f'max_workers must be >= 1, got {target}')
    old = None
    with _POOL_LOCK:
        _MAX_WORKERS = target
        if _POOL is not None and _POOL.max_workers != target:
            old, _POOL = _POOL, AnalysisPool(target)
    if old is not None:
        old.close()
    return target


def close_pool():
    """Close all idle workers in the module-level analysis pool."""
    global _POOL
    with _POOL_LOCK:
        old, _POOL = _POOL, None
    if old is not None:
        old.close()


def _shutdown_all():
    close_pool()
    with _LIVE_LOCK:
        live = list(_LIVE_WORKERS)
    for client in live:
        try:
            client.close()
        except Exception:
            pass


atexit.register(_shutdown_all)


def ping(fresh=False, deadline=60):
    """Verify Node 24.17+ and required JS packages are healthy.

    fresh=False checks/warms the bounded pool (startup check).
    fresh=True spawns and closes a dedicated Worker to verify environment health
    independently of any pooled worker (e.g. after isolating a repo timeout).
    """
    payload = {'version': 1, 'operation': 'ping'}
    if fresh:
        probe = Worker()
        probe._spawn_deadline = deadline
        try:
            return probe.request(payload, deadline=deadline, count=False)
        finally:
            probe.close()
    return _pool().request(payload, deadline=deadline, count=False)


def worker():
    if not hasattr(LOCAL, 'worker'):
        LOCAL.worker = Worker()
    return LOCAL.worker


def analyze(files, candidates, entries=None, non_runtime=None):
    result = _pool().request({'version': 1, 'files': files, 'entries': entries or [],
                              'candidates': candidates, 'nonRuntimePaths': non_runtime or []})
    if any(not isinstance(result.get(key), list) for key in ('tooling', 'registrations', 'diagnostics')):
        raise AnalysisRuntimeError('Invalid analysis response: expected tooling, registrations and diagnostics arrays')
    for item in result['registrations'] + result['diagnostics']:
        if (not isinstance(item, dict) or item.get('path') not in files or
                not isinstance(item.get('line'), int) or item['line'] < 1 or
                not isinstance(item.get('reason'), str)):
            raise AnalysisRuntimeError(f'Invalid analysis response: malformed file:line evidence: {item!r}')
    if any(path not in files for path in result['tooling']):
        raise AnalysisRuntimeError('Invalid analysis response: unknown tooling path')
    return result


def package_members(files, root=''):
    return set(_pool().request({'version': 1, 'operation': 'membership',
                                'files': files, 'root': root})['members'])
