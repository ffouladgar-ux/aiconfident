# Quiz capture and transactional reports

This directory versions the existing locally deployed quiz infrastructure. It is not a new hosted application. The public page remains `../quiz.html` on GitHub Pages.

## Flow

1. Quiz scoring runs locally in the browser, independent of email delivery.
2. The browser POSTs its answers and a stable `submission_id` to the approved persistent HTTPS `/quiz` route.
3. The loopback server on port 18081 validates and commits to `~/.hermes/quiz_leads.db` before acknowledging `status:ok, queued:true`.
4. The existing active n8n **Quiz Lead Emailer** schedule invokes `~/.hermes/scripts/process-quiz-leads.sh` every 5 minutes.
5. The processor reads the runtime policy, skips held/canary/reserved recipients, and sends a single transactional report through Resend. A returned provider message ID is stored with `sent=1`. This means provider acceptance, not independent proof of inbox delivery.

## Deployment

After tests and independent review, explicitly publish the frontend through the existing GitHub Pages branch. Install the matching implementations and wrappers from this directory into `~/.hermes/scripts/` atomically, retaining local rollback copies. The existing `com.fadi.quiz-webhook` launch agent runs the server on Python 3.9; `launchctl kickstart -k gui/$(id -u)/com.fadi.quiz-webhook` reloads the code. No gateway restart or launch-agent reinstall is needed.

The shared `_webhook_guard.py` is an existing local helper in `~/.hermes/scripts/`. It supplies the existing body/rate limits and is intentionally not duplicated or modified here.

`process-quiz-leads.sh` pins the existing `~/venvs/hermes-cron/bin/python` runtime and forwards CLI arguments. The script loads credentials from existing environment/dotenv sources at invocation; no keys belong in this repository. The sending domain must already be verified in Resend.

## Explicit send policy

`~/.hermes/quiz-email-policy.json` is private, not committed. All fields are required:

```json
{
  "held_lead_ids": [],
  "test_only": true,
  "test_recipients": ["an-owned-test-inbox@example.org"]
}
```

Missing, malformed or duplicate-key policies fail closed. Keep actual held submission IDs in the live policy. `--only-id` never bypasses holds, reserved-address filtering, or test-only restrictions. `--check` and `--dry-run` are read-only previews, not provider-authentication tests. Do not remove a visitor hold or resend old reports without explicit approval.

## Stable endpoint supervision

`quiz-tunnel-keepalive.sh` is the legacy scheduler entry point and now delegates to `quiz-stable-supervisor.py`. It checks the existing supervised local server, restores only the approved `/quiz` path on an already-public Tailscale Funnel listener, and runs an end-to-end canary. It refuses to enable Funnel on a private listener. Existing unrelated handlers must remain unchanged.

`capture-e2e-check.sh` delegates to `quiz-stable-health.py`: local JSON health, public JSON health, published endpoint equality, public CORS, and a marked database canary. Canary rows are retained separately from prospects and are never emailed. `--self-test` proves an endpoint mismatch fails closed.

`quiz-url-deploy.sh` is now a **read-only published-URL verifier**. It cannot reset a checkout, commit, push, or rotate a URL. Publication is a separately reviewed action, not an automatic health-check side effect. The old quick-tunnel process can be retired only after the stable route and published page are verified.

## Regression commands

Use an environment with Playwright and installed Chrome for browser tests:

```sh
python -m pytest tests infra -q
```

The backend also runs on the actual launch-agent interpreter:

```sh
/usr/bin/python3 -m unittest infra.test_quiz_server infra.test_quiz_processor -v
```

All tests use intercepted browser requests, isolated local HTTP servers/databases, or mocked provider calls. No test sends an email or modifies the production lead database. Production acceptance is separate: submit once from the deployed page to an owned inbox, verify the exact saved values and provider ID, then verify the corresponding received message without changing its read state.
