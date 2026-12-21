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
        self.version = '0.47.1'

    def build(self, change=b'', version=None):
        files = self.files.copy()
        script = files['scripts/nestra_ui.py'].replace(
            b'VERSION = "0.47.0"', b'VERSION = "'+(version or self.version).encode()+b'"')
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
        for key, value in [('version', '2.0.1'), ('version', '../0.47.1'), ('sha256', '0'*64),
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
            self.assertEqual(u.status('0.47.0')['state'], 'rolled_back')
            self.assertEqual(get.call_count, 2)

    def test_recover_damaged_slots_and_pointers(self):
        self.build()
        u.write('enabled', True)
        with patch.object(u, 'download', side_effect=self.download):
            u.check(self.seed)
        old = u.candidate(self.seed)
        u.write('previous', self.version)
        u.write('current', '0.47.2')
        self.assertEqual(u.recover(self.seed), old)
        self.assertEqual(u.read('current'), self.version)
        self.assertIsNone(u.read('previous'))
        old.unlink()
        self.assertEqual(u.recover(self.seed), self.seed)
        self.assertIsNone(u.read('current'))
        self.assertEqual(u.read('quarantine'), '0.47.2')
        for damaged in ('"0.47.2"', '"invalid"', '{', '[]'):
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
        tag = 'v0.47.0'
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
                                  args=(server, child, lambda: False, '0.47.0'), daemon=True)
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
        u.write('pending', '0.47.2')
        with patch.object(u, 'download', side_effect=self.download) as get:
            u.check(self.seed)
            self.assertEqual(get.call_count, 1)
        self.assertEqual(u.read('pending'), '0.47.2')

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
        self.assertEqual(u.version_of(snap), '0.47.0')
        self.assertTrue((snap.parent.parent/'benchmarks'/'climb_routing_manifest.json').exists())

    def test_slot_restrictions(self):
        for path in ('../scripts/a.py', '/etc/test', 'scripts/../x.py', 'benchmarks/file', 'scripts/.env'):
            self.assertFalse(u.allowed(path))
        with self.assertRaises(u.UpdateError):
            u.ReleaseRedirect().redirect_request(None,None,302,'',{},'http://github.com/x')
        with self.assertRaises(u.UpdateError):
            u.ReleaseRedirect().redirect_request(None,None,302,'',{},'https://unknown.example/x')

    def run_upgrade(self, failure=''):
        self.build()
        # Simulate the old host keeping a workspace task alive during staging.
        seed = self.tmp/'installed'/'scripts'
        seed.mkdir(parents=True)
        marker = self.tmp/'busy'
        marker.touch()
        for name, contents in self.files.items():
            if not name.startswith('scripts/'):
                continue
            if name.endswith('/nestra_ui.py'):
                contents = contents.replace(b'        if _HANDOFF_WATCHERS or any', b'        if (Path.home()/"busy").exists(): return True\n        if _HANDOFF_WATCHERS or any')
            (seed/Path(name).name).write_bytes(contents)
        if failure:
            # A correctly signed release can still fail initial health or crash after readiness.
            files = self.files.copy()
            script = files['scripts/nestra_ui.py'].replace(b'VERSION = "0.47.0"', b'VERSION = "0.47.1"')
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
            self.assertEqual(before['version'], '0.47.0')
            self.assertIsNone(u.read('current'))
            marker.unlink()
            after = expect('rolled_back' if failure else 'current')
            self.assertEqual(after['node_id'], before['node_id'])
            self.assertEqual(after['version'], '0.47.0' if failure else self.version)
            self.assertEqual(u.read('current'), None if failure else self.version)
            self.assertEqual(u.read('quarantine'), self.version if failure else None)
        finally:
            proc.terminate()
            proc.wait(timeout=6)

    def test_background_stage_drain_and_live_activation(self):
        self.run_upgrade()

    def test_rollback_failed_startup(self):
        self.run_upgrade('early')

    def test_rollback_after_ready_crash(self):
        self.run_upgrade('late')
