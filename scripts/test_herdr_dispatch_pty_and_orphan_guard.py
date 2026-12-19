import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISPATCH = ROOT / "skills/team-lead/scripts/herdr-dispatch.sh"

class HerdrDispatchPtyAndOrphanTests(unittest.TestCase):
    def run_case(self, start_exit=0, args=()):
        td = tempfile.mkdtemp()
        root = Path(td); log = root / "log"; fake = root / "herdr"
        fake.write_text("""#!/usr/bin/env python3
import json, os, sys
args=sys.argv[1:]
with open(os.environ['LOG'],'a') as f: f.write(json.dumps(args)+'\\n')
if args[:2]==['pane','split']: print(json.dumps({'result':{'pane':{'pane_id':'w99:p2'}}}))
elif args[:2]==['agent','start']:
    if os.environ.get('FAIL_START')=='1': raise SystemExit(1)
    print('{}')
elif args[:2]==['agent','get']: print('{}')
elif args[:2]==['pane','close']: print('{}')
""")
        fake.chmod(0o755)
        env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", LOG=str(log), MOCK_HERDR_LOG=str(log), HERDR_ENV='1', HERDR_PANE_ID='p1', HERDR_PROMPT_IDLE_GRACE='0', HERDR_DISPATCH_RETRY_SLEEP='0', **({'FAIL_START':'1'} if start_exit else {}))
        return subprocess.run([str(DISPATCH),'--name','goal-tk6-writer-r1','--kind','copilot','--cwd',str(root),'--prompt','x','--role','writer','--',*args], env=env, capture_output=True, text=True), log

    def test_compacts_nested_dirs(self):
        result, log = self.run_case(args=('--add-dir','/tmp/a'))
        self.assertEqual(result.returncode, 0, result.stderr)
        start = next(json.loads(x) for x in log.read_text().splitlines() if json.loads(x)[:2] == ['agent','start'])
        self.assertLess(len(' '.join(start).encode()), 1024)

    def test_rejects_uncompactable_args_before_split(self):
        result, log = self.run_case(args=('x' * 2000,))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(log.exists() and any(json.loads(x)[:2] == ['pane','split'] for x in log.read_text().splitlines()))

    def test_closes_orphan_after_start_failure(self):
        result, log = self.run_case(start_exit=1)
        self.assertEqual(result.returncode, 1)
        calls = [json.loads(x) for x in log.read_text().splitlines()]
        self.assertIn(['pane','close','w99:p2'], calls)

if __name__ == '__main__':
    unittest.main()
