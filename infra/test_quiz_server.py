"""Isolated capture tests. No network, live DB, guard log or credentials."""
import importlib.util
import io
import json
from email.message import Message
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('quiz_server', Path(__file__).with_name('quiz-webhook-server.py'))
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch = patch.object(server, 'DB', str(Path(self.tmp.name) / 'leads.db'))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        server.init_db()
        for target in ('log', 'allow'):
            p = patch.object(server.guard, target, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        p = patch('urllib.request.urlopen', side_effect=AssertionError('No network allowed'))
        p.start()
        self.addCleanup(p.stop)

    def payload(self, **overrides):
        data = dict(email='ffouladgar@gmail.com', score=75, tier='Developing',
                    dimensions=dict(literacy=100, tool_comp=75, workflow=50, mindset=75),
                    answers=[3] * 12)
        data.update(overrides)
        return data

    def request(self, data, method='POST', headers=None):
        raw = json.dumps(data).encode()
        handler = object.__new__(server.QuizHandler)
        handler.headers = Message()
        handler.headers['Content-Length'] = str(len(raw))
        for key, value in (headers or {}).items():
            handler.headers.replace_header(key, value) if key in handler.headers else handler.headers.__setitem__(key, value)
        handler.path = '/quiz'
        handler.client_address = ('127.0.0.1', 12345)
        handler.rfile = io.BytesIO(raw)
        response = []
        handler._respond = lambda status, body: response.append((status, body))
        getattr(handler, 'do_' + method)()
        return response[0]

    def rows(self):
        with sqlite3.connect(server.DB) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute('SELECT * FROM leads')]

    def test_nested_dimensions_are_durable(self):
        status, body = self.request(self.payload())
        self.assertEqual(status, 200)
        row = self.rows()[0]
        self.assertEqual([row[k] for k in ('literacy', 'tool_comp', 'workflow', 'mindset')], [100, 75, 50, 75])
        self.assertEqual(body['status'], 'ok')

    def test_invalid_payloads_return_400_not_exceptions(self):
        cases = [[], None, 'wrong', self.payload(email='e@'), self.payload(email=42),
                 self.payload(dimensions=[]), self.payload(score=True), self.payload(score=101),
                 self.payload(score=float('nan')), self.payload(tier=[]), self.payload(source=[]),
                 self.payload(answers={}), self.payload(dimensions={'literacy': '100'}),
                 self.payload(submission_id=[])]
        for data in cases:
            with self.subTest(data=data):
                try:
                    status, body = self.request(data)
                except Exception as exc:
                    self.fail('Malformed payload crashed instead of JSON 400: ' + type(exc).__name__)
                self.assertEqual(status, 400)
                self.assertIn('error', body)
        self.assertEqual(self.rows(), [])

    def test_submission_id_retries_have_one_durable_queue_row(self):
        data = self.payload(submission_id='owned-test-uuid')
        first = self.request(data)
        second = self.request(data)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(first[1]['id'], second[1]['id'])
        self.assertTrue(first[1]['queued'])
        self.assertTrue(second[1]['queued'])
        status, body = self.request(self.payload(submission_id='owned-test-uuid', score=25))
        self.assertEqual(status, 409)
        self.assertEqual(len(self.rows()), 1)

    def test_canaries_are_captured_but_not_queued(self):
        for overrides in ({'source': 'e2e-canary'}, {'tier': 'E2E-CANARY'}, {'email': 'health@hermes.local'}):
            with self.subTest(overrides=overrides):
                status, body = self.request(self.payload(**overrides))
                self.assertEqual(status, 200)
                self.assertFalse(body['queued'])
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(self.rows()[0]['source'], 'e2e-canary')

    def test_database_failure_returns_json_non_success(self):
        with patch.object(server.sqlite3, 'connect', side_effect=sqlite3.OperationalError('private database path')):
            try:
                status, body = self.request(self.payload())
            except sqlite3.Error:
                self.fail('Database error escaped instead of JSON response')
        self.assertEqual(status, 503)
        self.assertNotIn('private', json.dumps(body))
        self.assertNotIn('queued', body)

    def test_bad_content_length_rejected_before_body_read(self):
        status, body = self.request(self.payload(), headers={'Content-Length': '-1'})
        self.assertEqual(status, 400)
        self.assertEqual(self.rows(), [])

    def test_health_checks_storage_without_pii(self):
        self.request(self.payload())
        status, body = self.request(None, method='GET')
        self.assertEqual(status, 200)
        self.assertNotIn('ffouladgar', json.dumps(body))
        with patch.object(server.sqlite3, 'connect', side_effect=sqlite3.OperationalError('private')):
            status, body = self.request(None, method='GET')
        self.assertEqual(status, 503)
        self.assertNotIn('private', json.dumps(body))

    def test_legacy_fallback_preserves_decimal_scores(self):
        payload = self.payload(literacy=91.67, tool_comp=50, workflow=25, mindset=100)
        del payload['dimensions']
        self.assertEqual(self.request(payload)[0], 200)
        self.assertEqual(self.rows()[0]['literacy'], 91.67)

    def test_additive_migrations_preserve_legacy_rows(self):
        with sqlite3.connect(server.DB) as conn:
            conn.execute('DROP TABLE leads')
            conn.execute('CREATE TABLE leads (id INTEGER PRIMARY KEY, email TEXT, score INTEGER, tier TEXT, literacy INTEGER, tool_comp INTEGER, workflow INTEGER, mindset INTEGER, answers TEXT, source TEXT, sent INTEGER, created_at TEXT)')
            conn.execute("INSERT INTO leads VALUES (6354, 'visitor@owned.invalid', 94, 'Ready', 0, 0, 0, 0, '[]', 'quiz', 0, 'legacy')")
        before = self.rows()
        server.init_db()
        server.init_db()
        after = self.rows()
        self.assertEqual([{key: row[key] for key in before[0]} for row in after], before)
        self.assertIsNone(after[0]['submission_id'])
        self.assertIsNone(after[0]['provider_message_id'])

    def test_rate_and_body_guard_remain_enforced(self):
        self.assertEqual(self.request(self.payload(), headers={'Content-Length': str(server.guard.MAX_BODY + 1)})[0], 413)
        self.assertEqual(self.request(self.payload(), headers={'Content-Length': 'broken'})[0], 413)
        with patch.object(server.guard, 'allow', return_value=False):
            self.assertEqual(self.request(self.payload())[0], 429)
        self.assertEqual(self.rows(), [])

    def test_sql_insert_failure_does_not_claim_queued(self):
        with sqlite3.connect(server.DB) as conn:
            conn.execute("CREATE TRIGGER reject_insert BEFORE INSERT ON leads BEGIN SELECT RAISE(ABORT, 'disk failure simulation'); END")
        status, body = self.request(self.payload())
        self.assertEqual(status, 503)
        self.assertNotIn('queued', body)
        self.assertEqual(self.rows(), [])


if __name__ == '__main__':
    unittest.main()
