"""Per-user, opt-in updates for the standalone Python host and managed CLI.

The launcher stays outside the slots. Only a public key is distributed. Neither
HTTP clients nor project data can select an update URL, key, or command.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import plistlib
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from zipfile import ZipFile, BadZipFile

RELEASES = 'https://github.com/sintezo/nestra/releases/'
MANIFEST = 'nestra-host.json'
ARCHIVE = 'nestra-host.zip'
MAX_SIZE = 16 * 1024 * 1024
KEY = b"""\
-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAwIPbc1zKQ7fYySrc24wB
gJpKVlGkmGLXt2RYvfz4QQ4amfYWpwfgurxAYGHRIH6Fv8Vt8x95XQ5BvFoN3SiT
E/KHmvJJ/kWfArIlBZPq2Zn12agmS1wlEaSquN3biTVIzT1Tl6ES4vC54d+eBzfv
yexhMyJiUgPdTAfeIpz1U2uYGuD4k67WGf5Kb093kcWQqLbaXhEMEV7dDkdfF4QL
ClcxTqX6k+NhN3a26mJWMmJEA1+arKx/2OERXJ93Dbm05XVFxqjVL4SgY6BxmYW/
5PLKjvX9bcLkSUVEc3fnVoX+cYQi+eGbOwVKqMMFZQzA1q1X3N5AbpPJh5H6YOfP
KQqwlq8mZKQ15Ne6hO4JCCkK2z3mM5/fMQLqVzku3vZhRd8m3q41a7wQks3v+3S9
M4pGGOoq3j81MkRl2TUwUpkrKghxCMajJtQ0avJ1AfAtXXfuQMZ58JXk07yd4NKs
/43QDy566XkEjsf7Ps8JcDlvhNuIGxywvEk1FS/k19+TAgMBAAE=
-----END PUBLIC KEY-----
"""
ROOT = Path.home() / '.nestra' / 'updates'
OPENSSL = '/usr/bin/openssl'


class UpdateError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise UpdateError(reason)


def number(version):
    require(isinstance(version, str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}', version), 'invalid version')
    return tuple(map(int, version.split('.')))


def version_of(script):
    match = re.search(rb'^VERSION = "([0-9.]+)"$', script.read_bytes(), re.M)
    require(match, 'missing host version')
    version = match[1].decode()
    number(version)
    return version


def private(path):
    require(not ROOT.parent.is_symlink() and not ROOT.is_symlink(), 'linked update folder')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink() and path.stat().st_uid == os.getuid()
            and not path.stat().st_mode & 0o077, 'unsafe update folder')
    return path


def write(name, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=private(ROOT), delete=False) as out:
        json.dump(data, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, ROOT / name)


def read(name, default=None):
    try:
        return json.loads((ROOT / name).read_bytes())
    except FileNotFoundError:
        return default


@contextlib.contextmanager
def lock(name):
    fd = os.open(private(ROOT) / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def signed_bytes(version, digest, archive):
    number(version)
    require(all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) for h in (digest, archive)), 'invalid digest')
    return f'nestra-host-v1\n{version}\n{digest}\n{archive}\n'.encode('ascii')


def verify(manifest):
    require(isinstance(manifest, dict) and set(manifest) == {'version', 'sha256', 'archive', 'signature'}, 'invalid manifest')
    version = manifest['version']
    body = signed_bytes(version, manifest['sha256'], manifest['archive'])
    require(isinstance(manifest['signature'], str), 'invalid signature')
    sig = base64.b64decode(manifest['signature'], validate=True)
    with tempfile.TemporaryDirectory() as tmp:
        pub, signature = Path(tmp)/'key', Path(tmp)/'signature'
        pub.write_bytes(KEY)
        signature.write_bytes(sig)
        result = subprocess.run([OPENSSL, 'dgst', '-sha256', '-verify', str(pub), '-signature', str(signature)],
                                input=body, capture_output=True, timeout=5)
        require(result.returncode == 0, 'signature rejected')
    return version


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        require(url.scheme == 'https' and url.netloc in {
            'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'
        }, 'unexpected download location')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, limit):
    with urllib.request.build_opener(ReleaseRedirect()).open(url, timeout=15) as response:
        data = response.read(limit + 1)
        require(response.status == 200 and len(data) <= limit, 'invalid download')
        return data


def allowed(name):
    return re.fullmatch(r'(scripts/[a-z][a-z0-9_]*\.py|benchmarks/(climb_routing|app_perf_chat)_[a-z_]+\.json)', name)


def filemap(root):
    result = {}
    for folder in ('scripts', 'benchmarks'):
        require(not (root/folder).is_symlink(), 'linked directory')
        for path in (root/folder).iterdir():
            name = folder + '/' + path.name
            require(allowed(name) and path.is_file() and not path.is_symlink(), 'unexpected file')
            result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def inventory(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def validate_slot(folder, version):
    require(not folder.is_symlink(), 'linked release')
    manifest = json.loads((folder/'manifest.json').read_bytes())
    require(verify(manifest) == version and inventory(filemap(folder)) == manifest['sha256'], 'modified release')
    script = folder/'scripts'/'nestra_ui.py'
    require(version_of(script) == version, 'wrong host version')
    return script


def unpack(archive, target, manifest):
    # Never extract paths or file attributes supplied by the archive.
    verify(manifest)
    require(hashlib.sha256(archive).hexdigest() == manifest['archive'], 'wrong archive')
    with ZipFile(io.BytesIO(archive)) as z:
        entries = z.infolist()
        require(len(entries) <= 256 and sum(x.file_size for x in entries) <= MAX_SIZE, 'oversize release')
        for member in entries:
            require(allowed(member.filename), 'invalid filename')
            path = target / member.filename
            path.parent.mkdir(exist_ok=True)
            with path.open('xb') as f:
                f.write(z.read(member))
            if path.suffix == '.py':
                path.chmod(0o700)
    (target/'manifest.json').write_text(json.dumps(manifest))
    validate_slot(target, manifest['version'])


def enabled():
    return (ROOT/'enabled').is_file()


def selected(seed):
    current = read('current')
    if current is not None and number(current) > number(version_of(seed)):
        return validate_slot(ROOT/current, current)
    return seed


def cli_script(seed, args):
    if args and args[0] in ('run', 'resume') and not {'-h', '--help'}.intersection(args):
        import nestra_run as runner
        state = Path(runner.parse_args(args).state_dir).expanduser()
        _, approval = runner._load_and_verify_approval(state)
        release = approval.get('worker_version')
        if release is not None:
            number(release)
            if release == version_of(seed):
                return seed
            return validate_slot(ROOT/release, release)
    return selected(seed)


def recover(seed):
    """Only the supervisor changes runtime pointers, never a status reader."""
    try:
        return selected(seed)
    except (ValueError, OSError, subprocess.SubprocessError):
        pass

    def pointer(name):
        try:
            value = read(name)
            number(value)
            return value
        except (ValueError, OSError):
            return None

    failed = pointer('current')
    previous = pointer('previous')
    fallback = seed
    if (previous and number(previous) > number(version_of(seed))
            and (not failed or number(previous) < number(failed))):
        try:
            fallback = validate_slot(ROOT/previous, previous)
        except (ValueError, OSError, subprocess.SubprocessError):
            failed = failed or previous
    if failed:
        write('quarantine', max(failed, pointer('quarantine') or '0.0.0', key=number))
    write('current', previous if fallback != seed else None)
    write('previous', None)
    write('state', 'rolled_back')
    return fallback


def status(version):
    on = enabled()
    try:
        state = read('state', 'idle') if on else 'disabled'
        require(state in ('disabled', 'idle', 'checking', 'ready', 'restarting', 'rolled_back',
                          'offline', 'current', 'rejected', 'deferred'), 'invalid state')
    except (OSError, ValueError):
        state = 'offline'
    return dict(enabled=on, state=state, version=version)


def check(seed):
    with lock('download.lock'):
        if not enabled():
            return
        write('state', 'checking')
        try:
            manifest = json.loads(download(RELEASES+'latest/download/'+MANIFEST, 4096))
            version = verify(manifest)
            active = version_of(selected(seed))
            failed = read('quarantine', '0.0.0')
            if number(version) <= max(number(active), number(failed)):
                write('state', 'rolled_back' if number(failed) > number(active) else 'current')
                return
            pending = read('pending')
            if pending and number(pending) > number(version):
                write('state', 'ready')
                return
            slot = ROOT/version
            require(not slot.is_symlink(), 'linked release')
            if slot.exists():
                try:
                    validate_slot(slot, version)
                except (ValueError, OSError):
                    # Preserve damaged files for diagnosis. Never touch an active slot.
                    require(version != read('current'), 'active release')
                    slot.rename(ROOT/f'damaged-{version}-{time.time_ns()}')
            if not slot.exists():
                # Pinned releases may still be needed by a paused operation.
                # Never remove a slot to make room for a different version.
                if shutil.disk_usage(ROOT).free < 4 * MAX_SIZE:
                    write('state', 'deferred')
                    return
                payload = download(RELEASES+'download/v'+version+'/'+ARCHIVE, MAX_SIZE)
                with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                    target = Path(temp)/'release'
                    target.mkdir(mode=0o700)
                    unpack(payload, target, manifest)
                    target.rename(slot)
            validate_slot(slot, version)
            require(json.loads((slot/'manifest.json').read_bytes())['sha256'] == manifest['sha256'],
                    'conflicting release for staged version')
            if enabled():
                write('pending', version)
                write('state', 'ready')
        except (ValueError, BadZipFile):
            write('state', 'rejected')
            raise
        except Exception:
            write('state', 'offline')
            raise


def candidate(seed):
    pending = read('pending')
    if not pending or not enabled():
        return None
    if number(pending) <= max(number(version_of(seed)), number(read('current') or '0.0.0'),
                              number(read('quarantine', '0.0.0'))):
        return None
    return validate_slot(ROOT/pending, pending)


def staged(seed):
    # Don't clear a newer pointer while another process publishes a download.
    if not enabled() or not (ROOT/'pending').exists():
        return None
    try:
        with lock('download.lock'):
            try:
                return candidate(seed)
            except (OSError, ValueError, subprocess.SubprocessError):
                (ROOT/'pending').unlink(missing_ok=True)
                write('state', 'rejected')
    except BlockingIOError:
        pass
    return None


def poll(seed, stop):
    # Wall time catches long sleeps even on systems whose monotonic clock pauses.
    due = 0
    before = time.time()
    while not stop.is_set():
        now = time.time()
        if now < before or now - before > 300:
            due = 0
        before = now
        if not enabled():
            due = 0
        elif now >= due or (ROOT/'requested').exists():
            try:
                (ROOT/'requested').unlink(missing_ok=True)
                check(seed)
                due = now + random.uniform(14, 16)*60
            except Exception:
                due = now + random.uniform(600, 900)
        stop.wait(10)


class Admission:
    """Serialize drain with write admission, never with execution of a request."""
    def __init__(self, starting=False):
        self.lock = threading.Lock()
        self.closed = starting
        self.inflight = 0

    @contextlib.contextmanager
    def admit(self):
        with self.lock:
            accepted = not self.closed
            if accepted:
                self.inflight += 1
        try:
            yield accepted
        finally:
            if accepted:
                with self.lock:
                    self.inflight -= 1

    def drain(self, busy):
        with self.lock:
            if self.closed or self.inflight or busy():
                return False
            self.closed = True
            return True


def child_control(server, channel, busy, version):
    """Private parent/child channel. There is deliberately no HTTP update action."""
    def idle():
        try:
            return server.admission.drain(busy)
        except Exception:
            return False

    try:
        with channel:
            channel.sendall(json.dumps([server.server_port, server.node_id, version]).encode()+b'\n')
            if channel.recv(1) != b'Y':
                return
            with server.admission.lock:
                server.admission.closed = False
            while channel.recv(1) == b'?':
                if enabled() and getattr(server, 'live_seed', None):
                    import nestra_live as live
                    try:
                        candidate_script = staged(server.live_seed)
                        result = live.prepare(candidate_script) if candidate_script else b'N'
                    except (ValueError, OSError, subprocess.SubprocessError):
                        result = b'N'
                    if result != b'C':
                        channel.sendall(result)
                        continue
                ready = enabled() and idle()
                channel.sendall(b'Y' if ready else b'N')
                if ready:
                    return
    except OSError:
        pass
    finally:
        # A terminated launcher must not strand an orphan on the service port.
        # Let any writes it already accepted finish before releasing the port.
        while not server.admission.closed and not idle():
            time.sleep(1)
        server.shutdown()


def health(channel, version, host, port, expected_node):
    channel.settimeout(15)
    with channel.makefile('rb') as stream:
        actual_port, node, child_version = json.loads(stream.readline(2048))
    require(child_version == version and (not port or actual_port == port), 'wrong child')
    require(node and (not expected_node or expected_node == node), 'node changed')
    conn = http.client.HTTPConnection(host, actual_port, timeout=3)
    try:
        conn.request('GET', '/api/v1/node')
        response = conn.getresponse()
        data = json.loads(response.read(65536))
        require(response.status == 200 and data.get('is_loopback_owner') is True
                and data['node_id'] == node and data['version'] == version
                and 'conversation_workspace' in data['capabilities'], 'host health check failed')
    finally:
        conn.close()
    return node


def supervise(seed, args, host, port, *, soak=60, interval=2):
    """One gateway. Cold replacements must survive a full minute. Compatible
    workers switch after an isolated readiness check in the running gateway."""
    stop = threading.Event()
    child = None
    node = None
    trial = None
    launch = recover(seed)

    def terminate(signum, frame):
        stop.set()
        if child is not None and child.poll() is None:
            child.send_signal(signum)

    def rollback():
        write('quarantine', trial.parent.parent.name)
        write('state', 'rolled_back')

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, terminate)
    threading.Thread(target=poll, args=(seed, stop), daemon=True).start()
    try:
        while not stop.is_set():
            version = version_of(launch)
            parent, remote = socket.socketpair()
            next_script = None
            with parent, remote:
                try:
                    child = subprocess.Popen(
                        [sys.executable, '-I', '-B', str(launch), *args],
                        pass_fds=(remote.fileno(),),
                        env={**os.environ, 'NESTRA_CONTROL_FD': str(remote.fileno()),
                             'NESTRA_SUPERVISOR_SEED': str(seed.resolve())})
                    remote.close()
                    node = health(parent, version, host, port, node)
                    if stop.is_set():
                        return 0
                    parent.sendall(b'Y')
                    parent.settimeout(None)
                    deadline = time.monotonic() + soak
                except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
                    if child is not None and child.poll() is None:
                        child.kill()
                        child.wait()
                    if stop.is_set():
                        return 0
                    if not trial:
                        raise
                    rollback()
                    trial = None
                    launch = recover(seed)
                    continue

                while child.poll() is None:
                    try:
                        child.wait(timeout=interval)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if stop.is_set():
                        continue
                    if trial:
                        if time.monotonic() >= deadline:
                            write('previous', read('current'))
                            write('current', version)
                            trial = None
                            write('state', 'current')
                        continue
                    try:
                        next_script = staged(seed)
                        if not next_script:
                            continue
                        parent.sendall(b'?')
                        response = parent.recv(1)
                        if response == b'L':
                            # A compatible worker is already serving. Do not
                            # close admission, sever streams or rebind the port.
                            with lock('download.lock'):
                                if candidate(seed) == next_script:
                                    write('previous', read('current'))
                                    write('current', version_of(next_script))
                                    write('state', 'current')
                        if response == b'Y':
                            write('state', 'restarting')
                            child.wait()
                            break
                        next_script = None
                    except (OSError, ValueError, subprocess.SubprocessError):
                        next_script = None
                        continue
                if stop.is_set():
                    return 0
                if trial:
                    rollback()
                    trial = None
                elif next_script:
                    trial = staged(seed)
                else:
                    return child.returncode
                launch = trial or recover(seed)
                args = [arg for arg in args if arg != '--open']
    finally:
        stop.set()
        if child and child.poll() is None:
            child.terminate()
            child.wait()


def seed_bundle(resources):
    """A running host must never import files from a replaced app bundle."""
    version = version_of(resources/'host'/'nestra_ui.py')
    base = private(private(ROOT)/'seeds')
    with tempfile.TemporaryDirectory(dir=base) as temp:
        target = Path(temp)/'runtime'
        for src, dst in (('host', 'scripts'), ('benchmarks', 'benchmarks')):
            require(not (resources/src).is_symlink(), 'linked resource directory')
            (target/dst).mkdir(parents=True)
            for path in (resources/src).iterdir():
                if allowed(dst+'/'+path.name):
                    require(not path.is_symlink(), 'linked resource')
                    shutil.copyfile(path, target/dst/path.name)
                    if dst == 'scripts':
                        (target/dst/path.name).chmod(0o700)
        content = inventory(filemap(target))
        slot = base/(version+'-'+content)
        if not slot.exists():
            target.rename(slot)
        require(not slot.is_symlink() and inventory(filemap(slot)) == content, 'invalid app snapshot')
        return slot/'scripts'/'nestra_ui.py'


def login_item(seed, enable, directory):
    # Effective at next login. Never stop or rewrite an existing managed host.
    label = 'dev.nestra.studio.host'
    plist = directory/(label + '.plist')
    if not enable:
        if plist.exists():
            require(not plist.is_symlink() and plistlib.loads(plist.read_bytes()).get('Label') == label,
                    'unrecognized login item')
            plist.unlink()
        return
    require(not (directory/'ai.sintezo.nestra.ui.plist').exists(), 'an existing host already starts at login')
    if seed.parent.name == 'host':
        seed = seed_bundle(seed.parent.parent)
    require((seed.parent/'nestra_update.py').is_file(), 'missing supervisor')
    program = [sys.executable, '-I', '-B', str(seed.parent/'nestra_update.py'), 'ui']
    config = dict(Label=label, ProgramArguments=program, RunAtLoad=True, KeepAlive=True,
                  EnvironmentVariables={'PATH': f'/opt/homebrew/bin:/usr/local/bin:{Path.home()}/.local/bin:/usr/bin:/bin'})
    directory.mkdir(parents=True, exist_ok=True)
    with plist.open('xb') as f:
        plistlib.dump(config, f)


def command(seed, argv):
    parser = argparse.ArgumentParser(prog='nestra update')
    parser.add_argument('action', choices=['adopt', 'enable', 'disable', 'check', 'status', 'login-on', 'login-off'])
    action = parser.parse_args(argv).action
    if action.startswith('login-'):
        require(sys.platform == 'darwin', 'login items require macOS')
        login_item(seed, action == 'login-on', Path.home()/'Library'/'LaunchAgents')
    elif action in ('adopt', 'enable'):
        write('enabled', True)
        write('requested', True)
    elif action == 'disable':
        (ROOT/'enabled').unlink(missing_ok=True)
        (ROOT/'requested').unlink(missing_ok=True)
        (ROOT/'pending').unlink(missing_ok=True)
    elif action == 'check':
        require(enabled(), 'enable automatic host updates first')
        check(seed)
    print(json.dumps(status(version_of(selected(seed)))))
    return 0


def main():
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    seed = Path(__file__).resolve().with_name('nestra_ui.py')
    args = sys.argv[1:]
    if args[:1] == ['--bundle']:
        seed = seed_bundle(seed.parent.parent)
        args = args[1:]
        os.chdir(Path.home())
    if args[:1] == ['update']:
        return command(seed, args[1:])
    if args[:1] == ['ui'] and not {'-h', '--help'}.intersection(args):
        sys.path.insert(0, str(seed.parent))
        import nestra_ui
        config = nestra_ui.parse_args(args)
        require(config.host in nestra_ui.LOOPBACK_HOSTS, 'loopback only')
        with lock('host-'+str(config.port)+'.lock'):
            return supervise(seed, args, config.host, config.port)
    sys.path.insert(0, str(seed.parent))
    os.execv(sys.executable, [sys.executable, '-B', str(cli_script(seed, args)), *args])


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, BadZipFile, subprocess.SubprocessError) as error:
        print(f'Nestra update: {error}', file=sys.stderr)
        raise SystemExit(1)
