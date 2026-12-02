"""Offline processor contract tests: only temporary DBs and mocked urllib."""
import contextlib
import fcntl
from email.message import Message
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import urllib.error

SCRIPT = Path(__file__).with_name('process-quiz-leads.py')


class ProcessorTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.exists(), 'processor implementation is missing')
        spec = importlib.util.spec_from_file_location('quiz_processor', SCRIPT)
        assert spec is not None and spec.loader is not None
        self.processor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.processor)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.db = self.home / 'quiz_leads.db'
        self.policy = self.home / 'quiz-email-policy.json'
        self.policy.write_text(json.dumps({'held_lead_ids': [6354], 'test_only': False,
                                          'test_recipients': ['ffouladgar@gmail.com']}))
        with sqlite3.connect(self.db) as conn:
            conn.execute('CREATE TABLE leads (id INTEGER PRIMARY KEY, email TEXT, score INTEGER, '
                         'tier TEXT, literacy INTEGER, tool_comp INTEGER, workflow INTEGER, '
                         'mindset INTEGER, answers TEXT, source TEXT, sent INTEGER, created_at TEXT)')
        self.env = mock.patch.dict(os.environ, {'RESEND_FULL_API_KEY': 'unit-test-key'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.network = mock.patch('urllib.request.urlopen')
        self.urlopen = self.network.start()
        self.addCleanup(self.network.stop)
        self.urlopen.side_effect = AssertionError('unexpected network request')
        self.output = io.StringIO()

    def add_lead(self, lid=1, **overrides):
        values = dict(id=lid, email='person@gmail.com', score=70, tier='AI Ready',
                      literacy=80, tool_comp=60, workflow=40, mindset=100,
                      answers='[4,3,2,1]', source='quiz', sent=0, created_at='2026-01-01')
        values.update(overrides)
        with sqlite3.connect(self.db) as conn:
            conn.execute('INSERT INTO leads (' + ','.join(values) + ') VALUES (' +
                         ','.join('?' for _ in values) + ')', list(values.values()))

    def rows(self):
        with sqlite3.connect(self.db) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute('SELECT * FROM leads ORDER BY id')]

    def run_processor(self, *args):
        with contextlib.redirect_stdout(self.output), contextlib.redirect_stderr(self.output):
            return self.processor.main(list(args), db_path=self.db, policy_path=self.policy,
                                       secrets_dir=self.home)

    def accept(self, status=200, body=b'{"id":"resend-message-1"}'):
        response = mock.MagicMock()
        response.status = status
        response.read.return_value = body
        self.urlopen.side_effect = None
        self.urlopen.return_value.__enter__.return_value = response

    def test_accepted_resend_id_is_persisted_additively(self):
        self.add_lead()
        self.add_lead(2, sent=1)
        before = self.rows()
        self.accept()
        self.assertEqual(self.run_processor('--only-id', '1'), 0)
        self.urlopen.assert_called_once()
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api.resend.com/emails')
        self.assertEqual(request.method, 'POST')
        self.assertEqual(request.get_header('User-agent'), 'resend-python/3.0.0')
        self.assertEqual(request.get_header('Idempotency-key'), 'quiz-report-1')
        payload = json.loads(request.data)
        self.assertEqual(payload['from'], 'Fadi Fouladgar <fadi@x40yourclients.fr>')
        self.assertEqual(payload['reply_to'], 'ffouladgar@gmail.com')
        self.assertEqual(payload['to'], ['person@gmail.com'])
        self.assertNotIn('bcc', payload)
        self.assertNotIn('cc', payload)
        rows = self.rows()
        self.assertEqual(rows[0]['sent'], 1)
        self.assertEqual(rows[0]['provider_message_id'], 'resend-message-1')
        for original, after in zip(before, rows):
            for field, value in original.items():
                if field != 'sent':
                    self.assertEqual(after[field], value)
        self.assertEqual(self.run_processor(), 0)
        self.urlopen.assert_called_once()

    def test_rejection_never_marks_sent_and_retry_key_is_stable(self):
        self.add_lead()
        responses = [(401, b'{"id":"fake","secret":"unit-test-key"}'),
                     (429, b'{"id":"fake"}'), (500, b'{"id":"fake"}'),
                     (200, b'{"error":"rejected"}'), (200, b'{"id":""}'),
                     (202, b'{"id":"   "}'), (200, b'{"id":7}'),
                     (200, b'[]'), (200, b'not-json')]
        for status, body in responses:
            with self.subTest(status=status, body=body):
                self.accept(status, body)
                self.assertNotEqual(self.run_processor(), 0)
                self.assertEqual(self.rows()[0]['sent'], 0)
                self.assertIsNone(self.rows()[0]['provider_message_id'])
        for error in [urllib.error.HTTPError('https://api.resend.com/emails', 401,
                                             'unit-test-key', Message(), None),
                      urllib.error.URLError('unit-test-key'), TimeoutError('unit-test-key')]:
            self.urlopen.side_effect = error
            self.assertNotEqual(self.run_processor(), 0)
            self.assertEqual(self.rows()[0]['sent'], 0)
        self.accept(201)
        self.assertEqual(self.run_processor(), 0)
        self.assertEqual(self.rows()[0]['sent'], 1)
        keys = [call.args[0].get_header('Idempotency-key') for call in self.urlopen.call_args_list]
        self.assertEqual(set(keys), {'quiz-report-1'})
        self.assertNotIn('unit-test-key', self.output.getvalue())

    def test_credentials_are_loaded_each_run_without_leaking(self):
        self.add_lead()
        os.environ.clear()
        self.assertNotEqual(self.run_processor(), 0)
        self.urlopen.assert_not_called()
        self.assertEqual(self.rows()[0]['sent'], 0)
        sources = [('env-full', 'RESEND_FULL_API_KEY', None),
                   ('env-send', 'RESEND_API_KEY', None),
                   ('file-full', 'RESEND_FULL_API_KEY', '.env'),
                   ('file-send', 'RESEND_API_KEY', '.env'),
                   ('sender-file', 'RESEND_API_KEY', 'hitw_sender.env')]
        for lid, (value, name, filename) in enumerate(sources, 10):
            with self.subTest(source=value):
                os.environ.clear()
                for path in (self.home / '.env', self.home / 'hitw_sender.env'):
                    path.unlink(missing_ok=True)
                if filename:
                    (self.home / filename).write_text(f'# test fixture\nexport {name}="{value}"\n')
                else:
                    os.environ[name] = value
                self.add_lead(lid)
                self.accept()
                self.assertEqual(self.run_processor('--only-id', str(lid)), 0)
                self.assertEqual(self.urlopen.call_args.args[0].get_header('Authorization'), 'Bearer ' + value)
                self.assertNotIn(value, self.output.getvalue())

    def test_holds_canaries_invalid_recipients_and_test_policy(self):
        fixtures = [(6354, {}), (8, {}), (2, {'source': 'e2e-canary'}),
                    (3, {'tier': 'E2E-CANARY'}), (4, {'email': 'canary@hermes.local'}),
                    (5, {'email': 'bad'}), (6, {'email': 'test@example.com'}),
                    (7, {'email': 'a@test.com'}), (9, {'email': 'a@sub.example.org'}),
                    (10, {'email': 'a@sample.test'}), (11, {'email': 'a@example.net'}),
                    (12, {'email': 'a@host.invalid'}), (13, {'email': 'a@localhost'}),
                    (14, {'email': '.a@gmail.com'}), (15, {'email': 'a..b@gmail.com'}),
                    (16, {'email': 'a@-gmail.com'}), (17, {'email': 'a@gmail..com'}),
                    (18, {'email': 'a@gmail.com\nBcc: other@gmail.com'})]
        for lid, fields in fixtures:
            self.add_lead(lid, **fields)
        self.policy.write_text(json.dumps({'held_lead_ids': [8], 'test_only': False,
                                          'test_recipients': ['ffouladgar@gmail.com']}))
        for lid, _ in fixtures:
            self.assertEqual(self.run_processor('--only-id', str(lid)), 0)
        self.assertEqual(self.run_processor(), 0)
        self.urlopen.assert_not_called()
        self.assertTrue(all(row['sent'] == 0 for row in self.rows()))
        self.policy.write_text(json.dumps({'held_lead_ids': [], 'test_only': True,
                                          'test_recipients': ['ffouladgar@gmail.com']}))
        self.add_lead(30)
        self.assertEqual(self.run_processor('--only-id', '30'), 0)
        self.urlopen.assert_not_called()
        self.add_lead(31, email='ffouladgar@gmail.com')
        self.accept()
        self.assertEqual(self.run_processor('--only-id', '31'), 0)
        self.urlopen.assert_called_once()
        # Reading policy again must see that this recipient is no longer allowed.
        self.policy.write_text(json.dumps({'held_lead_ids': [], 'test_only': True,
                                          'test_recipients': []}))
        self.add_lead(32, email='ffouladgar@gmail.com')
        self.assertEqual(self.run_processor('--only-id', '32'), 0)
        self.urlopen.assert_called_once()

    def test_preview_modes_never_write_or_send(self):
        self.add_lead()
        original = self.db.read_bytes()
        for mode in ('--dry-run', '--check'):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_processor(mode), 0)
                self.assertEqual(self.db.read_bytes(), original)
                self.urlopen.assert_not_called()
        self.assertIn('Eligible unsent reports: 1', self.output.getvalue())

    def test_report_contains_accurate_scores_and_priority_action(self):
        self.add_lead()
        self.accept()
        self.assertEqual(self.run_processor(), 0)
        payload = json.loads(self.urlopen.call_args.args[0].data)
        text = payload['text']
        for expected in ('Overall Score: 70/100 (70%)', 'Tier: AI Ready', 'AI Literacy: 80%',
                         'Tool Competency: 60%', 'Workflow Integration: 40%', 'Mindset Readiness: 100%',
                         'Priority action: Workflow Integration', 'one recurring task'):
            self.assertIn(expected, text)
        for forbidden in ('stripe', 'enroll', 'weekly tips', 'buy.', 'http'):
            self.assertNotIn(forbidden, text.lower())
        self.assertEqual(payload['subject'], 'Your AI Confidence Score: 70/100')

    def test_lock_blocks_competing_worker_then_releases(self):
        self.add_lead()
        original = self.db.read_bytes()
        lock_path = Path(str(self.db.resolve()) + '.lock')
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertNotEqual(self.run_processor(), 0)
            self.urlopen.assert_not_called()
            self.assertEqual(self.db.read_bytes(), original)
        self.accept()
        def accept_under_lock(request, timeout):
            with lock_path.open('a') as contender:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.urlopen.return_value
        self.urlopen.side_effect = accept_under_lock
        self.assertEqual(self.run_processor(), 0)
        self.assertEqual(self.rows()[0]['sent'], 1)
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertTrue(lock_path.exists(), 'never unlink an advisory lock inode')

    def test_db_failure_after_acceptance_keeps_sent_and_id_atomic(self):
        self.add_lead()
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TRIGGER reject_update BEFORE UPDATE ON leads BEGIN SELECT RAISE(FAIL, 'reject'); END")
        self.accept()
        self.assertNotEqual(self.run_processor(), 0)
        row = self.rows()[0]
        self.assertEqual(row['sent'], 0)
        self.assertIsNone(row['provider_message_id'])
        with sqlite3.connect(self.db) as conn:
            conn.execute('DROP TRIGGER reject_update')
        self.assertEqual(self.run_processor(), 0)
        self.assertEqual(self.rows()[0]['sent'], 1)
        self.assertEqual({call.args[0].get_header('Idempotency-key')
                          for call in self.urlopen.call_args_list}, {'quiz-report-1'})

    def test_strict_policy_rejects_duplicate_fields(self):
        self.add_lead()
        original = self.db.read_bytes()
        self.policy.write_text('{"held_lead_ids":[],"test_only":true,"test_only":false,"test_recipients":[]}')
        self.assertNotEqual(self.run_processor('--check'), 0)
        self.assertEqual(self.db.read_bytes(), original)
        self.urlopen.assert_not_called()

    def test_invalid_report_scores_fail_before_network(self):
        self.add_lead()
        for field in ('score', 'literacy', 'tool_comp', 'workflow', 'mindset'):
            for invalid in (-1, 101, None, 'not-a-score'):
                with self.subTest(field=field, value=invalid):
                    with sqlite3.connect(self.db) as conn:
                        conn.execute(f'UPDATE leads SET {field}=? WHERE id=1', (invalid,))
                    self.assertNotEqual(self.run_processor(), 0)
                    self.assertEqual(self.rows()[0]['sent'], 0)
                    self.urlopen.assert_not_called()
            with sqlite3.connect(self.db) as conn:
                conn.execute(f'UPDATE leads SET {field}=70 WHERE id=1')

    def test_policy_fail_closed(self):
        self.add_lead()
        before = self.db.read_bytes()
        malformed = [None, '{broken', '{}', '[]',
                     json.dumps({'held_lead_ids': [], 'test_only': 'false', 'test_recipients': []}),
                     json.dumps({'held_lead_ids': [True], 'test_only': False, 'test_recipients': []}),
                     json.dumps({'held_lead_ids': [], 'test_only': False, 'test_recipients': ['bad']}),
                     json.dumps({'held_lead_ids': [], 'test_only': False, 'test_recipients': [], 'extra': 1})]
        for value in malformed:
            with self.subTest(value=value):
                if value is None:
                    self.policy.unlink(missing_ok=True)
                else:
                    self.policy.write_text(value)
                self.assertNotEqual(self.run_processor(), 0)
                self.assertEqual(self.db.read_bytes(), before)
        self.urlopen.assert_not_called()

    def test_file_full_key_beats_legacy_short_send_placeholder(self):
        os.environ.clear()
        os.environ['RESEND_API_KEY'] = 'placeholder'
        (self.home / '.env').write_text('RESEND_FULL_API_KEY="re_owned_test_credential_1234567890123"\n')
        self.add_lead()
        self.accept()
        self.assertEqual(self.run_processor(), 0)
        self.assertEqual(self.urlopen.call_args.args[0].get_header('Authorization'),
                         'Bearer re_owned_test_credential_1234567890123')


if __name__ == '__main__':
    unittest.main()
