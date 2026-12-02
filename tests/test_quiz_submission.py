"""Local-only browser regressions. Every remote request is intercepted, never sent.
Run: python tests/test_quiz_submission.py [--json /scratch/results.json]
Requires Playwright and installed Chrome; no live webhook or email service used.
"""
import argparse
import json
from pathlib import Path
import unittest
from playwright.sync_api import sync_playwright

QUIZ = Path(__file__).resolve().parents[1] / 'quiz.html'


class QuizSubmissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel='chrome', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.context = self.browser.new_context(service_workers='block')
        self.page = self.context.new_page()
        self.page.set_default_timeout(2500)
        self.routes = []
        self.pending_routes = []
        self.payloads = []
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.context.route('**/*', self.intercept)
        self.page.goto(QUIZ.as_uri())
        self.page.evaluate('startQuiz(); A = Array(12).fill(1); show();')

    def intercept(self, route):
        if route.request.url.startswith('file:'):
            route.continue_()
        elif route.request.method == 'POST':
            self.payloads.append(route.request.post_data_json)
            self.routes.append(route)
            self.pending_routes.append(route)
        else:
            route.abort()

    def tearDown(self):
        # Release held route handlers even when a test fails mid-request.
        self.page.evaluate('() => { window.fetch = () => new Promise(() => {}); }')
        for route in self.pending_routes:
            route.abort()
        self.context.unroute_all(behavior='ignoreErrors')
        self.context.close()
        self.assertEqual(self.errors, [])

    def submit(self, email='quiz-test@example.com'):
        self.page.locator('#emailInp').fill(email)
        self.page.locator('#emailBtn').click()
        self.wait_calls(1)

    def wait_calls(self, count):
        for _ in range(100):
            if len(self.routes) >= count:
                return
            self.page.wait_for_timeout(20)
        self.fail(f'Expected {count} requests, got {len(self.routes)}')

    def respond(self, index, status=200):
        self.pending_routes.remove(self.routes[index])
        self.routes[index].fulfill(status=status, content_type='application/json',
                                   body=json.dumps({'status': 'ok', 'queued': True}))

    def abort(self, index):
        self.pending_routes.remove(self.routes[index])
        self.routes[index].abort('internetdisconnected')

    def fail_pair(self, first, http=False):
        if http:
            self.respond(first, 503)
        else:
            self.abort(first)
        self.wait_calls(first + 2)
        if http:
            self.respond(first + 1, 503)
        else:
            self.abort(first + 1)
        self.page.wait_for_function("document.getElementById('emailBtn') && !document.getElementById('emailBtn').disabled")
        self.assertIn('Try Again', self.page.locator('#emailBtn').inner_text())
        self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.assertIn('could not confirm', self.page.locator('#emailStatus').inner_text())
        self.page.wait_for_timeout(50)
        self.assertEqual(len(self.routes), first + 2, 'Only one automatic retry allowed')

    def test_html_success_response_is_not_a_capture_acknowledgment(self):
        self.submit()
        for index in range(2):
            self.wait_calls(index + 1)
            self.pending_routes.remove(self.routes[index])
            self.routes[index].fulfill(status=200, content_type='text/html', body='<html>Unrelated gateway page</html>')
        self.page.wait_for_function("document.getElementById('emailBtn') && !document.getElementById('emailBtn').disabled")
        self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.assertIn('Try Again', self.page.locator('#emailBtn').inner_text())

    def test_request_timeout_aborts_each_attempt_and_releases_form(self):
        self.page.clock.install()
        self.page.evaluate('''() => {
            window.abortSignals = [];
            const Original = window.AbortController;
            window.AbortController = class extends Original {
                constructor() { super(); window.abortSignals.push(this.signal); }
            };
        }''')
        self.submit()
        self.page.clock.fast_forward(14000)
        self.assertEqual(len(self.routes), 1)
        self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.page.clock.fast_forward(1100)
        self.wait_calls(2)
        self.page.clock.fast_forward(15100)
        self.page.wait_for_function("document.getElementById('emailBtn') && !document.getElementById('emailBtn').disabled")
        self.assertEqual(self.page.evaluate('window.abortSignals.map(s => s.aborted)'), [True, True])
        self.assertIn('Try Again', self.page.locator('#emailBtn').inner_text())
        self.assertEqual(self.page.locator('#emailInp').input_value(), 'quiz-test@example.com')
        self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.page.clock.fast_forward(60000)
        self.assertEqual(len(self.routes), 2)

    def test_idempotency_survives_automatic_and_manual_retries(self):
        self.submit()
        first_id = self.payloads[0].get('submission_id')
        self.assertRegex(first_id or '', r'^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$')
        self.fail_pair(0)
        self.page.locator('#emailBtn').click()
        self.wait_calls(3)
        self.fail_pair(2, http=True)
        self.assertEqual({p['submission_id'] for p in self.payloads}, {first_id})
        self.page.locator('#emailInp').fill('other@example.com')
        self.page.locator('#emailBtn').click()
        self.wait_calls(5)
        self.assertNotEqual(self.payloads[4]['submission_id'], first_id)
        self.fail_pair(4)
        self.page.locator('#emailInp').fill('quiz-test@example.com')
        self.page.evaluate('A[0] = 0')
        self.page.locator('#emailBtn').click()
        self.wait_calls(7)
        self.assertNotEqual(self.payloads[6]['submission_id'], first_id)
        self.fail_pair(6)
        self.page.evaluate('A[0] = 1')
        self.page.locator('#emailBtn').click()
        self.wait_calls(9)
        self.assertEqual(self.payloads[8]['submission_id'], first_id)
        self.respond(8)
        self.page.locator('.success-msg:visible').wait_for()

    def test_native_email_validation(self):
        for email in ['', 'not-an-email', 'e@', 'a@@example.com', 'a b@example.com']:
            self.page.locator('#emailInp').fill(email)
            self.page.locator('#emailBtn').click()
            self.page.wait_for_timeout(30)
            self.assertEqual(len(self.routes), 0, f'Invalid email {email!r} must never POST')
            self.assertFalse(self.page.locator('#emailInp').is_disabled())
            self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.assertIn('email', self.page.locator('#emailStatus').inner_text().lower())
        self.submit('quiz+test@example.com')
        self.respond(0)
        self.page.locator('.success-msg:visible').wait_for()

    def test_network_retry_can_succeed_without_early_success(self):
        self.submit()
        self.abort(0)
        self.wait_calls(2)
        self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.assertTrue(self.page.locator('#emailBtn').is_disabled())
        self.assertEqual(self.payloads[0], self.payloads[1])
        self.respond(1)
        self.page.locator('.success-msg:visible').wait_for()
        self.assertEqual(len(self.routes), 2)

    def test_http_failure_preserves_answers_email_and_manual_retry(self):
        answers = self.page.evaluate('A.slice()')
        self.submit()
        self.fail_pair(0, http=True)
        self.assertEqual(self.page.evaluate('A'), answers)
        self.assertEqual(self.page.locator('#emailInp').input_value(), 'quiz-test@example.com')
        self.assertFalse(self.page.locator('#emailInp').is_disabled())
        self.page.locator('#emailInp').press('Enter')
        self.wait_calls(3)
        self.respond(2)
        self.page.locator('.success-msg:visible').wait_for()

    def test_email_is_rendered_as_text_not_html(self):
        # Bypass validation only to independently test safe rendering at the sink.
        self.page.evaluate("() => { document.getElementById('emailInp').checkValidity = () => true; }")
        email = '<img/src=x/onerror=window.injected=true>@example.com'
        self.submit(email)
        self.respond(0)
        self.page.locator('.success-msg:visible').wait_for()
        self.assertEqual(self.page.locator('#savedEmail').text_content(), email)
        self.assertEqual(self.page.locator('#emailSec img').count(), 0)
        self.assertFalse(self.page.evaluate('Boolean(window.injected)'))

    def score_matrix(self, width):
        self.page.set_viewport_size({'width': width, 'height': 900})
        matrix = self.page.evaluate('''() => {
            const rows = [];
            for (let total = 12; total <= 48; total++) {
                document.getElementById('results').classList.add('hidden');
                startQuiz();
                let extra = total - 12;
                for (let i = 0; i < 12; i++) {
                    const value = 1 + Math.min(3, extra); extra -= value - 1;
                    document.querySelectorAll('.option')[4 - value].click();
                    document.getElementById('nextBtn').click();
                }
                rows.push({total, score: Number(document.querySelector('.score-number').textContent),
                    tier: document.querySelector('.tier-label').textContent,
                    dimensions: [...document.querySelectorAll('.dim-bar-fill')].map(e => parseInt(e.style.width)),
                    answers: A.map((a, i) => Q[i].o[a].v),
                    visible: !document.getElementById('results').classList.contains('hidden') &&
                        document.getElementById('quiz').classList.contains('hidden'),
                    overflow: document.documentElement.scrollWidth > innerWidth});
            }
            return rows;
        }''')
        self.assertEqual(len(matrix), 37)
        for row in matrix:
            score = int(row['total'] / 48 * 100 + 0.5)
            self.assertEqual(row['score'], score)
            tier = ('AI Leader' if score >= 80 else 'AI Competent' if score >= 55
                    else 'AI Curious' if score >= 35 else 'AI Beginner')
            self.assertTrue(row['tier'].startswith(tier))
            self.assertTrue(row['visible'])
            self.assertFalse(row['overflow'])
            self.assertEqual(row['dimensions'], [int(sum(row['answers'][i:i+3]) / 12 * 100 + 0.5)
                                                 for i in range(0, 12, 3)])
        self.assertEqual(len(self.routes), 0)
        self.assertEqual(self.page.evaluate('Q.length'), 12)

    def test_all_37_score_totals_desktop(self):
        self.score_matrix(1280)

    def test_all_37_score_totals_mobile(self):
        self.score_matrix(390)

    def test_navigation_preserves_selections(self):
        self.page.evaluate("document.getElementById('results').classList.add('hidden'); startQuiz();")
        self.assertTrue(self.page.locator('#nextBtn').is_disabled())
        self.page.locator('.option').nth(1).click()
        self.page.locator('#nextBtn').click()
        self.page.locator('.option').nth(2).click()
        self.page.locator('#prevBtn').click()
        self.assertEqual(self.page.evaluate('A'), [1, 2] + [None] * 10)
        self.assertIn('selected', self.page.locator('.option').nth(1).get_attribute('class') or '')
        self.page.locator('#nextBtn').click()
        self.assertIn('selected', self.page.locator('.option').nth(2).get_attribute('class') or '')

    def test_pending_then_acknowledged_success(self):
        self.submit()
        self.assertEqual(self.page.locator('#emailInp').count(), 1,
                         'Pending submission must preserve the email field')
        self.assertTrue(self.page.locator('#emailBtn').is_disabled())
        self.assertTrue(self.page.locator('#emailInp').is_disabled())
        self.assertEqual(self.page.locator('.success-msg:visible').count(), 0)
        self.assertNotIn('Check Your Inbox', self.page.locator('#emailSec').inner_text())
        self.page.evaluate('save(); save();')
        self.assertEqual(len(self.routes), 1, 'Duplicate clicks must not submit twice')
        self.respond(0)
        self.page.locator('.success-msg:visible').wait_for()
        text = self.page.locator('#emailSec').inner_text()
        self.assertIn('saved', text.lower())
        self.assertIn('queued', text.lower())
        self.assertNotIn('Check Your Inbox', text)
        self.assertNotIn('delivered', text.lower())
        self.assertIn('quiz-test@example.com', text)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--json', type=Path)
    parser.add_argument('--html', type=Path, default=QUIZ, help='Local baseline HTML, never a URL')
    args, remaining = parser.parse_known_args()
    QUIZ = args.html.resolve()
    suite = (unittest.defaultTestLoader.loadTestsFromNames(remaining, module=__import__('__main__'))
             if remaining else unittest.defaultTestLoader.loadTestsFromTestCase(QuizSubmissionTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    report = {'tests': result.testsRun, 'passed': result.testsRun - len(result.failures) - len(result.errors),
              'failures': [{'test': str(test), 'detail': detail} for test, detail in result.failures],
              'errors': [{'test': str(test), 'detail': detail} for test, detail in result.errors],
              'local_html': str(QUIZ), 'remote_requests_intercepted': True}
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2))
    raise SystemExit(not result.wasSuccessful())
