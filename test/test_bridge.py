import http.client
import io
import importlib.util
import json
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

    def test_tools_with_json_format_are_discovered_across_pages_and_cached(self):
        process = bridge.McpProcess.__new__(bridge.McpProcess)
        process.tool_schema_lock = threading.Lock()
        process.json_format_tools = None
        requests = []

        def send(payload):
            requests.append(payload)
            if len(requests) == 1:
                return {
                    'result': {
                        'tools': [
                            {
                                'name': 'search_graph',
                                'inputSchema': {
                                    'properties': {
                                        'format': {
                                            'anyOf': [
                                                {'enum': ['tree']},
                                                {'const': 'json'},
                                            ],
                                        },
                                    },
                                },
                            },
                            {'name': 'index_repository', 'inputSchema': {'properties': {}}},
                        ],
                        'nextCursor': 'next-page',
                    },
                }
            return {
                'result': {
                    'tools': [
                        {
                            'name': 'get_code_snippet',
                            'inputSchema': {'properties': {'format': {'enum': ['tree', 'json']}}},
                        },
                    ],
                },
            }

        process.send = send
        expected = frozenset({'search_graph', 'get_code_snippet'})
        self.assertEqual(process.tools_with_json_format(), expected)
        self.assertEqual(process.tools_with_json_format(), expected)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1]['params'], {'cursor': 'next-page'})

        original = {
            'jsonrpc': '2.0',
            'id': 8,
            'method': 'tools/call',
            'params': {'name': 'search_graph', 'arguments': {'project': 'demo', 'format': 'tree'}},
        }
        forwarded = process.request_with_json_format(original)
        self.assertEqual(forwarded['params']['arguments']['format'], 'json')
        self.assertEqual(original['params']['arguments']['format'], 'tree')
        unsupported = {
            'jsonrpc': '2.0',
            'id': 9,
            'method': 'tools/call',
            'params': {'name': 'index_repository', 'arguments': {'repo_path': 'demo'}},
        }
        self.assertIs(process.request_with_json_format(unsupported), unsupported)

    def test_schema_json_detection_respects_all_of_constraints(self):
        self.assertTrue(bridge.schema_accepts_json({
            'allOf': [{'type': 'string'}, {'enum': ['tree', 'json']}],
        }))
        self.assertFalse(bridge.schema_accepts_json({
            'allOf': [{'enum': ['tree']}, {'const': 'json'}],
        }))

    def test_tool_call_results_always_have_json_structured_content_and_text(self):
        parsed = bridge.structured_tool_result({
            'jsonrpc': '2.0',
            'id': 1,
            'result': {'content': [{'type': 'text', 'text': '{"project":"demo"}'}]},
        })
        self.assertEqual(parsed['result']['structuredContent'], {'project': 'demo'})
        self.assertEqual(json.loads(parsed['result']['content'][0]['text']), {'project': 'demo'})

        text = bridge.structured_tool_result({
            'jsonrpc': '2.0',
            'id': 2,
            'result': {'content': [{'type': 'text', 'text': 'completed'}]},
        })
        self.assertEqual(text['result']['structuredContent'], {'text': 'completed'})
        self.assertEqual(json.loads(text['result']['content'][0]['text']), {'text': 'completed'})

        error = bridge.structured_tool_result({
            'jsonrpc': '2.0',
            'id': 4,
            'result': {
                'isError': True,
                'content': [{'type': 'text', 'text': 'symbol not found'}],
            },
        })
        self.assertTrue(error['result']['isError'])
        self.assertEqual(json.loads(error['result']['content'][0]['text']), {'text': 'symbol not found'})

        existing = {'projects': ['demo']}
        response = {
            'jsonrpc': '2.0',
            'id': 3,
            'result': {'structuredContent': existing, 'content': [{'type': 'text', 'text': 'old output'}]},
        }
        normalized = bridge.structured_tool_result(response)
        self.assertEqual(normalized['result']['structuredContent'], existing)
        self.assertEqual(json.loads(normalized['result']['content'][0]['text']), existing)

    def test_missing_snippet_symbol_retries_when_search_finds_one_candidate(self):
        process = bridge.McpProcess.__new__(bridge.McpProcess)
        process.tool_schema_lock = threading.Lock()
        process.json_format_tools = frozenset({'search_graph', 'get_code_snippet'})
        requests = []

        def send(payload):
            requests.append(payload)
            name = payload['params']['name']
            if name == 'search_graph':
                result = {
                    'groups': [{
                        'qn_prefix': 'demo.package',
                        'rows': [['TargetClass', 'Class', '10-20', 0, 0]],
                    }],
                }
                return {
                    'jsonrpc': '2.0',
                    'id': payload['id'],
                    'result': {'structuredContent': result, 'content': []},
                }
            return {
                'jsonrpc': '2.0',
                'id': payload['id'],
                'result': {'structuredContent': {'snippet': 'class TargetClass {}'}, 'content': []},
            }

        process.send = send
        original_request = process.request_with_json_format({
            'jsonrpc': '2.0',
            'id': 9,
            'method': 'tools/call',
            'params': {
                'name': 'get_code_snippet',
                'arguments': {'project': 'demo', 'qualified_name': 'stale.TargetClass'},
            },
        })
        original_error = {
            'jsonrpc': '2.0',
            'id': 9,
            'result': {
                'isError': True,
                'content': [{'type': 'text', 'text': 'symbol not found'}],
            },
        }

        result = process.retry_missing_snippet_symbol(original_request, original_error)

        self.assertEqual([request['params']['name'] for request in requests], ['search_graph', 'get_code_snippet'])
        search_args = requests[0]['params']['arguments']
        self.assertEqual(search_args['name_pattern'], '^TargetClass$')
        self.assertEqual(search_args['format'], 'json')
        self.assertEqual(requests[1]['params']['arguments']['qualified_name'], 'demo.package.TargetClass')
        self.assertEqual(result['id'], 9)
        self.assertEqual(result['result']['structuredContent'], {'snippet': 'class TargetClass {}'})

    def test_missing_snippet_symbol_does_not_choose_ambiguous_candidate(self):
        process = bridge.McpProcess.__new__(bridge.McpProcess)
        process.tool_schema_lock = threading.Lock()
        process.json_format_tools = frozenset({'search_graph'})
        requests = []
        process.send = lambda payload: (
            requests.append(payload) or {
                'jsonrpc': '2.0',
                'id': payload['id'],
                'result': {
                    'structuredContent': {
                        'groups': [
                            {'qn_prefix': 'demo.one', 'rows': [['TargetClass', 'Class', '1-2', 0, 0]]},
                            {'qn_prefix': 'demo.two', 'rows': [['TargetClass', 'Class', '3-4', 0, 0]]},
                        ],
                    },
                    'content': [],
                },
            }
        )
        request = {
            'jsonrpc': '2.0',
            'id': 10,
            'method': 'tools/call',
            'params': {
                'name': 'get_code_snippet',
                'arguments': {'project': 'demo', 'qualified_name': 'stale.TargetClass'},
            },
        }
        original_error = {
            'jsonrpc': '2.0',
            'id': 10,
            'result': {'isError': True, 'content': [{'type': 'text', 'text': 'symbol not found'}]},
        }

        result = process.retry_missing_snippet_symbol(request, original_error)

        self.assertIs(result, original_error)
        self.assertEqual(len(requests), 1)

    def test_missing_snippet_retry_only_handles_symbol_not_found(self):
        process = bridge.McpProcess.__new__(bridge.McpProcess)
        request = {
            'method': 'tools/call',
            'params': {'name': 'get_code_snippet', 'arguments': {'project': 'demo', 'qualified_name': 'demo.Target'}},
        }
        response = {
            'result': {'isError': True, 'content': [{'type': 'text', 'text': 'database unavailable'}]},
        }
        self.assertIs(process.retry_missing_snippet_symbol(request, response), response)

    def test_mcp_get_reports_post_and_delete(self):
        status, _, headers = self.request('GET', '/mcp')
        self.assertEqual(status, 405)
        self.assertEqual(headers['Allow'], 'POST, DELETE')


if __name__ == '__main__':
    unittest.main()
