import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cbm_watch_holder', ROOT / 'bridge' / 'cbm_watch_holder.py')
holder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(holder)

FAKE_UPSTREAM = str(Path(__file__).resolve().parent / 'fake_watch_upstream.py')


def read_records(log_path):
    path = Path(log_path)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            continue  # a concurrent append may still be in flight
    return records


def wait_for(predicate, timeout=15.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class WatchSessionTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = self._temp.name
        self.project = os.path.join(self.root, 'repo-a')
        os.makedirs(self.project)
        self.log_path = os.path.join(self.root, 'requests.log')

    def tearDown(self):
        self._temp.cleanup()

    def command(self, watched='true'):
        return [sys.executable, FAKE_UPSTREAM, self.log_path, watched, 'Fake-Project']

    def test_session_indexes_project_root_and_reads_watch_state(self):
        session = holder.WatchSession(self.command(), self.project, 'fast', 15)
        try:
            session.start()
            self.assertEqual(session.index(), 'Fake-Project')
            self.assertEqual(session.watch_state('Fake-Project'), 'true')
            self.assertTrue(session.alive())
        finally:
            session.close()
        self.assertFalse(session.alive())
        records = read_records(self.log_path)
        starts = [r for r in records if r.get('event') == 'start']
        self.assertEqual(len(starts), 1)
        self.assertEqual(os.path.normcase(os.path.realpath(starts[0]['cwd'])),
                         os.path.normcase(os.path.realpath(self.project)))
        methods = [r.get('method') for r in records if 'method' in r]
        self.assertEqual(methods[:2], ['initialize', 'notifications/initialized'])
        calls = [r for r in records if r.get('method') == 'tools/call']
        self.assertEqual([c['params']['name'] for c in calls], ['index_repository', 'index_status'])
        index_args = calls[0]['params']['arguments']
        self.assertEqual(index_args['repo_path'], self.project)
        self.assertEqual(index_args['mode'], 'fast')
        self.assertEqual(calls[1]['params']['arguments'], {'project': 'Fake-Project', 'format': 'json'})

    def test_watch_state_false_is_parsed(self):
        session = holder.WatchSession(self.command('false'), self.project, 'full', 15)
        try:
            session.start()
            session.index()
            self.assertEqual(session.watch_state('Fake-Project'), 'false')
        finally:
            session.close()

    def test_tool_value_prefers_structured_content_and_parses_json_text(self):
        structured = {'watch': {'watched': True}}
        self.assertEqual(
            holder.tool_value({'structuredContent': structured, 'content': []}, 'index_status'),
            structured,
        )
        self.assertEqual(
            holder.tool_value({'content': [{'type': 'text', 'text': '{"project":"demo"}'}]}, 'index_repository'),
            {'project': 'demo'},
        )
        self.assertEqual(
            holder.tool_value({'content': [{'type': 'text', 'text': 'ok'}]}, 'index_status'),
            {'text': 'ok'},
        )

    def test_tool_value_reports_upstream_error(self):
        with self.assertRaises(RuntimeError):
            holder.tool_value({'content': [{'type': 'text', 'text': 'boom'}], 'isError': True}, 'index_repository')


class ProjectWatchTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = self._temp.name
        self.project = os.path.join(self.root, 'repo-a')
        os.makedirs(self.project)
        self.log_path = os.path.join(self.root, 'requests.log')
        self.stop_event = None
        self.threads = []

    def tearDown(self):
        if self.stop_event is not None:
            self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=10)
        self._temp.cleanup()

    def start_watch(self, watched='true'):
        command = [sys.executable, FAKE_UPSTREAM, self.log_path, watched, 'Fake-Project']
        thread = holder.ProjectWatch(
            command, self.project, stop_event=self.stop_event, poll_interval=0.2, retry_delay=0.2, index_timeout=15
        )
        thread.start()
        self.threads.append(thread)
        return thread

    def stop_watch(self, thread):
        self.stop_event.set()
        thread.join(timeout=10)

    def starts(self):
        return [r for r in read_records(self.log_path) if r.get('event') == 'start']

    def test_holds_session_until_stopped(self):
        self.stop_event = threading.Event()
        thread = self.start_watch()
        self.assertTrue(wait_for(lambda: any(
            r.get('method') == 'tools/call' and r['params']['name'] == 'index_status'
            for r in read_records(self.log_path)
        )))
        time.sleep(0.6)  # several poll intervals: the session must survive
        self.assertTrue(thread.is_alive())
        self.assertIsNotNone(thread.session)
        session = thread.session
        process = session.process.process
        self.stop_event.set()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(wait_for(lambda: process.poll() is not None, timeout=5))

    def test_restarts_upstream_after_session_exit(self):
        self.stop_event = threading.Event()
        thread = self.start_watch()
        self.assertTrue(wait_for(lambda: len(self.starts()) >= 1))
        self.assertTrue(wait_for(lambda: thread.session is not None and thread.session.alive()))
        first = thread.session.process.process
        first.kill()
        self.assertTrue(wait_for(lambda: len(self.starts()) >= 2, timeout=20))
        starts = self.starts()
        self.assertNotEqual(starts[0]['pid'], starts[1]['pid'])
        self.assertTrue(thread.is_alive())
        self.assertTrue(wait_for(lambda: thread.session is not None and thread.session.alive()))
        self.assertIsNot(thread.session.process.process, first)


class ProjectListTests(unittest.TestCase):
    def test_normalize_projects_resolves_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as root:
            first = os.path.join(root, 'alpha')
            second = os.path.join(root, 'beta')
            os.makedirs(first)
            os.makedirs(second)
            result = holder.normalize_projects(['', '  ', first, first + os.sep, os.path.join(root, '.', 'alpha'), second])
            self.assertEqual(result, [str(Path(first).resolve()), str(Path(second).resolve())])
            with self.assertRaises(ValueError):
                holder.normalize_projects([os.path.join(root, 'missing')])
            file_path = os.path.join(root, 'file.txt')
            Path(file_path).write_text('x', encoding='utf-8')
            with self.assertRaises(ValueError):
                holder.normalize_projects([file_path])

    def test_read_projects_file_skips_comments_and_blank_lines(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'projects.txt'
            path.write_text('\ufeff# watched repositories\n\n  D:\\alpha  \nE:\\beta\n', encoding='utf-8')
            self.assertEqual(holder.read_projects_file(path), ['D:\\alpha', 'E:\\beta'])

    def test_main_without_projects_returns_usage_error(self):
        with tempfile.TemporaryDirectory() as root:
            log_file = Path(root) / 'watch-holder.log'
            stderr = io.StringIO()
            previous_env = os.environ.pop('CBM_WATCH_PROJECTS', None)
            try:
                with contextlib.redirect_stderr(stderr):
                    code = holder.main(['--project', ' ', '--log-file', str(log_file)])
            finally:
                if previous_env is not None:
                    os.environ['CBM_WATCH_PROJECTS'] = previous_env
                for logger in (holder.LOGGER, holder.UPSTREAM_LOGGER):
                    for handler in list(logger.handlers):
                        logger.removeHandler(handler)
                        handler.close()
            self.assertEqual(code, 2)
            self.assertIn('no projects', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
