import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import analysis


class AnalysisIsolationTests(unittest.TestCase):
    def tearDown(self):
        analysis.close_pool()

    def test_response_from_a_different_request_is_rejected(self):
        client = analysis.Worker()
        try:
            stale = json.dumps({'requestId': 'another-request',
                                'result': {'version': 1}}).encode() + b'\n'
            with patch.object(analysis.Worker, '_readline', return_value=stale):
                with self.assertRaisesRegex(analysis.AnalysisRuntimeError, 'request ID'):
                    client.request({'version': 1, 'operation': 'ping'})
            # the client whose response did not match is discarded wholesale, so
            # a later repository can never reuse the stale pipe
            self.assertIsNone(client.process)
        finally:
            client.close()

    def test_concurrent_requests_never_receive_another_repository_result(self):
        # production hands out one Worker per thread (thread-local), so pipes
        # never carry two in-flight requests
        clients = []
        original_spawn = analysis.Worker._spawn

        def tracking_spawn(self):
            clients.append(self)
            original_spawn(self)

        def request(number):
            client = analysis.worker()
            path = f'repository_{number}/index.js'
            result = client.request({'version': 1, 'files': {
                path: 'export function apply(ctx) { ctx.tools.register({name:"real"}); }'},
                'entries': [], 'candidates': [], 'nonRuntimePaths': []})
            self.assertEqual(len(result['registrations']), 1)
            self.assertEqual(result['registrations'][0]['path'], path)
            return number

        try:
            with patch.object(analysis.Worker, '_spawn', tracking_spawn):
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    self.assertEqual(sorted(pool.map(request, range(12))), list(range(12)))
        finally:
            for client in clients:
                client.close()

    def test_sequential_requests_reuse_one_process(self):
        client = analysis.Worker()
        try:
            client.request({'version': 1, 'operation': 'ping'})
            first = client.process
            self.assertIsNotNone(first)
            client.request({'version': 1, 'operation': 'ping'})
            self.assertIs(client.process, first)
        finally:
            client.close()

    def test_worker_recycles_after_the_request_budget(self):
        client = analysis.Worker()
        spawns = []
        original_spawn = analysis.Worker._spawn

        def counting_spawn(self):
            spawns.append(self)
            original_spawn(self)

        try:
            with patch.object(analysis, 'RECYCLE_AFTER', 1), \
                    patch.object(analysis.Worker, '_spawn', counting_spawn):
                client.request({'version': 1, 'operation': 'ping'})
                self.assertIsNone(client.process)      # budget spent, process retired
                client.request({'version': 1, 'operation': 'ping'})
                self.assertIsNone(client.process)      # and again for the fresh one
            self.assertEqual(len(spawns), 2)           # one respawn per request, not per call forever
        finally:
            client.close()

    def test_a_killed_worker_fails_cleanly_and_respawns(self):
        client = analysis.Worker()
        try:
            client.request({'version': 1, 'operation': 'ping'})
            client.process.kill()
            client.process.wait()
            with self.assertRaisesRegex(analysis.AnalysisRuntimeError, 'Scanner analysis failed'):
                client.request({'version': 1, 'operation': 'ping'})
            self.assertIsNone(client.process)
            client.request({'version': 1, 'operation': 'ping'})    # respawn path works
            self.assertIsNotNone(client.process)
        finally:
            client.close()

    def test_write_all_handles_short_writes_completely(self):
        class ShortWriter:
            def __init__(self):
                self.received = bytearray()
                self.calls = 0
                self.flushed = False

            def write(self, data):
                self.calls += 1
                chunk = bytes(data[:7])
                self.received.extend(chunk)
                return len(chunk)

            def flush(self):
                self.flushed = True

        class DummyProcess:
            def __init__(self, stdin):
                self.stdin = stdin

        writer = ShortWriter()
        client = analysis.Worker()
        client.process = DummyProcess(writer)
        client._nonblocking_stdin = False
        payload = b'{"hello":"world","padding":"0123456789abcdef"}\n'
        client._write_all(payload, time.monotonic() + 5, 5)
        self.assertEqual(bytes(writer.received), payload)
        self.assertGreater(writer.calls, 3)
        self.assertTrue(writer.flushed)
        client.process = None

    def test_stderr_drain_prevents_64k_pipe_deadlock_and_keeps_tail(self):
        # Child writes 128 KiB to stderr (> 64 KiB OS pipe buffer) before
        # emitting a JSON response line on stdout, then exits with a marker.
        script = (
            "import json, sys\n"
            "sys.stderr.write('W' * (128 * 1024) + '\\nTAIL_MARKER\\n')\n"
            "sys.stderr.flush()\n"
            "line = sys.stdin.readline()\n"
            "req = json.loads(line)\n"
            "sys.stdout.write(json.dumps({'requestId': req['requestId'], 'result': {'version': 1}}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n"
            "sys.stderr.write('CRASH_DETAIL_XYZ\\n')\n"
            "sys.stderr.flush()\n"
            "sys.exit(1)\n"
        )
        client = analysis.Worker()
        try:
            client.process = subprocess.Popen(
                [sys.executable, '-c', script],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0)
            if hasattr(os, 'set_blocking'):
                os.set_blocking(client.process.stdin.fileno(), False)
                client._nonblocking_stdin = True
            client._stderr_thread = threading.Thread(
                target=analysis._drain_stderr,
                args=(client.process.stderr, client._stderr_tail, client._stderr_lock),
                daemon=True)
            client._stderr_thread.start()
            res = client.request({'version': 1, 'operation': 'ping'}, deadline=5, count=False)
            self.assertEqual(res['version'], 1)
            self.assertLessEqual(len(client._stderr_tail), analysis.STDERR_LIMIT)
            with self.assertRaisesRegex(analysis.AnalysisRuntimeError, 'CRASH_DETAIL_XYZ'):
                client.request({'version': 1, 'operation': 'ping'}, deadline=5, count=False)
            self.assertIsNone(client.process)
        finally:
            client.close()

    def test_timeout_raises_analysis_timeout_error_and_drops_wedged_worker(self):
        client = analysis.Worker()
        try:
            client.request({'version': 1, 'operation': 'ping'})
            with patch.object(analysis.Worker, '_readline',
                              side_effect=subprocess.TimeoutExpired('node analysis response', 1)):
                with self.assertRaises(analysis.AnalysisTimeoutError) as ctx:
                    client.request({'version': 1, 'operation': 'ping'}, deadline=1)
            self.assertIsInstance(ctx.exception, analysis.AnalysisRuntimeError)
            self.assertIsNone(client.process)
            # Next request transparently spawns a fresh healthy worker.
            res = client.request({'version': 1, 'operation': 'ping'})
            self.assertEqual(res['version'], 1)
        finally:
            client.close()

    def test_bounded_pool_caps_concurrent_node_workers_and_preserves_isolation(self):
        active_spawns = []
        in_flight = 0
        peak_in_flight = 0
        lock = threading.Lock()
        original_spawn = analysis.Worker._spawn
        original_request = analysis.Worker.request

        def tracking_spawn(self):
            with lock:
                active_spawns.append(self)
            original_spawn(self)

        def tracking_request(self, payload, deadline=None, count=True):
            nonlocal in_flight, peak_in_flight
            if payload.get('operation') == 'ping':
                return original_request(self, payload, deadline=deadline, count=count)
            with lock:
                in_flight += 1
                peak_in_flight = max(peak_in_flight, in_flight)
            try:
                time.sleep(0.02)
                return original_request(self, payload, deadline=deadline, count=count)
            finally:
                with lock:
                    in_flight -= 1

        analysis.configure(max_workers=2)
        try:
            def run_one(idx):
                path = f'repo_{idx}/index.js'
                res = analysis.analyze(
                    {path: 'export function apply(ctx) { ctx.tools.register({name:"x"}); }'},
                    [], [], [])
                self.assertEqual(len(res['registrations']), 1)
                self.assertEqual(res['registrations'][0]['path'], path)
                return idx

            with patch.object(analysis.Worker, '_spawn', tracking_spawn), \
                    patch.object(analysis.Worker, 'request', tracking_request):
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    self.assertEqual(sorted(pool.map(run_one, range(10))), list(range(10)))
            self.assertLessEqual(peak_in_flight, 2)
            self.assertLessEqual(len(active_spawns), 2)
        finally:
            analysis.close_pool()

    def test_ping_checks_both_pooled_and_fresh_workers(self):
        analysis.configure(max_workers=1)
        pooled = analysis.ping(fresh=False)
        self.assertEqual(pooled['version'], 1)
        self.assertTrue(pooled['node'].startswith('24.'))
        fresh = analysis.ping(fresh=True)
        self.assertEqual(fresh['version'], 1)
        self.assertTrue(fresh['node'].startswith('24.'))


if __name__ == '__main__':
    unittest.main()
