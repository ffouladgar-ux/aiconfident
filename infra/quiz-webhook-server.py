#!/usr/bin/env python3
"""Capture quiz submissions durably; scheduled processor owns report delivery."""
import json, os, sqlite3, sys
import re
from contextlib import closing
from http.server import HTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, os.path.expanduser("~/.hermes/scripts"))
import _webhook_guard as guard

DB = os.path.expanduser("~/.hermes/quiz_leads.db")
HOST = "127.0.0.1"  # localhost only; public access terminates at the approved HTTPS tunnel
PORT = 18081

def init_db():
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL,
        score INTEGER NOT NULL,
        tier TEXT NOT NULL,
        literacy INTEGER,
        tool_comp INTEGER,
        workflow INTEGER,
        mindset INTEGER,
        answers TEXT,
        source TEXT DEFAULT 'quiz',
        sent INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    columns = {row[1] for row in conn.execute('PRAGMA table_info(leads)')}
    for name in ('submission_id', 'provider_message_id'):
        if name not in columns:
            conn.execute('ALTER TABLE leads ADD COLUMN ' + name + ' TEXT')
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS leads_submission_id_unique ON leads(submission_id) WHERE submission_id IS NOT NULL')
    conn.commit()
    conn.close()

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


def valid_payload(data):
    if not isinstance(data, dict) or not valid_email(data.get('email', '').strip() if isinstance(data.get('email'), str) else None):
        return False
    if not isinstance(data.get('dimensions', {}), dict) or not isinstance(data.get('answers', []), list):
        return False
    for key in ('score', 'literacy', 'tool_comp', 'workflow', 'mindset'):
        value = data.get('dimensions', {}).get(key, data.get(key, 0)) if key != 'score' else data.get(key, 0)
        if type(value) not in (int, float) or not 0 <= value <= 100:
            return False
    for key, default in (('tier', 'Beginner'), ('source', 'quiz')):
        value = data.get(key, default)
        if not isinstance(value, str) or not value.strip() or len(value) > 100:
            return False
    sid = data.get('submission_id')
    if sid is not None and (not isinstance(sid, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', sid) is None):
        return False
    return True


class QuizHandler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self):
        # Public endpoint behind a tunnel: cap the body before reading it and
        # cap the request rate per client, so a stranger cannot exhaust memory
        # or flood the lead database. Both checks are logged.
        ip = guard.client_ip(self)
        if guard.too_big(self):
            guard.log("reject", route=self.path, ip=ip, why="body-too-large")
            self._respond(413, {"error": "Payload too large"})
            return
        if not guard.allow(ip):
            guard.log("reject", route=self.path, ip=ip, why="rate-limit")
            self._respond(429, {"error": "Too many requests"})
            return
        content_len = int(self.headers.get("Content-Length", 0))
        if content_len <= 0 or self.headers.get('Transfer-Encoding'):
            self._respond(400, {'error': 'A positive Content-Length is required; chunked bodies are not supported'})
            return
        body = self.rfile.read(content_len)

        try:
            data = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            self._respond(400, {"error": "Invalid JSON"})
            return

        if not valid_payload(data):
            self._respond(400, {"error": "Invalid quiz payload or email"})
            return
        email = data["email"].strip().lower()

        score = data.get("score", 0)
        tier = data.get("tier", "Beginner")
        dimensions = data.get("dimensions", {})
        literacy = dimensions.get("literacy", data.get("literacy", 0))
        tool_comp = dimensions.get("tool_comp", data.get("tool_comp", 0))
        workflow = dimensions.get("workflow", data.get("workflow", 0))
        mindset = dimensions.get("mindset", data.get("mindset", 0))
        answers = json.dumps(data.get("answers", []))

        source = data.get('source', 'quiz')
        submission_id = data.get('submission_id')
        fields = ('email', 'score', 'tier', 'literacy', 'tool_comp', 'workflow', 'mindset', 'answers', 'source')
        values = (email, score, tier, literacy, tool_comp, workflow, mindset, answers, source)
        try:
            with closing(sqlite3.connect(DB, timeout=5)) as conn:
                conn.row_factory = sqlite3.Row
                with conn:
                    # Serialize lookup plus insertion; uniqueness also protects other writers.
                    conn.execute('BEGIN IMMEDIATE')
                    existing = conn.execute('SELECT * FROM leads WHERE submission_id=?', (submission_id,)).fetchone() if submission_id else None
                    if existing:
                        if tuple(existing[key] for key in fields) != values:
                            self._respond(409, {'error': 'Submission ID already used for different content'})
                            return
                        lead_id = existing['id']
                    else:
                        cursor = conn.execute('INSERT INTO leads (' + ','.join(fields) + ',submission_id) VALUES (?,?,?,?,?,?,?,?,?,?)', values + (submission_id,))
                        lead_id = cursor.lastrowid
        except sqlite3.Error:
            self._respond(503, {'error': 'Capture storage unavailable; retry the same submission'})
            return
        # Scheduled queue processor owns delivery; no inactive n8n webhook call.
        self._respond(200, {
            "status": "ok",
            "queued": not (source.strip().lower() == "e2e-canary" or tier.strip().upper() == "E2E-CANARY" or email.endswith("@hermes.local")),
            "id": lead_id,
            "score": score,
            "tier": tier,
            "dimensions": {
                "literacy": literacy,
                "tool_comp": tool_comp,
                "workflow": workflow,
                "mindset": mindset
            }
        })

    def do_GET(self):
        try:
            with closing(sqlite3.connect(DB, timeout=5)) as conn:
                count = conn.execute('SELECT COUNT(*) FROM leads').fetchone()[0]
            self._respond(200, {'status': 'alive', 'leads': count})
        except sqlite3.Error:
            self._respond(503, {'error': 'Capture storage unavailable'})

    def _respond(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, format, *args):
        print(f"[WEBHOOK] {args[0]} {args[1]} {args[2]}")

if __name__ == "__main__":
    init_db()
    server = HTTPServer((HOST, PORT), QuizHandler)
    print(f"[QUIZ WEBHOOK] Running on http://{HOST}:{PORT}")
    server.serve_forever()
