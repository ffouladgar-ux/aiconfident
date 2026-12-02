import importlib.util, json, pathlib, tempfile, types, unittest
from unittest.mock import patch

ROOT=pathlib.Path(__file__).parent
spec=importlib.util.spec_from_file_location('supervisor',ROOT/'quiz-stable-supervisor.py')
assert spec is not None and spec.loader is not None
supervisor=importlib.util.module_from_spec(spec);spec.loader.exec_module(supervisor)

class SupervisorTest(unittest.TestCase):
    def config(self,with_quiz=True,public=True):
        handlers={'/':{'Proxy':'http://127.0.0.1:3100'},'/mcp':{'Proxy':'http://127.0.0.1:18090/mcp'}}
        if with_quiz:handlers['/quiz']=supervisor.PROXY
        return {'Web':{supervisor.HOST:{'Handlers':handlers}},'AllowFunnel':{supervisor.HOST:public}}
    def test_existing_route_uses_health_without_git_or_cloudflared(self):
        with tempfile.TemporaryDirectory() as td,patch.object(supervisor,'HOME',pathlib.Path(td)),patch.object(supervisor,'local_alive',return_value=True),patch.object(supervisor.subprocess,'check_output',return_value=json.dumps(self.config())),patch.object(supervisor.subprocess,'run',return_value=types.SimpleNamespace(returncode=0,stdout='PASSED')) as run:
            self.assertEqual(supervisor.main(),0)
            self.assertEqual(len(run.call_args_list),1)
            self.assertIn('quiz-stable-health.py',str(run.call_args_list[0]))
            self.assertEqual((pathlib.Path(td)/'.hermes/quiz-tunnel-url.txt').read_text().strip(),supervisor.STABLE)
    def test_private_listener_never_published_implicitly(self):
        with tempfile.TemporaryDirectory() as td,patch.object(supervisor,'HOME',pathlib.Path(td)),patch.object(supervisor,'local_alive',return_value=True),patch.object(supervisor.subprocess,'check_output',return_value=json.dumps(self.config(False,False))),patch.object(supervisor.subprocess,'run') as run:
            self.assertEqual(supervisor.main(),1);run.assert_not_called()
    def test_missing_quiz_route_is_repaired_without_changing_other_handlers(self):
        with tempfile.TemporaryDirectory() as td,patch.object(supervisor,'HOME',pathlib.Path(td)),patch.object(supervisor,'local_alive',return_value=True),patch.object(supervisor.subprocess,'check_output',side_effect=[json.dumps(self.config(False)),json.dumps(self.config())]),patch.object(supervisor.subprocess,'run',return_value=types.SimpleNamespace(returncode=0,stdout='PASSED')) as run:
            self.assertEqual(supervisor.main(),0)
            self.assertIn('--set-path=/quiz',run.call_args_list[0].args[0])
    def test_unrelated_route_mutation_fails(self):
        after=self.config();after['Web'][supervisor.HOST]['Handlers']['/mcp']={'Proxy':'http://127.0.0.1:1'}
        with tempfile.TemporaryDirectory() as td,patch.object(supervisor,'HOME',pathlib.Path(td)),patch.object(supervisor,'local_alive',return_value=True),patch.object(supervisor.subprocess,'check_output',side_effect=[json.dumps(self.config(False)),json.dumps(after)]),patch.object(supervisor.subprocess,'run',return_value=types.SimpleNamespace(returncode=0,stdout='PASSED')):
            self.assertEqual(supervisor.main(),1)

if __name__=='__main__':unittest.main()
