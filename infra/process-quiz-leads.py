#!/usr/bin/env python3
"""Send transactional quiz reports from the SQLite queue using Resend.

Fail closed when the runtime policy is unavailable or invalid. No marketing,
BCC, enrollment or secondary notification is sent by this processor.
"""
import argparse
from contextlib import closing, contextmanager, nullcontext
import fcntl
import json
import os
import sqlite3
import urllib.request
from pathlib import Path
import re
import sys


class ProcessorError(Exception):
    """Safe-to-log operational error; never include provider bodies or keys."""


def valid_email(value):
    if not isinstance(value, str) or len(value) > 254 or value.count('@') != 1:
        return False
    local, domain = value.split('@')
    if (not local or len(local) > 64 or local.startswith('.') or local.endswith('.') or
            '..' in local or re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+", local) is None):
        return False
    labels = domain.split('.')
    return (len(labels) >= 2 and re.fullmatch('[A-Za-z]{2,}', labels[-1]) is not None and
            all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                is not None for label in labels))


def unique_policy_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate policy field')
        result[key] = value
    return result


def load_policy(path):
    try:
        policy = json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=unique_policy_fields)
    except (OSError, ValueError):
        raise ProcessorError('Policy missing or malformed') from None
    if (not isinstance(policy, dict) or
            set(policy) != {'held_lead_ids', 'test_only', 'test_recipients'} or
            not isinstance(policy['held_lead_ids'], list) or
            any(type(n) is not int or n <= 0 for n in policy['held_lead_ids']) or
            type(policy['test_only']) is not bool or
            not isinstance(policy['test_recipients'], list) or
            any(not valid_email(email) for email in policy['test_recipients'])):
        raise ProcessorError('Invalid policy schema')
    return policy


def eligible(lead, policy):
    if lead['id'] in {6354, *policy['held_lead_ids']}:
        return False
    if (str(lead['source']).strip().lower() == 'e2e-canary' or
            str(lead['tier']).strip().upper() == 'E2E-CANARY' or not valid_email(lead['email'])):
        return False
    email = lead['email'].lower()
    domain = email.split('@')[1]
    reserved = ('example.com', 'example.org', 'example.net', 'test.com', 'test.org', 'test.net',
                'example', 'test', 'invalid', 'localhost', 'local')
    if any(domain == item or domain.endswith('.' + item) for item in reserved):
        return False
    return not policy['test_only'] or email in {item.lower() for item in policy['test_recipients']}


DIMENSIONS = (
    ('literacy', 'AI Literacy', 'Compare an AI answer with a reliable source and note its limitations.'),
    ('tool_comp', 'Tool Competency', 'Practice one prompt with a clear goal, context and output format; check the result.'),
    ('workflow', 'Workflow Integration', 'Choose one recurring task, test an AI-assisted version, and compare time and quality before adopting it.'),
    ('mindset', 'Mindset Readiness', 'Try one small, low-risk AI experiment and write down what you learned.'),
)


def report(lead):
    for key in ('score', *(item[0] for item in DIMENSIONS)):
        value = lead[key]
        if type(value) not in (int, float) or not 0 <= value <= 100:
            raise ProcessorError('Invalid quiz score; report not sent')
    lines = ['Your AI Confidence Score is ready.', '',
             f"Overall Score: {lead['score']}/100 ({lead['score']}%)", f"Tier: {lead['tier']}", '',
             'Dimension Scores:']
    for key, label, _ in DIMENSIONS:
        lines.append(f"  {label}: {lead[key]}%")
    key, label, advice = min(DIMENSIONS, key=lambda item: lead[item[0]])
    lines.extend(['', f'Priority action: {label} ({lead[key]}%)', advice, '',
                  'Use non-sensitive information and review AI outputs before relying on them.', '',
                  'Fadi Fouladgar', 'AI CONFIDENT'])
    return '\n'.join(lines)


def load_api_key(home):
    """Resolve on every invocation; never execute dotenv content or log secrets."""
    names = ('RESEND_FULL_API_KEY', 'RESEND_API_KEY')
    files = {}
    for filename, allowed in (('.env', names), ('hitw_sender.env', ('RESEND_API_KEY',))):
        try:
            lines = (home / filename).read_text(encoding='utf-8').splitlines()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError):
            raise ProcessorError('Unable to read credential file') from None
        values = {}
        for line in lines:
            line = line.strip()
            if line.startswith('export '):
                line = line[7:].lstrip()
            name, sep, value = line.partition('=')
            if sep and name.strip() in allowed:
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                    value = value[1:-1]
                else:
                    value = value.split(' #', 1)[0].strip()
                values[name.strip()] = value.strip()
        files[filename] = values
    # Prefer the explicitly configured full key over legacy send-key placeholders.
    candidates = (os.environ.get('RESEND_FULL_API_KEY'),
                  files.get('.env', {}).get('RESEND_FULL_API_KEY'),
                  os.environ.get('RESEND_API_KEY'),
                  files.get('hitw_sender.env', {}).get('RESEND_API_KEY'),
                  files.get('.env', {}).get('RESEND_API_KEY'))
    for value in candidates:
        if value and value.strip():
            return value.strip()
    raise ProcessorError('Resend API key is missing')


@contextmanager
def exclusive_lock(db):
    """Keep the same lock inode across runs; hold through provider and DB commit."""
    with Path(str(db.resolve()) + '.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProcessorError('Another quiz processor holds the lock') from None
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def main(argv=None, *, db_path=None, policy_path=None, secrets_dir=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only-id', type=int)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    home = Path(secrets_dir) if secrets_dir is not None else Path.home() / '.hermes'
    try:
        policy = load_policy(policy_path if policy_path is not None else home / 'quiz-email-policy.json')
        api_key = load_api_key(home)
        db = Path(db_path) if db_path is not None else home / 'quiz_leads.db'
        preview = args.dry_run or args.check
        uri = db.resolve().as_uri() + ('?mode=ro' if preview else '?mode=rw')
        with (nullcontext() if preview else exclusive_lock(db)), closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if not preview and 'provider_message_id' not in {row[1] for row in conn.execute('PRAGMA table_info(leads)')}:
                conn.execute('ALTER TABLE leads ADD COLUMN provider_message_id TEXT')
            query = 'SELECT * FROM leads WHERE sent=0'
            params = ()
            if args.only_id is not None:
                query += ' AND id=?'
                params = (args.only_id,)
            leads = [lead for lead in conn.execute(query + ' ORDER BY id', params).fetchall()
                     if eligible(lead, policy)]
            if preview:
                print(f'Eligible unsent reports: {len(leads)} (preview; no sends)')
                return 0
            for lead in leads:
                payload = {'from': 'Fadi Fouladgar <fadi@x40yourclients.fr>',
                           'reply_to': 'ffouladgar@gmail.com', 'to': [lead['email']],
                           "subject": f"Your AI Confidence Score: {lead['score']}/100", 'text': report(lead)}
                request = urllib.request.Request(
                    'https://api.resend.com/emails', data=json.dumps(payload).encode(),
                    headers={'Authorization': 'Bearer ' + api_key,
                             'Content-Type': 'application/json', 'User-Agent': 'resend-python/3.0.0',
                             'Idempotency-Key': f"quiz-report-{lead['id']}"}, method='POST')
                try:
                    with urllib.request.urlopen(request, timeout=30) as response:
                        if not 200 <= response.status < 300:
                            raise ProcessorError('Resend rejected request')
                        result = json.loads(response.read())
                except (OSError, ValueError):
                    raise ProcessorError('Resend request failed') from None
                message_id = result.get('id') if isinstance(result, dict) else None
                if not isinstance(message_id, str) or not message_id.strip():
                    raise ProcessorError('Resend did not return an accepted message id')
                conn.execute('UPDATE leads SET sent=1, provider_message_id=? WHERE id=? AND sent=0',
                             (message_id, lead['id']))
                conn.commit()
        return 0
    except ProcessorError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print('ERROR: Quiz queue storage unavailable or update failed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
