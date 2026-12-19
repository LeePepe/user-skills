import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISPATCH = ROOT / "skills/team-lead/scripts/herdr-dispatch.sh"


class HerdrDispatchPtyAndOrphanTests(unittest.TestCase):
    def run_case(self, start_exit=0, args=(), cwd=None, new_workspace=False, base_dir=None,
                 dispatch=DISPATCH, env_overrides=None):
        td = None if base_dir else tempfile.mkdtemp()
        root = Path(base_dir or td)
        log = root / "log"
        fake = root / "herdr"
        fake.write_text("""#!/usr/bin/env python3
import json, os, sys
args=sys.argv[1:]
with open(os.environ['LOG'],'a') as f: f.write(json.dumps(args)+'\\n')
if args[:2]==['pane','split']: print(json.dumps({'result':{'pane':{'pane_id':'w99:p2'}}}))
elif args[:2]==['workspace','create']: print(json.dumps({'result':{'workspace_id':'w88','root_pane':{'pane_id':'w88:p1'}}}))
elif args[:2]==['agent','start']:
    if os.environ.get('FAIL_START')=='1': raise SystemExit(1)
    print('{}')
elif args[:2]==['agent','get']: print('{}')
elif args[:2]==['pane','close']: print('{}')
""")
        fake.chmod(0o755)
        env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", LOG=str(log),
                   MOCK_HERDR_LOG=str(log), CWD=str(cwd or root), HERDR_ENV='1', HERDR_PANE_ID='p1',
                   HERDR_PROMPT_IDLE_GRACE='0', HERDR_DISPATCH_RETRY_SLEEP='0',
                   **({'FAIL_START': '1'} if start_exit else {}))
        if env_overrides:
            env.update(env_overrides)
        command = [str(DISPATCH), '--name', 'goal-tk7-writer-r1', '--kind', 'copilot',
                   '--cwd', str(cwd or root), '--prompt', 'x', '--role', 'writer']
        if new_workspace:
            command.append('--new-workspace')
        command += ['--', *args]
        command[0] = str(dispatch)
        return subprocess.run(command, env=env, cwd=cwd or root, capture_output=True, text=True), log

    @staticmethod
    def calls(log):
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def test_preserves_baseline_dirs_below_1024_without_dot(self):
        with tempfile.TemporaryDirectory(dir=str(Path.home() / 'Development')) as td:
            cwd = Path(td) / 'worktrees' / 'wt'
            cwd.mkdir(parents=True)
            result, log = self.run_case(cwd=cwd, base_dir=Path(td))
            self.assertEqual(result.returncode, 0, result.stderr)
            start = next(call for call in self.calls(log) if call[:2] == ['agent', 'start'])
        self.assertIn(str(cwd), start)
        self.assertIn(str(Path.home() / 'Development' / 'user-skills'), start)
        self.assertNotIn('.', start)

    def test_compacts_caller_nested_dirs_above_1024(self):
        td = tempfile.mkdtemp()
        root = Path(td)
        deep = Path('/opt/custom_anc')
        paths = [deep / ('sub_long_name_' + str(i).zfill(2)) for i in range(1, 16)]
        args = ('--add-dir', str(deep), *[item for path in paths for item in ('--add-dir', str(path))])
        worktree = root / 'worktree'
        worktree.mkdir()
        result, log = self.run_case(args=args, cwd=worktree, base_dir=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        start = next(call for call in self.calls(log) if call[:2] == ['agent', 'start'])
        line = ' '.join(start)
        self.assertLess(len(line.encode()), 1024)
        self.assertIn(str(deep), start)
        self.assertTrue(all(str(path) not in start for path in paths))

    def test_compacts_equals_form_nested_dirs_above_1024(self):
        td = tempfile.mkdtemp()
        root = Path(td)
        deep = Path('/parent')
        paths = [deep / ('sub' + str(i).zfill(2)) for i in range(1, 80)]
        args = tuple(f'--add-dir={path}' for path in (deep, *paths))
        worktree = root / 'worktree'
        worktree.mkdir()
        result, log = self.run_case(args=args, cwd=worktree, base_dir=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        start = next(call for call in self.calls(log) if call[:2] == ['agent', 'start'])
        self.assertLess(len(' '.join(start).encode()), 1000)
        self.assertTrue(any(str(deep) in token for token in start))
        self.assertTrue(all(not any(str(path) in token for token in start) for path in paths))

    def test_rejects_uncompactable_args_before_split(self):
        result, log = self.run_case(args=('x' * 2000,))
        self.assertEqual(result.returncode, 2)
        calls = self.calls(log)
        self.assertFalse(any(call[:2] in (['pane', 'split'], ['workspace', 'create']) for call in calls))

    def test_symlinked_invocation_and_inherited_created_pane_env(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            symlink = root / 'symlinked-herdr-dispatch.sh'
            symlink.symlink_to(DISPATCH)
            worktree = root / 'worktree'
            worktree.mkdir()
            deep = Path('/opt/custom_anc')
            paths = [deep / ('sub_long_name_' + str(i).zfill(2)) for i in range(1, 16)]
            args = ('--add-dir', str(deep), *[
                item for path in paths for item in ('--add-dir', str(path))
            ])
            result, log = self.run_case(args=args, cwd=worktree, base_dir=root,
                                        dispatch=symlink, env_overrides={'CREATED_PANE': '1'})
            self.assertEqual(result.returncode, 0, result.stderr)
            start = next(call for call in self.calls(log) if call[:2] == ['agent', 'start'])
            self.assertLess(len(' '.join(start).encode()), 1000)
            self.assertIn(str(deep), start)
            self.assertTrue(all(str(path) not in start for path in paths))

            result, log = self.run_case(args=('x' * 2000,), base_dir=root,
                                        env_overrides={'CREATED_PANE': '1'})
            self.assertEqual(result.returncode, 2)
            self.assertFalse(any(call[:2] == ['pane', 'close'] for call in self.calls(log)))

    def test_closes_orphan_pane_on_split_and_new_workspace(self):
        for new_workspace, pane in ((False, 'w99:p2'), (True, 'w88:p1')):
            result, log = self.run_case(start_exit=1, new_workspace=new_workspace)
            self.assertEqual(result.returncode, 1)
            self.assertIn(['pane', 'close', pane], self.calls(log))


if __name__ == '__main__':
    unittest.main()
