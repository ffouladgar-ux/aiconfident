import http.server, json, os, pathlib, sqlite3, subprocess, tempfile, threading, unittest

class StableCapture(unittest.TestCase):
    def test_stable_https_capture_does_not_require_cloudflared_process(self):
        with tempfile.TemporaryDirectory(dir=pathlib.Path(__file__).parent) as t:
            root=pathlib.Path(t); db=root/'leads.db'
            c=sqlite3.connect(db); c.execute('CREATE TABLE leads(id INTEGER PRIMARY KEY,email TEXT,score INTEGER,tier TEXT,source TEXT,sent INTEGER DEFAULT 0,created_at TEXT DEFAULT CURRENT_TIMESTAMP)');c.commit();c.close()
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path=='/quiz.html':
                        body=("const WEBHOOK_URL = '"+base+"/quiz';").encode(); kind='text/html'
                    else: body=json.dumps({'status':'alive','leads':0}).encode();kind='application/json'
                    self.send_response(200);self.send_header('Content-Type',kind);self.end_headers();self.wfile.write(body)
                def do_OPTIONS(self):
                    self.send_response(200);self.send_header('Access-Control-Allow-Origin','*');self.send_header('Access-Control-Allow-Methods','POST, OPTIONS');self.send_header('Access-Control-Allow-Headers','Content-Type');self.end_headers()
                def do_POST(self):
                    p=json.loads(self.rfile.read(int(self.headers['Content-Length'])));c=sqlite3.connect(db);c.execute('INSERT INTO leads(email,score,tier,source) VALUES (?,?,?,?)',(p['email'],p['score'],p['tier'],p['source']));c.commit();c.close();self.send_response(200);self.end_headers();self.wfile.write(b'{"status":"ok"}')
                def log_message(self, format, *args):pass
            srv=http.server.HTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start();base='http://127.0.0.1:'+str(srv.server_port)
            env=os.environ.copy();env.update(QUIZ_PUBLIC_URL=base+'/quiz',LOCAL_URL=base,DB=str(db),PAGE_URL=base+'/quiz.html',TUNNEL_URL_FILE=str(root/'url'),TUNNEL_PID_FILE=str(root/'pid'),OUTAGE_LOG=str(root/'outage'),QUIZ_HEALTH_TEST_LOCAL='1')
            (root/'url').write_text(base+'/quiz');(root/'pid').write_text('999999999')
            script=os.environ.get('QUIZ_GUARD_SCRIPT',str(pathlib.Path(__file__).parent/'capture-e2e-check.sh'))
            try:
                r=subprocess.run(['/bin/bash',script],env=env,capture_output=True,text=True,timeout=40)
                self.assertEqual(r.returncode,0,r.stdout+r.stderr)
                self.assertIn('PASSED',r.stdout)
                env['FAKE_DEPLOYED_URL']='https://bogus-ephemeral-host.trycloudflare.com'
                r=subprocess.run(['/bin/bash',script],env=env,capture_output=True,text=True,timeout=40)
                self.assertNotEqual(r.returncode,0,r.stdout+r.stderr)
                self.assertIn('MISMATCH',r.stdout)
            finally:srv.shutdown();srv.server_close();thread.join()

if __name__=='__main__':unittest.main()