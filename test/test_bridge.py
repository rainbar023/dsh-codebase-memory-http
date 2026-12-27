import http.client
import io
import importlib.util
import logging
import socket
import struct
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'cbm_http_bridge', Path(__file__).resolve().parents[1] / 'bridge' / 'cbm_http_bridge.py'
)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []
        self.arrived = threading.Event()

    def emit(self, record):
        self.records.append(record)
        self.arrived.set()


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.logs = Capture()
        self.previous_level = bridge.LOGGER.level
        bridge.LOGGER.setLevel(logging.INFO)
        bridge.LOGGER.addHandler(self.logs)
        self.server = bridge.BridgeServer(('127.0.0.1', 0), 'nonexistent-cbm-test-executable')
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)
        bridge.LOGGER.removeHandler(self.logs)
        bridge.LOGGER.setLevel(self.previous_level)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            conn.close()

    def test_reset_keep_alive_socket_does_not_crash_or_log_traceback(self):
        conn = socket.create_connection(self.server.server_address, timeout=5)
        try:
            conn.sendall(b'GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n')
            response = http.client.HTTPResponse(conn)
            response.begin()
            self.assertEqual(response.status, 200)
            self.assertIn(b'"status":"ok"', response.read())
            response.close()
            linger = struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        finally:
            conn.close()
        self.assertTrue(self.logs.arrived.wait(5), 'reset was not observed')
        self.assertTrue(any('Client disconnected' in r.getMessage() for r in self.logs.records))
        self.assertFalse(any(r.exc_info for r in self.logs.records))
        self.assertEqual(self.request('GET', '/health')[0], 200)

    def test_real_handler_error_keeps_traceback_and_server_recovers(self):
        with patch.object(bridge.Handler, 'do_GET', side_effect=RuntimeError('test-handler-failure')):
            with self.assertRaises(http.client.RemoteDisconnected):
                self.request('GET', '/health')
            self.assertTrue(self.logs.arrived.wait(5))
        self.assertTrue(any(r.exc_info and 'HTTP request failed' in r.getMessage() for r in self.logs.records))
        self.assertEqual(self.request('GET', '/health')[0], 200)

    def test_missing_upstream_returns_502_and_records_failure(self):
        status, _, _ = self.request('POST', '/mcp', b'{"id":1,"method":"initialize"}')
        self.assertEqual(status, 502)
        self.assertTrue(any(r.exc_info for r in self.logs.records))
        self.assertEqual(self.request('GET', '/health')[0], 200)

    def test_unsupported_method_is_logged_without_request_body(self):
        status, _, _ = self.request('PATCH', '/mcp?token=do-not-log', b'secret-body')
        self.assertEqual(status, 501)
        messages = '\n'.join(record.getMessage() for record in self.logs.records)
        self.assertIn('method=PATCH', messages)
        self.assertIn('status=501', messages)
        self.assertNotIn('secret-body', messages)
        self.assertNotIn('do-not-log', messages)

    def test_upstream_process_receives_the_configured_workspace(self):
        with patch.object(bridge.subprocess, 'Popen') as launch:
            process = launch.return_value
            process.stdout = io.BytesIO()
            process.stderr = io.BytesIO()
            process.stdin = io.BytesIO()
            process.poll.return_value = 0
            upstream = bridge.McpProcess('test-upstream', str(Path.cwd()))
            self.assertEqual(launch.call_args.kwargs['cwd'], str(Path.cwd()))
            upstream.close()

    def test_upstream_process_accepts_command_vector_and_request_timeout(self):
        with patch.object(bridge.subprocess, 'Popen') as launch:
            process = launch.return_value
            process.stdout = io.BytesIO()
            process.stderr = io.BytesIO()
            process.stdin = io.BytesIO()
            process.poll.return_value = 0
            upstream = bridge.McpProcess(['python', 'fake_upstream.py'], str(Path.cwd()), request_timeout=12.5)
            self.assertEqual(launch.call_args.args[0], ['python', 'fake_upstream.py'])
            self.assertEqual(launch.call_args.kwargs['cwd'], str(Path.cwd()))
            self.assertEqual(upstream.request_timeout, 12.5)
            upstream.close()

    def test_initialize_passes_server_workspace_to_upstream(self):
        self.server.working_directory = str(Path.cwd())
        with patch.object(bridge, 'McpProcess') as upstream:
            upstream.return_value.send.return_value = {'jsonrpc': '2.0', 'id': 1, 'result': {}}
            status, _, _ = self.request('POST', '/mcp', b'{"id":1,"method":"initialize"}')
            self.assertEqual(status, 200)
            upstream.assert_called_once_with(self.server.executable, str(Path.cwd()))

    def test_mcp_get_reports_post_and_delete(self):
        status, _, headers = self.request('GET', '/mcp')
        self.assertEqual(status, 405)
        self.assertEqual(headers['Allow'], 'POST, DELETE')


if __name__ == '__main__':
    unittest.main()
