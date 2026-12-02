#!/usr/bin/env python3
"""Maintain only the approved stable quiz route and supervised local webhook."""
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import urllib.request

HOME = pathlib.Path.home()
STABLE = 'https://leahs-macbook-pro.taild256a4.ts.net/quiz'
HOST = 'leahs-macbook-pro.taild256a4.ts.net:443'
PROXY = {'Proxy': 'http://127.0.0.1:18081'}

def local_alive():
    try:
        with urllib.request.urlopen('http://127.0.0.1:18081/health', timeout=5) as r:
            return r.status == 200 and json.load(r).get('status') == 'alive'
    except (OSError, ValueError):
        return False

def main():
    lock_path = HOME / '.hermes/locks/quiz-stable-supervisor.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('quiz-keepalive: another check is running')
            return 0
        try:
            if not local_alive():
                subprocess.run(['/bin/launchctl', 'kickstart', '-k', 'gui/%d/com.fadi.quiz-webhook' % os.getuid()], check=True, timeout=20, capture_output=True)
                for _ in range(10):
                    if local_alive():
                        break
                    time.sleep(1)
                if not local_alive():
                    raise RuntimeError('supervised local quiz webhook is unhealthy')
            ts = '/usr/local/bin/tailscale'
            before = json.loads(subprocess.check_output([ts, 'serve', 'status', '--json'], text=True, timeout=15))
            handlers = before.get('Web', {}).get(HOST, {}).get('Handlers', {})
            if handlers.get('/quiz') != PROXY or not before.get('AllowFunnel', {}).get(HOST):
                # Refuse to enable Funnel on a currently private listener: that would
                # also publish its other handlers without authorization.
                if not before.get('AllowFunnel', {}).get(HOST):
                    raise RuntimeError('existing public listener not enabled; refusing to publish unrelated handlers')
                subprocess.run([ts, 'funnel', '--bg', '--yes', '--https=443', '--set-path=/quiz', PROXY['Proxy']], check=True, timeout=30, capture_output=True)
                after = json.loads(subprocess.check_output([ts, 'serve', 'status', '--json'], text=True, timeout=15))
                actual = after.get('Web', {}).get(HOST, {}).get('Handlers', {})
                if actual.get('/quiz') != PROXY or any(actual.get(k) != v for k, v in handlers.items() if k != '/quiz'):
                    raise RuntimeError('gateway route readback disagrees or an unrelated route changed')
            target = HOME / '.hermes/quiz-tunnel-url.txt'
            fd, temp = tempfile.mkstemp(prefix='.quiz-url-', dir=str(target.parent))
            try:
                with os.fdopen(fd, 'w') as f:
                    f.write(STABLE + '\n')
                os.replace(temp, target)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            py = HOME / 'venvs/hermes-cron/bin/python'
            guard = HOME / '.hermes/scripts/quiz-stable-health.py'
            res = subprocess.run([str(py), str(guard)], capture_output=True, text=True, timeout=110)
            print(res.stdout.strip())
            if res.returncode:
                print('quiz-keepalive: FAIL stable capture check', file=sys.stderr)
                return 1
            print('quiz-keepalive: OK stable endpoint; no git writes or rotating tunnels')
            return 0
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
            print('quiz-keepalive: FAIL ' + str(err), file=sys.stderr)
            return 1

if __name__ == '__main__':
    raise SystemExit(main())
