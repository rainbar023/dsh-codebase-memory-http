"""Minimal MCP stdio server used by test_watch_holder to observe holder requests.

Usage: python fake_watch_upstream.py LOG_PATH [watched] [project_name]
Every received message and lifecycle fact is appended to LOG_PATH as JSON lines.
"""
import json
import os
import sys

LOG_PATH = sys.argv[1]
WATCH_STATE = sys.argv[2] if len(sys.argv) > 2 else 'true'
PROJECT_NAME = sys.argv[3] if len(sys.argv) > 3 else 'Fake-Project'


def record(payload):
    with open(LOG_PATH, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + '\n')


def reply(request_id, result=None, error=None):
    payload = {'jsonrpc': '2.0', 'id': request_id}
    if error is not None:
        payload['error'] = error
    else:
        payload['result'] = result
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + '\n')
    sys.stdout.flush()


record({'event': 'start', 'pid': os.getpid(), 'cwd': os.getcwd()})
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    message = json.loads(line)
    record(message)
    method = message.get('method')
    if 'id' not in message:
        continue
    if method == 'initialize':
        reply(message['id'], {
            'protocolVersion': '2025-03-26',
            'capabilities': {},
            'serverInfo': {'name': 'fake-watch-upstream', 'version': '0.1'},
        })
    elif method == 'tools/call':
        name = message['params']['name']
        arguments = message['params'].get('arguments', {})
        if name == 'index_repository':
            text = json.dumps({
                'project': PROJECT_NAME,
                'repo_path': arguments.get('repo_path'),
                'mode': arguments.get('mode'),
                'cwd': os.getcwd(),
            })
        elif name == 'index_status':
            text = 'project: {}\nnodes: 3\nwatch:\n  watched: {}\n  strategy: git\n'.format(PROJECT_NAME, WATCH_STATE)
        else:
            reply(message['id'], error={'code': -32602, 'message': 'unknown tool'})
            continue
        reply(message['id'], {'content': [{'type': 'text', 'text': text}], 'isError': False})
    else:
        reply(message['id'], error={'code': -32601, 'message': 'method not found'})
