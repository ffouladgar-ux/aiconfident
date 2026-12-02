#!/usr/bin/env python3
"""Probe the stable quiz capture path, including a marked database canary.

No git writes, rotating URLs, visitor sends, or unrelated gateway edits.
"""
import argparse
import json
import os
import pathlib
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import uuid

STABLE = 'https://leahs-macbook-pro.taild256a4.ts.net/quiz'
HOME = pathlib.Path.home()

def request(url, method='GET', payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {'User-Agent': 'quiz-health/1.0', 'Origin': 'https://ffouladgar-ux.github.io'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if method == 'OPTIONS':
        headers.update({'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type'})
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as res:
        return res.status, dict(res.headers), res.read().decode()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--quiet', action='store_true')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    public = os.environ.get('QUIZ_PUBLIC_URL', STABLE).rstrip('/')
    parsed = urllib.parse.urlsplit(public)
    local_test = os.environ.get('QUIZ_HEALTH_TEST_LOCAL') == '1' and parsed.hostname == '127.0.0.1' and parsed.scheme == 'http'
    if public != STABLE and not local_test:
        print('FAIL unexpected quiz endpoint; refusing retargeting')
        return 1
    page = os.environ.get('PAGE_URL', 'https://ffouladgar-ux.github.io/aiconfident/quiz.html')
    local = os.environ.get('LOCAL_URL', 'http://127.0.0.1:18081').rstrip('/')
    db_path = os.environ.get('DB', str(HOME / '.hermes/quiz_leads.db'))
    passed = []
    try:
        for label, url in [('local', local + '/health'), ('public', public + '/health')]:
            status, _, text = request(url)
            if status != 200 or json.loads(text).get('status') != 'alive':
                raise ValueError(label + ' endpoint is not the quiz webhook')
            passed.append(label + ' quiz JSON health')
        _, _, html = request(page)
        found = re.search(r"const WEBHOOK_URL\s*=\s*'([^']+)';", html)
        deployed = os.environ.get('FAKE_DEPLOYED_URL') or (found.group(1) if found else '')
        if args.self_test:
            deployed = 'https://bogus-ephemeral-host.trycloudflare.com'
        if deployed != public:
            raise ValueError('URL MISMATCH: deployed quiz is not using the approved stable endpoint')
        passed.append('published endpoint identity')
        status, headers, _ = request(public + '/webhook', 'OPTIONS')
        # urllib preserves header capitalization as sent by the server.
        cors = {k.lower(): v for k, v in headers.items()}
        if status != 200 or cors.get('access-control-allow-origin') not in ('*', 'https://ffouladgar-ux.github.io'):
            raise ValueError('public CORS preflight failed')
        if 'POST' not in cors.get('access-control-allow-methods', '') or 'content-type' not in cors.get('access-control-allow-headers', '').lower():
            raise ValueError('public CORS methods/headers failed')
        passed.append('public CORS preflight')
        marker = 'e2e-canary+' + uuid.uuid4().hex + '@hermes.local'
        payload = {'email': marker, 'score': 0, 'tier': 'E2E-CANARY', 'dimensions': {d: 0 for d in ('literacy', 'tool_comp', 'workflow', 'mindset')}, 'answers': [], 'source': 'e2e-canary', 'submission_id': uuid.uuid4().hex}
        status, _, body = request(public + '/webhook', 'POST', payload)
        if status != 200 or json.loads(body).get('status') != 'ok':
            raise ValueError('public canary capture rejected')
        conn = sqlite3.connect('file:' + urllib.parse.quote(db_path) + '?mode=rw', uri=True, timeout=10)
        try:
            row = conn.execute('SELECT id,source,sent FROM leads WHERE email=?', (marker,)).fetchone()
            if not row or row[1] != 'e2e-canary' or row[2] != 0:
                raise ValueError('canary not stored with safe provenance and unsent status')
            # Keep only this marked canary; never modify a visitor row.
            conn.execute("DELETE FROM leads WHERE source='e2e-canary' AND tier='E2E-CANARY' AND email LIKE 'e2e-canary+%@hermes.local' AND id<>?", (row[0],))
            conn.commit()
        finally:
            conn.close()
        passed.append('public canary stored and excluded from delivery')
    except (OSError, ValueError, sqlite3.Error, urllib.error.URLError, KeyError) as err:
        if args.self_test and 'MISMATCH' in str(err):
            print('SELF-TEST OK: deployed URL mismatch fails closed')
            return 0
        print('capture-e2e-check: FAIL after %d checks: %s' % (len(passed), err))
        return 1
    if args.self_test:
        print('SELF-TEST FAIL: forced mismatch was accepted')
        return 1
    if args.quiet:
        print('[SILENT]')
    else:
        for check in passed:
            print('  OK ' + check)
        print('capture-e2e-check: PASSED — %d stable-path checks' % len(passed))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
