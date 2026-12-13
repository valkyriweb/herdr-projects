"""Manual responsive tasks use the requested CLI and its exact original session."""
import home_guard  # noqa: F401
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import uuid

BIN = Path(__file__).resolve().parents[1] / 'mods' / 'tasks' / 'bin'
sys.path.insert(0, str(BIN))
from shepherdr_task import commands, kinds, launch, sandbox, sessions, settings  # noqa: E402
from shepherdr_task.base import Fail  # noqa: E402


class Managed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = os.path.realpath(tmp.name)
        self.store = types.SimpleNamespace(key=lambda _: 'proj/1', dirty=False)
        self.task = {'id': 1, 'title': 'test', 'agents': []}
        self.calls = []
        self.bin = Path(self.folder, 'bin')
        self.bin.mkdir()
        for kind in kinds.RESPONSIVE:
            path = self.bin / kind
            path.write_text('#!/bin/sh\n[ "$1" = --help ] || exit 1\necho --initial-prompt --reasoning\n')
            path.chmod(0o700)
        env = patch.dict(os.environ, {'HARNESS_RESPONSIVE_BIN': str(self.bin),
                                      'RUSTY_RESPONSIVE_DIR': str(self.bin / 'rusty'),
                                      'PI_RESPONSIVE_AGENT_DIR': str(self.bin / 'pi')})
        env.start()
        self.addCleanup(env.stop)
        for obj, name, value in [
                (launch, 'folder_for', self.folder), (launch, 'agent_name', 'worker'),
                (launch, 'coordinator_tab', None), (launch, 'track', None), (launch, 'browser_env', []),
                (launch, 'codex_too_old', None), (commands, 'parent_for', None),
                (commands, 'folder_for', self.folder), (commands, 'reviewer_pick', {}),
                (settings, 'settings_for', {'worker': {}, 'agents': {}, 'tasks': {}})]:
            self.mock(obj, name, return_value=value)
        for name in ('in_shell', 'guard_argv', 'clean_env', 'low_priority', 'mcp_wrap'):
            self.mock(launch, name, side_effect=lambda a, *_: a)
        self.mock(launch, 'run', side_effect=self.capture)

    def mock(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def capture(self, args):
        self.assertEqual(args[:2], ['hc', 'run'])
        self.calls.append(args[args.index('--') + 1:])
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({'address': 't' + str(len(self.calls))}))

    def argv(self, kind, **options):
        return settings.worker_argv(self.store, dict(agent=kind, model='example/model', effort='high', **options))

    def start(self, kind):
        return launch.launch(self.store, self.task, self.argv(kind), 'space', 'brief $() "one"\n--test')

    def resume(self):
        return commands._start_again(self.store, self.task, 'space', None, None, None, None, 'new nudge')

    def test_kind_policy_and_flags(self):
        for key, flag in [('pi-responsive', '--thinking'), ('rusty-responsive', '--effort'), ('tp-responsive', '--reasoning')]:
            argv = self.argv(key)
            self.assertEqual(argv[0], key)
            self.assertEqual(argv[argv.index(flag) + 1], 'high')
            self.assertEqual(settings.argv_model(argv), ('example/model', 'high'))
            self.assertEqual(kinds.key_of(argv), key)
            with self.assertRaises(Fail):
                settings.check_automatic_agent(argv)
            with self.assertRaises(Fail):
                self.argv(key, perm='read-only')
            with self.assertRaises(Fail):
                settings.argv_for({'agent': key})
        self.assertEqual(self.argv('pi'), ['pi', '--model', 'example/model', '--thinking', 'high'])
        with self.assertRaises(Fail):
            settings.agent_argv(None, '["pi-responsive", "--session", "latest"]')

    def test_codex_policy_and_exact_reopen(self):
        argv = self.argv('codex-responsive', perm='read-only', speed='fast')
        self.assertEqual(argv[1:], self.argv('codex', perm='read-only', speed='fast')[1:])
        self.assertTrue(sandbox.sandboxed(argv))
        self.assertIn('--no-daemon', argv)
        self.assertIn('read-only', argv)
        self.assertIn('service_tier="fast"', argv)
        self.assertIn('hooks.PermissionRequest', ' '.join(launch.own_argv(argv, self.folder)))
        with self.assertRaises(Fail):
            settings.check_automatic_agent(argv)
        a = launch.launch(self.store, self.task, argv, 'space', 'first brief')
        with self.assertRaises(Fail):
            self.resume()
        a['session'] = str(uuid.uuid4())
        with self.assertRaises(Fail):
            self.resume()
        log = Path(self.folder, 'rollout-test-' + a['session'] + '.jsonl')
        a['log'] = str(log)
        data = {'id': a['session'], 'cwd': self.folder, 'source': {'subagent': 'child'}}
        log.write_text(json.dumps({'type': 'session_meta', 'payload': data}) + '\n')
        with self.assertRaises(Fail):
            self.resume()
        data['source'] = 'cli'
        log.write_text(json.dumps({'type': 'session_meta', 'payload': data}) + '\n')
        b, resumed = self.resume()
        self.assertTrue(resumed)
        self.assertIn('resume', self.calls[-1])
        self.assertIn(a['session'], self.calls[-1])
        self.assertNotIn('first brief', self.calls[-1])
        self.assertEqual(b['argv'], [str(self.bin / 'codex-responsive'), *argv[1:]])
        self.assertEqual(b['log'], a['log'])
        self.assertEqual(len(self.calls), 2)

    def test_exact_bound_identity_and_one_brief(self):
        for kind in ('pi-responsive', 'rusty-responsive', 'tp-responsive'):
            with self.subTest(kind=kind):
                self.task['agents'] = []
                a = self.start(kind)
                original = self.calls[-1]
                self.assertEqual(original.count('brief $() "one"\n--test'), 1)
                self.assertIn('RESPONSIVE_MANAGED=1', original)
                key = a['managed']['id']
                self.assertEqual(str(uuid.UUID(key)), key)
                root = Path(a['managed']['root'])
                before = len(self.calls)
                with self.assertRaises(Fail):
                    self.resume()
                self.assertEqual(len(self.calls), before)
                if kind == 'pi-responsive':
                    self.assertEqual(original[original.index('--session-id') + 1], key)
                    record = root / ('timestamp_' + key + '.jsonl')
                    header = {'type': 'session', 'id': key, 'cwd': self.folder}
                    flag, target = '--session', str(record)
                elif kind == 'rusty-responsive':
                    self.assertIn('--no-worktree', original)
                    self.assertEqual(original[original.index('--session') + 1], key)
                    record = root / key / 'session.jsonl'
                    header = {'kind': 'session.created'}
                    flag, target = '--resume', key
                else:
                    self.assertIn('TROPISM_HOME=' + str(root), original)
                    native = str(uuid.uuid4())
                    record = root / 'sessions' / (native + '.jsonl')
                    header = {'type': 'session.started', 'data': {'sessionId': native, 'cwd': self.folder, 'threadId': 'thread'}}
                    flag, target = '--session', native
                record.parent.mkdir(parents=True, exist_ok=True)
                record.write_text(json.dumps(header) + '\n')
                if kind == 'rusty-responsive':
                    stamp = record.parent / 'cwd'
                    stamp.write_text('/different')
                    with self.assertRaises(Fail):
                        self.resume()
                    for bad in (self.folder, self.folder + '\n\n', None):
                        if bad is None:
                            stamp.unlink()
                        else:
                            stamp.write_text(bad)
                        with self.assertRaises(Fail):
                            self.resume()
                    real = stamp.with_name('real-cwd')
                    real.write_text(self.folder + '\n')
                    stamp.symlink_to(real)
                    with self.assertRaises(Fail):
                        self.resume()
                    stamp.unlink()
                    stamp.write_text(self.folder + '\n')
                self.assertEqual(a['argv'][0], str(self.bin / kind))
                self.assertIn(a['argv'][0], original)
                b, resumed = self.resume()
                self.assertTrue(resumed)
                self.assertEqual(a['managed'], b['managed'])
                self.assertEqual(b['argv'], a['argv'])
                cmd = self.calls[-1]
                self.assertEqual(cmd[cmd.index(flag) + 1], target)
                self.assertNotIn('brief $() "one"\n--test', cmd)
                self.assertEqual(cmd.count('new nudge'), 1)
                with patch.object(sessions, 'detail', side_effect=lambda k: k), patch.object(sessions, 'session_of', side_effect=AssertionError):
                    sessions.refresh_sessions(self.store, self.task, [{'address': b['address'], 'foreground': {'pid': 42, 'name': 'node'}}])
                self.assertIsNone(sessions.find_log(b, 'proj/1', [self.folder]))
                b['managed']['cwd'] = '/another-worktree'
                with self.assertRaises(Fail):
                    self.resume()

    def test_no_replay_or_profile_drift(self):
        a = self.start('pi-responsive')
        with self.assertRaises(Fail):
            commands.begin(self.store, self.task, self.argv('pi-responsive'), 'space')
        with self.assertRaises(Fail):
            commands.restart_argv(self.store, self.task, 'space', 'codex', None)
        root = Path(a['managed']['root'])
        root.mkdir(parents=True)
        record = root / ('t_' + a['session'] + '.jsonl')
        record.write_text(json.dumps({'type': 'session', 'id': a['session'], 'cwd': self.folder}))
        with patch.dict(os.environ, {'HARNESS_RESPONSIVE_BIN': 'relative'}), self.assertRaises(Fail):
            self.resume()
        (self.bin / 'pi-responsive').write_text('#!/bin/sh\nexit 1\n')
        with self.assertRaises(Fail):
            self.resume()
        self.assertEqual(len(self.calls), 1)

    def test_preflight_before_state_change(self):
        (self.bin / 'tp-responsive').write_text('#!/bin/sh\necho old-cli\n')
        with self.assertRaises(Fail):
            commands.begin(self.store, self.task, self.argv('tp-responsive'), 'space')
        self.assertNotIn('started', self.task)
        self.assertFalse(self.calls)

    def test_custom_overrides_and_unqualified_pi_model(self):
        for value in ('invalid', 'bad/', 'provider/*', '-option', 'provider/id:low'):
            with self.assertRaises(Fail):
                settings.argv_for({'agent': 'pi-responsive', 'model': value})
        with self.assertRaises(Fail):
            settings.argv_for({'argv': ['tp-responsive', '--session', 'latest']})
        for perm in ('auto', 'approve', 'read-only'):
            worker = {'worker': {'agent': 'codex', 'perm': perm}, 'agents': {}, 'tasks': {}}
            with patch.object(settings, 'settings_for', return_value=worker), self.assertRaises(Fail):
                self.argv('pi-responsive')

    def test_inherited_permission_and_codex_flags(self):
        for config in ({'agent': 'codex'}, {'argv': ['codex']}, {'agent': 'codex-responsive'}):
            worker = {'worker': config, 'agents': {'codex_perm': 'read-only'}, 'tasks': {}}
            with patch.object(settings, 'settings_for', return_value=worker):
                with self.assertRaises(Fail):
                    self.argv('pi-responsive')
                self.assertIn('read-only', self.argv('codex-responsive'))
        settings.set_flags(self.task, 'codex-responsive', '-c model_provider=clawrouter')
        self.assertEqual(self.task['flags'], {'codex': ['--config=model_provider=clawrouter']})
        self.assertIn('--config=model_provider=clawrouter', self.argv('codex-responsive', flags=self.task['flags']))
        settings.set_flags(self.task, 'codex-responsive', 'default')
        self.assertNotIn('flags', self.task)
        for kind in ('pi-responsive', 'tp-responsive'):
            task = {'agent': kind, 'model': 'example/model'}
            settings.set_task(task, 'effort', 'off')
            self.assertIn('off', settings.worker_argv(self.store, task))

    def test_implicit_restart_cannot_launch_a_fresh_responsive_worker(self):
        self.task.update(agent='pi-responsive', model='example/model')
        with self.assertRaisesRegex(Fail, 'start'):
            self.resume()
        self.assertFalse(self.calls)

    def test_retry_only_when_that_setup_failed_before_exec(self):
        from contextlib import nullcontext
        self.task.update(mode='worktree', worktree=self.folder, state='running')
        self.store.loc = {'folder': self.folder, 'kind': 'repo'}
        self.store.slug = 'proj'
        self.store.ref = lambda t: 'proj/1'
        self.store.find = lambda _: self.task
        self.mock(commands, 'open_store', return_value=nullcontext(self.store))
        self.mock(commands, 'brief', return_value='first')
        settings.settings_for.return_value['tasks']['setup'] = 'false'
        self.mock(commands, 'setup_for', side_effect=lambda *args: launch.setup_for(*args))
        self.mock(launch, 'settings_for', return_value=settings.settings_for.return_value)
        self.mock(launch, 'setup_log', return_value=str(self.bin / 'setup.log'))
        argv = self.argv('pi-responsive')
        def start():
            return commands.begin(self.store, self.task, argv, 'space')
        self.task['setup_failed'] = {'code': 1, 'log': 'older'}
        first = start()
        log = first['setup_log']
        self.assertIn(log, self.calls[-1])
        args = types.SimpleNamespace(log=log, id=1, code=1)
        commands.cmd_setup_failed(args)
        self.assertIn('ended', first)
        with self.assertRaises(Fail):
            self.resume()
        second = start()
        self.assertNotEqual(log, second['setup_log'])
        commands.cmd_setup_failed(args)
        self.assertNotIn('ended', second)
        with self.assertRaises(Fail):
            start()
        self.assertEqual(len(self.calls), 2)

    def test_packaged_cli_launch_resume_and_no_replay(self):
        import subprocess
        env = {**os.environ, 'SHEPHERDR_TASK_STORE': str(self.bin / 'tasks'),
               'SHEPHERDR_TASK_SETTINGS': str(self.bin / 'settings.json'), 'SHEPHERDR_NO_MIGRATE': '1',
               'CAPTURE': str(self.bin / 'call.json')}
        archive = self.bin / 'shepherdr-task-responsive'
        code = ('import sys; sys.path.insert(0, sys.argv[1]); from shepherdr_task.base import bundle; '
                'sys.stdout.buffer.write(bundle())')
        archive.write_bytes(subprocess.check_output([sys.executable, '-c', code, str(BIN)], env=env))
        invoke = '''
import json, os, runpy, sys, types
sys.argv = sys.argv[1:]
entry = runpy.run_path(sys.argv[0])
from shepherdr_task import base, commands, launch
def read_core(*args):
    assert args[0] in ('ls', 'get'), args
    return {'terminals': []} if args[0] == 'ls' else None
base._hc_raw = read_core
commands.live_agents = lambda key: []
commands.just_started = lambda t: None
if os.path.basename(base.ENTRY) == "shepherdr-task-responsive":
    assert os.environ["HARNESS_RESPONSIVE_BIN"] == os.path.dirname(base.ENTRY)
    assert os.environ["SHEPHERDR_NO_MIGRATE"] == "1"
    assert not commands.ensure_scheduler()["started"]
else:
    commands.ensure_scheduler = lambda **kwargs: None
commands.queue_reason = lambda *args: 'occupied'
commands.parent_for = lambda *args: None
launch.track = lambda *args: None
launch.coordinator_tab = lambda *args: None
launch.browser_env = lambda *args: []
launch.codex_too_old = lambda: None
launch.mcp_wrap = lambda argv, folder: argv
launch.guard_argv = lambda argv: argv
launch.low_priority = lambda argv, name: argv
def capture(argv):
    assert argv[:2] == ['hc', 'run'], argv[0]
    with open(os.environ['CAPTURE'], 'w') as f:
        json.dump(argv, f)
    return types.SimpleNamespace(returncode=0, stdout='{"address":"fake/terminal"}')
launch.run = capture
sys.exit(entry['main']())
'''
        for entry in (BIN / 'shepherdr-task', archive):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory(dir=self.folder) as folder:
                if entry == archive:
                    env.pop('HARNESS_RESPONSIVE_BIN', None)
                    env.pop('SHEPHERDR_NO_MIGRATE', None)
                    for verb in launch.OWN:
                        help_run = subprocess.run([sys.executable, str(entry), verb, '--help'], env=env,
                                                  capture_output=True, text=True)
                        self.assertEqual(help_run.returncode, 0, help_run.stderr)
                    hook = subprocess.run([sys.executable, str(entry), '_allow', '--command', str(entry), '--sandboxed'],
                                          input=json.dumps({'tool_input': {'command': f'{entry} ready 1'}}),
                                          env={**env, 'SHEPHERDR_TASK_CODEX_AUTO_REVIEW': '1'}, capture_output=True, text=True)
                    self.assertEqual(hook.returncode, 0, hook.stderr)
                    self.assertEqual(json.loads(hook.stdout)['hookSpecificOutput']['decision']['behavior'], 'allow')
                    for action in ('--on', 'scheduler', 'auto'):
                        denied = subprocess.run([sys.executable, str(entry), action, 'fixture'], env=env, capture_output=True, text=True)
                        self.assertIn('local task selection', denied.stderr)
                        self.assertNotEqual(denied.returncode, 0)
                def run(*args, ok=True):
                    out = subprocess.run([sys.executable, '-c', invoke, str(entry), *args,
                                          '--folder', folder, '--json'], env=env, capture_output=True, text=True)
                    self.assertEqual(out.returncode == 0, ok, out.stderr[-600:] + out.stdout[-600:])
                    return json.loads(out.stdout) if ok else out.stderr + out.stdout

                run('add', '--here', '--agent', 'pi-responsive', '--model', 'example/model', '--effort', 'high',
                    'Original unique brief')
                self.assertIn('Cannot queue', run('start', '1', '--space', 'test', ok=False))
                run('start', '1', '--space', 'test', '--now')
                first = json.loads(Path(env['CAPTURE']).read_text())
                self.assertIn(str(self.bin / 'pi-responsive'), first)
                root = Path(first[first.index('--session-dir') + 1])
                sid = first[first.index('--session-id') + 1]
                self.assertIn('Original unique brief', first[-1])
                self.assertIn('already started', run('start', '1', '--space', 'test', '--now', ok=False))
                root.mkdir(parents=True)
                record = root / ('t_' + sid + '.jsonl')
                record.write_text(json.dumps({'type': 'session', 'id': sid, 'cwd': os.path.realpath(folder)}))
                self.assertTrue(run('resume', '1', '--space', 'test')['resumed'])
                again = json.loads(Path(env['CAPTURE']).read_text())
                self.assertEqual(again[again.index('--session') + 1], str(record))
                self.assertNotIn('Original unique brief', ' '.join(again))
                self.assertNotIn('Shepherdr resumed', ' '.join(again))
                self.assertEqual(again[-1], str(record))
