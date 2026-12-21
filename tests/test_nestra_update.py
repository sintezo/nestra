"""Cloud transport is substituted. Signing, installation, HTTP, drain and rollback are real."""
from __future__ import annotations

import base64
import plistlib
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO/'skill'/'scripts'
sys.path[:0] = [str(SCRIPTS), str(REPO/'scripts')]
import nestra_update as u
import nestra_ui as ui
import host_release


def http(port):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/node', timeout=1) as response:
        return json.load(response)


class TestUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.key = Path(temp.name)/'key'
        subprocess.run([u.OPENSSL, 'genrsa', '-out', str(cls.key), '3072'], check=True, capture_output=True)
        cls.pub = subprocess.check_output([u.OPENSSL, 'rsa', '-in', str(cls.key), '-pubout'], stderr=subprocess.DEVNULL)
        cls.files = {'scripts/'+p.name:p.read_bytes() for p in SCRIPTS.glob('*.py')}
        cls.files['scripts/nestra_update.py'] = cls.files['scripts/nestra_update.py'].replace(u.KEY, cls.pub)
        cls.files['benchmarks/climb_routing_manifest.json'] = b'{}'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.root = self.tmp/'.nestra'/'updates'
        keys = patch.multiple(u, ROOT=self.root, KEY=self.pub)
        keys.start()
        self.addCleanup(keys.stop)
        self.seed = SCRIPTS/'nestra_ui.py'
        self.feed = self.tmp/'feed'
        self.version = '0.48.1'

    def build(self, change=b'', version=None):
        files = self.files.copy()
        script = files['scripts/nestra_ui.py'].replace(
            b'VERSION = "0.48.0"', b'VERSION = "'+(version or self.version).encode()+b'"')
        files['scripts/nestra_ui.py'] = change + script if change else script
        return host_release.package(files, version or self.version, self.key, self.feed)

    def download(self, url, limit):
        self.assertIn(url, (u.RELEASES+'latest/download/'+u.MANIFEST,
                            u.RELEASES+'download/v'+self.version+'/'+u.ARCHIVE))
        return (self.feed/url.split('/')[-1]).read_bytes()

    def test_signed_download_and_disable(self):
        self.build()
        with patch.object(u, 'download', side_effect=self.download) as get:
            u.check(self.seed)
            get.assert_not_called()
            with contextlib.redirect_stdout(io.StringIO()):
                u.command(self.seed, ['adopt'])
            u.check(self.seed)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(u.version_of(u.candidate(self.seed)), self.version)
            self.assertEqual(u.selected(self.seed), self.seed)
            with contextlib.redirect_stdout(io.StringIO()):
                u.command(self.seed, ['disable'])
            self.assertIsNone(u.candidate(self.seed))
            self.assertFalse(u.enabled())

    def test_signature_archive_and_disk_integrity(self):
        manifest = self.build()
        u.write('enabled', True)
        with patch.object(u, 'download', side_effect=self.download):
            archive = self.feed/u.ARCHIVE
            original = archive.read_bytes()
            archive.write_bytes(original[:-50])
            with self.assertRaisesRegex(u.UpdateError, 'wrong archive'):
                u.check(self.seed)
            self.assertIsNone(u.candidate(self.seed))
            archive.write_bytes(original)
            u.check(self.seed)
            script = u.candidate(self.seed)
            script.write_bytes(script.read_bytes()+b'\n')
            with self.assertRaisesRegex(u.UpdateError, 'modified release'):
                u.candidate(self.seed)
        for key, value in [('version', '2.0.1'), ('version', '../0.48.1'), ('sha256', '0'*64),
                           ('signature', base64.b64encode(b'wrong').decode())]:
            with self.assertRaises(ValueError):
                u.verify(dict(manifest, **{key:value}))

    def test_old_release_and_quarantine(self):
        u.write('enabled', True)
        with patch.object(u, 'download', side_effect=self.download) as get:
            self.build(version='0.46.0')
            u.check(self.seed)
            self.assertIsNone(u.candidate(self.seed))
            self.build()
            u.write('quarantine', self.version)
            u.check(self.seed)
            self.assertEqual(u.status('0.48.0')['state'], 'rolled_back')
            self.assertEqual(get.call_count, 2)

    def test_recover_damaged_slots_and_pointers(self):
        self.build()
        u.write('enabled', True)
        with patch.object(u, 'download', side_effect=self.download):
            u.check(self.seed)
        old = u.candidate(self.seed)
        u.write('previous', self.version)
        u.write('current', '0.48.2')
        self.assertEqual(u.recover(self.seed), old)
        self.assertEqual(u.read('current'), self.version)
        self.assertIsNone(u.read('previous'))
        old.unlink()
        self.assertEqual(u.recover(self.seed), self.seed)
        self.assertIsNone(u.read('current'))
        self.assertEqual(u.read('quarantine'), '0.48.2')
        for damaged in ('"0.48.2"', '"invalid"', '{', '[]'):
            (self.root/'current').write_text(damaged)
            u.write('previous', self.version)
            self.assertEqual(u.recover(self.seed), self.seed)
            self.assertIsNone(u.read('current'))
            self.assertIsNone(u.read('previous'))
            self.assertEqual(u.read('state'), 'rolled_back')

    def test_restage_damaged_download_and_reject_bad_pending_once(self):
        self.build()
        u.write('enabled', True)
        (self.root/self.version).mkdir()
        with patch.object(u, 'download', side_effect=self.download):
            u.check(self.seed)
            u.staged(self.seed).write_text('damaged')
            self.assertIsNone(u.staged(self.seed))
            self.assertIsNone(u.read('pending'))
            self.assertEqual(u.read('state'), 'rejected')
            u.check(self.seed)
            self.assertEqual(u.version_of(u.staged(self.seed)), self.version)

    def test_release_checks_remote_tag_commit(self):
        tag = 'v0.48.0'
        ref = 'refs/tags/'+tag
        for output in (f'commit\t{ref}', f'object\t{ref}\ncommit\t{ref}^{{}}'):
            with patch.object(host_release, 'git', return_value=output) as git:
                host_release.verify_tag(tag, 'commit')
                self.assertEqual(git.call_args.args[-2:], (ref, ref+'^{}'))
        for output in ('', f'commit\t{ref}\nother\t{ref}^{{}}', f'other\t{ref}'):
            with patch.object(host_release, 'git', return_value=output):
                with self.assertRaisesRegex(u.UpdateError, 'remote tag mismatch'):
                    host_release.verify_tag(tag, 'commit')

    def test_offline_retry_and_wake(self):
        u.write('enabled', True)
        stop = threading.Event()
        with patch.object(u, 'download', side_effect=OSError('offline')), self.assertRaises(OSError):
            u.check(self.seed)
        self.assertEqual(u.read('state'), 'offline')
        with patch.object(u, 'check') as check, patch.object(u.time, 'time', side_effect=[1000,1000,1010,2020]), \
                patch.object(stop, 'wait', side_effect=[False,False,lambda:None]) as wait:
            stop.is_set = lambda: wait.call_count >= 3
            u.poll(self.seed, stop)
            self.assertEqual(check.call_count, 2)

    def test_supervisor_disconnect_drains_accepted_work(self):
        class Service:
            admission = u.Admission(starting=True)
            server_port = 1234
            node_id = "local-node"
            stopped = threading.Event()
            shutdown = stopped.set

        server = Service()
        parent, child = socket.socketpair()
        worker = threading.Thread(target=u.child_control,
                                  args=(server, child, lambda: False, '0.48.0'), daemon=True)
        worker.start()
        with parent:
            self.assertEqual(json.loads(parent.recv(1024))[1], 'local-node')
            parent.sendall(b'Y')
            parent.sendall(b'?')
            self.assertEqual(parent.recv(1), b'N')
            with server.admission.admit() as accepted:
                self.assertTrue(accepted)
                parent.close()
                self.assertFalse(server.stopped.wait(0.1))
        self.assertTrue(server.stopped.wait(3))
        self.assertTrue(server.admission.closed)

    def test_newest_pending_version_wins(self):
        self.build()
        u.write('enabled', True)
        u.write('pending', '0.48.2')
        with patch.object(u, 'download', side_effect=self.download) as get:
            u.check(self.seed)
            self.assertEqual(get.call_count, 1)
        self.assertEqual(u.read('pending'), '0.48.2')

    def test_worker_barrier_and_503(self):
        server, url = ui.start_ui_server(runs_root=self.tmp/'runs', auth_dir=self.tmp/'auth')
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        gate = server.admission
        with gate.admit() as admitted:
            self.assertTrue(admitted)
            self.assertFalse(gate.drain(server.busy_for_update))
        for name in ('nestra-turn-23','nestra-workspace-51'):
            release = threading.Event()
            worker = threading.Thread(target=release.wait, name=name)
            worker.start()
            try:
                self.assertFalse(gate.drain(server.busy_for_update))
            finally:
                release.set()
                worker.join()
        with patch.object(ui, 'discover_runs', return_value=[{'is_running':True}]):
            self.assertFalse(gate.drain(server.busy_for_update))
        self.assertTrue(gate.drain(server.busy_for_update))
        for method in ('POST','DELETE'):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(urllib.request.Request(url+'api/v1/projects', method=method))
            self.assertEqual(caught.exception.code, 503)
            self.assertEqual(caught.exception.headers['Retry-After'], '2')

    def test_login_consent_preserves_existing_service(self):
        agents = self.tmp/'agents'
        agents.mkdir()
        existing = agents/'ai.sintezo.nestra.ui.plist'
        existing.write_bytes(b'owner config')
        with self.assertRaises(u.UpdateError):
            u.login_item(self.seed, True, agents)
        self.assertEqual(existing.read_bytes(), b'owner config')
        existing.unlink()
        u.login_item(self.seed, True, agents)
        item, = agents.glob('*.plist')
        self.assertEqual(plistlib.loads(item.read_bytes())['ProgramArguments'][-1], 'ui')
        with self.assertRaises(FileExistsError):
            u.login_item(self.seed, True, agents)
        u.login_item(self.seed, False, agents)
        self.assertFalse(item.exists())

    def test_seed_outlives_app_replacement(self):
        resources = self.tmp/'Resources'
        for name, contents in self.files.items():
            path = resources/name.replace('scripts/', 'host/')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        snap = u.seed_bundle(resources)
        self.assertEqual(u.seed_bundle(resources), snap)
        (resources/'host'/'nestra_ui.py').unlink()
        self.assertEqual(u.version_of(snap), '0.48.0')
        self.assertTrue((snap.parent.parent/'benchmarks'/'climb_routing_manifest.json').exists())

    def test_slot_restrictions(self):
        for path in ('../scripts/a.py', '/etc/test', 'scripts/../x.py', 'benchmarks/file', 'scripts/.env'):
            self.assertFalse(u.allowed(path))
        with self.assertRaises(u.UpdateError):
            u.ReleaseRedirect().redirect_request(None,None,302,'',{},'http://github.com/x')
        with self.assertRaises(u.UpdateError):
            u.ReleaseRedirect().redirect_request(None,None,302,'',{},'https://unknown.example/x')

    def run_upgrade(self, failure='', hot=False):
        self.build()
        # Simulate the old host keeping a workspace task alive during staging.
        seed = self.tmp/'installed'/'scripts'
        seed.mkdir(parents=True)
        (seed.parent/'benchmarks').mkdir()
        (seed.parent/'benchmarks/climb_routing_manifest.json').write_bytes(b'{}')
        marker = self.tmp/'busy'
        marker.touch()
        for name, contents in self.files.items():
            if not name.startswith('scripts/'):
                continue
            if name.endswith('/nestra_ui.py'):
                contents = contents.replace(b'        if _HANDOFF_WATCHERS or any', b'        if (Path.home()/"busy").exists(): return True\n        if _HANDOFF_WATCHERS or any')
            (seed/Path(name).name).write_bytes(contents)
        if hot:
            files = self.files.copy()
            files['scripts/nestra_ui.py'] = (seed/'nestra_ui.py').read_bytes().replace(b'0.48.0', b'0.48.1')
            files['scripts/nestra_worker.py'] += b'\n# Updated worker policy\n'
            host_release.package(files, self.version, self.key, self.feed)
        if failure:
            # A correctly signed release can still fail initial health or crash after readiness.
            files = self.files.copy()
            script = files['scripts/nestra_ui.py'].replace(b'VERSION = "0.48.0"', b'VERSION = "0.48.1"')
            fault = (b'raise SystemExit(4)' if failure == 'early' else b'threading.Timer(0.35, lambda: os._exit(5)).start()')
            files['scripts/nestra_ui.py'] = script.replace(b'if __name__ == "__main__":', fault+b'\nif __name__ == "__main__":')
            host_release.package(files, self.version, self.key, self.feed)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        u.write('enabled', True)
        runner = """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import nestra_update as u
u.download=lambda url, limit: (Path.home()/'feed'/url.split('/')[-1]).read_bytes()
sys.exit(u.supervise(Path(sys.argv[1])/'nestra_ui.py',['ui','--port',sys.argv[2]],'127.0.0.1',int(sys.argv[2]),soak=0.8,interval=0.08))
"""
        log = (self.tmp/'host.log').open('w')
        self.addCleanup(log.close)
        proc = subprocess.Popen([sys.executable, '-I', '-B', '-c', runner, str(seed), str(port)],
                                stdout=log, stderr=log, env={'HOME':str(self.tmp), 'PATH':os.environ['PATH']})
        def expect(state):
            start = time.monotonic()
            while time.monotonic() - start < 15 and proc.poll() is None:
                try:
                    node = http(port)
                    if node['host_update']['state'] == state:
                        return node
                except (OSError, EOFError):
                    pass
                time.sleep(0.05)
            self.fail(str(u.read('state'))+' '+(self.tmp/'host.log').read_text()[-1400:])
        try:
            before = expect('ready')
            self.assertIn('managed_host_updates', before['capabilities'])
            self.assertEqual(before['version'], '0.48.0')
            self.assertIsNone(u.read('current'))
            if hot:
                after = expect('current')
                self.assertEqual(after['node_id'], before['node_id'])
                self.assertEqual(after['version'], before['version'])
                self.assertEqual(after['host_update']['worker_version'], self.version)
                self.assertEqual(u.read('current'), self.version)
                return
            marker.unlink()
            after = expect('rolled_back' if failure else 'current')
            self.assertEqual(after['node_id'], before['node_id'])
            self.assertEqual(after['version'], '0.48.0' if failure else self.version)
            self.assertEqual(u.read('current'), None if failure else self.version)
            self.assertEqual(u.read('quarantine'), self.version if failure else None)
        finally:
            proc.terminate()
            proc.wait(timeout=6)

    def test_busy_supervisor_promotes_worker_without_restart(self):
        self.run_upgrade(hot=True)

    def test_background_stage_drain_and_live_activation(self):
        self.run_upgrade()

    def test_rollback_failed_startup(self):
        self.run_upgrade('early')

    def test_rollback_after_ready_crash(self):
        self.run_upgrade('late')

    def stage_worker(self, bad=False):
        import nestra_live as live
        seed = self.tmp/'installed'/'scripts'
        seed.mkdir(parents=True)
        (seed.parent/'benchmarks').mkdir()
        (seed.parent/'benchmarks/climb_routing_manifest.json').write_bytes(b'{}')
        for k, contents in self.files.items():
            if k.startswith('scripts/'):
                (seed/Path(k).name).write_bytes(contents)
        ui_path = seed/'nestra_ui.py'
        original = (live._active, live._gateway, live._seed)
        def restore():
            live._active, live._gateway, live._seed = original
        self.addCleanup(restore)
        live.start(ui_path, ui_path)
        files = self.files.copy()
        files['scripts/nestra_worker.py'] = files['scripts/nestra_worker.py'].replace(
            b'Answer the immediate question first.', b'NEW WORKER.').replace(
            b'"active": ["progress", "milestones", "sessions", "duration"]',
            b'"active": ["duration", "progress"]' if not bad else b'"active": ["unknown"]')
        files['scripts/nestra_ui.py'] = files['scripts/nestra_ui.py'].replace(b'0.48.0', b'0.48.1')
        host_release.package(files, self.version, self.key, self.feed)
        u.write('enabled', True)
        with patch.object(u, 'download', side_effect=self.download):
            u.check(ui_path)
        return live, u.staged(ui_path)

    def test_overlap_real_turns_and_checkpoint(self):
        # Use the same HTTP handlers, idempotency records, negotiations and
        # review receipts as a phone. Only the model answers are substituted.
        sys.path.insert(0, str(REPO/'tests'))
        self.addCleanup(sys.path.remove, str(REPO/'tests'))
        from test_nestra_v0211_recovery import TestNegotiationRecovery, _http_json, _wait_turn
        case = TestNegotiationRecovery()
        self.addCleanup(case.doCleanups)
        case.setUp()
        live, candidate = self.stage_worker()
        started, release = threading.Event(), threading.Event()
        replies = []
        def provider(mode, prompt, limit):
            if mode == 'chat':
                replies.append(prompt.splitlines()[0])
                if len(replies) == 1:
                    started.set()
                    release.wait(25)
            return case.runner(mode, prompt, limit)
        case.server.chat_store.llm_adapter = ui.nc.HostLLMAdapter(runner=provider)
        paused = case.post()
        self.assertTrue(paused['negotiate_summary']['resumable'])
        status, response = _http_json(case.origin, 'POST', '/api/v1/chat/threads', token=case.token,
                                      payload={'project_id': 'nestra'})
        other = response['thread']['thread_id']
        url = f'/api/v1/chat/threads/{other}/turns'
        request = {'message': 'How does the chat work?', 'client_turn_id': 'keep-running'}
        try:
            status, response = _http_json(case.origin, 'POST', url, token=case.token, payload=request)
            self.assertEqual(status, 202)
            turn = response['turn']['turn_id']
            self.assertTrue(started.wait(5))
            self.assertTrue(case.server.busy_for_update())
            self.assertEqual(live.prepare(candidate), b'L')
            self.assertEqual(live.presentation({})['sections'], ['duration', 'progress'])
            case.post('How does the project picker work?')
            self.assertTrue(replies[0].startswith('Answer the immediate'))
            self.assertTrue(replies[1].startswith('NEW WORKER'))
            duplicate = _http_json(case.origin, 'POST', url, token=case.token, payload=request)[1]
            self.assertEqual(duplicate['turn']['turn_id'], turn)
        finally:
            release.set()
        result = _wait_turn(case.origin, case.token, other, turn)
        self.assertEqual(result['turn']['status'], 'completed')
        self.assertEqual(len(replies), 2)
        self.assertEqual(live.resolve('0.48.0').version, '0.48.0')
        self.assertEqual(live.resolve().version, self.version)
        self.assertEqual(json.loads(case.file.read_bytes())['worker_version'], '0.48.0')
        answer = case.post('Czemu astra unavailable?')
        completed = case.post(**case.resume_payload(answer))
        self.assertTrue(completed['negotiate_summary']['resumed'])
        self.assertEqual(completed['negotiate_summary']['consensus'], 'approved')
        self.assertEqual(case.counts['negotiate_r0:astra'], 1)
        draft = next((case.auth/'drafts').glob('*.json'))
        self.assertEqual(json.loads(draft.read_bytes())['worker_version'], '0.48.0')

    def test_bad_worker_quarantined_before_admission(self):
        live, candidate = self.stage_worker(bad=True)
        self.assertEqual(live.prepare(candidate), b'N')
        self.assertEqual(live.version(), '0.48.0')
        self.assertEqual(u.read('quarantine'), self.version)
        self.assertIsNone(u.staged(self.seed))
        with self.assertRaises(u.UpdateError):
            live.resolve('../0.48.0')

    def test_worker_movement_and_slot_damage(self):
        live, candidate = self.stage_worker()
        generation = live.warm(candidate)
        def cancel(_):
            (self.root/'enabled').unlink()
            return generation
        with patch.object(live, 'warm', side_effect=cancel):
            self.assertEqual(live.prepare(candidate), b'N')
        self.assertEqual(live.version(), '0.48.0')
        u.write('enabled', True)
        self.assertEqual(live.prepare(candidate), b'L')
        with live.bind(self.version):
            with patch('nestra_architect.ask', side_effect=lambda *a, **k: live.bound().version):
                import nestra_architect as arch
                self.assertEqual(arch.pair('opening', 'question', {}), [self.version]*2)
        candidate.with_name('run_neon.py').write_text('changed')
        with self.assertRaises(u.UpdateError):
            live.resolve(self.version)
        self.assertEqual(live.resolve().version, '0.48.0')

    def test_low_disk_defers_archive(self):
        self.build()
        u.write('enabled', True)
        with patch.object(u, 'download', side_effect=self.download) as get, patch.object(u.shutil, 'disk_usage') as disk:
            disk.return_value.free = 1024
            u.check(self.seed)
            self.assertEqual(get.call_count, 1)
            self.assertEqual(u.status('0.48.0')['state'], 'deferred')
            self.assertIsNone(u.read('pending'))

    def test_cli_resume_resolves_trusted_pins(self):
        import nestra_run
        live, candidate = self.stage_worker()
        seed = live._seed
        with patch.object(nestra_run, '_load_and_verify_approval') as load:
            args = ['resume', '--state-dir=example']
            load.return_value = (None, {'worker_version': self.version})
            self.assertEqual(u.cli_script(seed, args), candidate)
            u.write('current', self.version)
            load.return_value = (None, {'worker_version': '0.48.0'})
            self.assertEqual(u.cli_script(seed, args), seed)
            self.assertEqual(u.cli_script(seed, ['status']), candidate)
            load.return_value = (None, {'worker_version': '../0.48.0'})
            with self.assertRaises(u.UpdateError):
                u.cli_script(seed, args)

    def test_real_bridge_processes_overlap(self):
        from concurrent.futures import ThreadPoolExecutor
        import run_astra
        live, candidate = self.stage_worker()
        # Two executable provider doubles, each loaded from its own release slot.
        bridge = self.files['scripts/run_astra.py'].split(b'if __name__ ==')[0] + b"""
def find_codex_binary():
    return 'selected-provider'
if __name__ == '__main__':
    import sys,time
    from pathlib import Path
    if '--help' in sys.argv:
        raise SystemExit(0)
    work = Path(sys.stdin.read().strip().splitlines()[-1])
    label = 'RELEASE'
    (work/label).touch()
    for _ in range(300):
        if label == 'new' or (work/'allow').exists():
            break
        time.sleep(.05)
    print('=== ASTRA RESPONSE ===')
    print(label)
    print('=== END ASTRA RESPONSE ===')
"""
        (live._seed.parent/'run_astra.py').write_bytes(bridge.replace(b'RELEASE', b'old'))
        # Construct a second release to ensure that the newest wins.
        files = self.files.copy()
        self.version = '0.48.2'
        files['scripts/nestra_ui.py'] = files['scripts/nestra_ui.py'].replace(b'0.48.0', b'0.48.2')
        files['scripts/run_astra.py'] = bridge.replace(b'RELEASE', b'new')
        host_release.package(files, self.version, self.key, self.feed)
        with patch.object(u, 'download', side_effect=self.download):
            u.check(live._seed)
        def invoke():
            adapter = ui.nc.HostLLMAdapter()
            adapter.generation = live.resolve()
            return adapter._invoke_prompt('chat', str(self.tmp), partner='astra')
        with patch.object(run_astra, 'find_codex_binary', return_value=None), \
                patch.dict(os.environ, {'NESTRA_CHAT_LLM_DISABLED': '', 'PYTHONDONTWRITEBYTECODE': '1'}), \
                ThreadPoolExecutor(max_workers=1) as pool:
            previous = pool.submit(invoke)
            try:
                for _ in range(120):
                    if (self.tmp/'old').exists():
                        break
                    time.sleep(.025)
                self.assertTrue((self.tmp/'old').exists())
                self.assertEqual(live.prepare(candidate), b'N')
                self.assertEqual(live.prepare(u.staged(live._seed)), b'L')
                self.assertEqual(invoke(), ('new', 'llm'))
                self.assertFalse(previous.done())
            finally:
                (self.tmp/'allow').touch()
            self.assertEqual(previous.result(), ('old', 'llm'))
            self.assertEqual(u.selected(live._seed).parent, live.resolve().scripts)

    def test_workspace_review_and_approval_stay_on_original_worker(self):
        sys.path.insert(0, str(REPO/'tests'))
        self.addCleanup(sys.path.remove, str(REPO/'tests'))
        from test_nestra_workspace import WorkspaceTests, arch
        case = WorkspaceTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.use_registered_profiles()
        live, candidate = self.stage_worker()
        seen = []
        def provider(*args, **kwargs):
            seen.append(live.bound().version)
            return case.reply(*args, **kwargs)
        with patch.object(arch, '_invoke', provider):
            case.api(case.plan)
            draft = case.stage('draft')
            self.assertEqual(live.prepare(candidate), b'L')
            review = case.action(draft, 'review')
            case.api(review)
            reviewed = case.stage('reviewed')
            case.api(review)
            self.assertEqual(seen, ['0.48.0']*9)
            approve = case.action(reviewed, 'approve')
            case.api(approve)
            approved = case.stage('approved')
            case.api(approve)
            state = ui.resolve_run_dir(case.srv.runs_root, approved['run_key'])
            _, record = ui.nr._load_and_verify_approval(state)
            self.assertEqual(record['worker_version'], '0.48.0')
            self.assertEqual(record['plan_sha256'], reviewed['sha256'])
            self.assertFalse(ui.nr.get_status(state)['sessions_used'])
            self.assertEqual(live.version(), self.version)

    def stage_second(self, live, change=None):
        files = self.files.copy()
        self.version = '0.48.2'
        files['scripts/nestra_ui.py'] = files['scripts/nestra_ui.py'].replace(b'0.48.0', b'0.48.2')
        if change:
            change(files)
        host_release.package(files, self.version, self.key, self.feed)
        with patch.object(u, 'download', side_effect=self.download):
            u.check(live._seed)
        return u.staged(live._seed)

    def test_two_live_upgrades_agree_with_cli_even_during_download(self):
        live, first = self.stage_worker()
        self.assertEqual(live.prepare(first), b'L')
        second = self.stage_second(live)
        self.assertEqual(u.selected(live._seed), first)
        self.assertEqual(live.prepare(second), b'L')
        self.assertEqual(u.selected(live._seed), second)
        second.with_name('run_neon.py').write_text('damaged')
        with u.lock('download.lock'):
            self.assertEqual(live.resolve().version, '0.48.1')
        self.assertEqual(u.selected(live._seed), first)
        self.assertEqual(u.read('quarantine'), '0.48.2')
        self.assertEqual(live.version(), '0.48.1')
        with self.assertRaises(u.UpdateError):
            live.resolve('0.48.2')

    def test_shared_benchmark_requires_idle(self):
        live, first = self.stage_worker()
        self.assertEqual(live.prepare(first), b'L')
        second = self.stage_second(live, lambda files: files.update({'benchmarks/climb_routing_manifest.json': b'[]'}))
        self.assertEqual(live.prepare(second), b'C')
        self.assertEqual(u.selected(live._seed), first)
        self.assertEqual(live.version(), '0.48.1')

    def test_reject_bridge_missing_required_cli_option(self):
        live, first = self.stage_worker()
        def break_parser(files):
            path = 'scripts/run_astra.py'
            files[path] = files[path].replace(b'"--effort",', b'"--obsolete",')
        second = self.stage_second(live, break_parser)
        self.assertEqual(live.prepare(second), b'N')
        self.assertEqual(live.version(), '0.48.0')
        self.assertEqual(u.read('quarantine'), '0.48.2')

    def test_damaged_worker_blocks_review_before_consuming_request_and_new_plan_recovers(self):
        sys.path.insert(0, str(REPO/'tests'))
        self.addCleanup(sys.path.remove, str(REPO/'tests'))
        from test_nestra_workspace import WorkspaceTests
        case = WorkspaceTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.use_registered_profiles()
        live, candidate = self.stage_worker()
        self.assertEqual(live.prepare(candidate), b'L')
        case.api(case.plan)
        draft = case.stage('draft')
        request = case.action(draft, 'review')
        candidate.with_name('run_neon.py').write_text('damaged')
        self.assertEqual(case.api(request, expected=409)['error'], 'worker_unavailable')
        self.assertEqual(case.stage('draft')['sha256'], draft['sha256'])
        self.assertEqual(case.api(request, expected=409)['error'], 'worker_unavailable')
        self.assertEqual(len(case.calls), 5)
        self.assertEqual(live.version(), '0.48.0')
        case.thread = case.new_thread()
        case.api(case.plan)
        case.stage('draft')
        self.assertEqual(len(case.calls), 10)
