import os, pathlib, subprocess, tempfile, unittest

class DeploySafety(unittest.TestCase):
    def test_monitor_must_not_reset_operator_checkout(self):
        with tempfile.TemporaryDirectory(dir=pathlib.Path(__file__).parent) as t:
            p=pathlib.Path(t); (p/'repo/.git').mkdir(parents=True); (p/'bin').mkdir()
            (p/'repo/quiz.html').write_text("const WEBHOOK_URL = 'https://test-url.trycloudflare.com';\n// uncommitted repair\n")
            (p/'bin/git').write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$GIT_CALLS"\ncase "$*" in *status*) printf " M quiz.html\\n";; esac\nexit 0\n')
            (p/'bin/curl').write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_PAGE_HTML"\n')
            for f in (p/'bin').iterdir(): f.chmod(0o755)
            env=os.environ.copy(); env.update(PATH=str(p/'bin')+':'+env['PATH'],REPO_DIR=str(p/'repo'),GIT_CALLS=str(p/'calls'),WAIT_SECS='1')
            r=subprocess.run(['/bin/bash',str(os.environ.get('QUIZ_DEPLOY_SCRIPT',str(pathlib.Path(__file__).parent/'quiz-url-deploy.sh'))),'https://test-url.trycloudflare.com'],env=env,capture_output=True,text=True,timeout=10)
            calls=(p/'calls').read_text() if (p/'calls').exists() else ''
            self.assertNotIn('reset --hard',calls,'automatic maintenance must not destroy uncommitted repairs')
            self.assertNotIn('push',calls,'a stable URL monitor must not publish code')

if __name__=='__main__': unittest.main()