"""Build the signed stable host assets from an exact, public Git tag."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'skill'/'scripts'))
import nestra_update as update


def package(files, version, key, out):
    update.number(version)
    buffer = io.BytesIO()
    hashes = {}
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED) as z:
        for name, content in sorted(files.items()):
            update.require(update.allowed(name), 'unexpected host file')
            hashes[name] = hashlib.sha256(content).hexdigest()
            z.writestr(name, content)
    payload = buffer.getvalue()
    update.require(len(payload) <= update.MAX_SIZE, 'host too large')
    digest = update.inventory(hashes)
    archive = hashlib.sha256(payload).hexdigest()
    body = update.signed_bytes(version, digest, archive)
    signature = subprocess.run([update.OPENSSL, 'dgst', '-sha256', '-sign', str(key)],
                               input=body, stdout=subprocess.PIPE, check=True).stdout
    manifest = dict(version=version, sha256=digest, archive=archive,
                    signature=base64.b64encode(signature).decode('ascii'))
    with tempfile.TemporaryDirectory() as test:
        update.unpack(payload, Path(test), manifest)
    out.mkdir(parents=True, exist_ok=True)
    (out/update.ARCHIVE).write_bytes(payload)
    (out/update.MANIFEST).write_text(json.dumps(manifest, sort_keys=True))
    return manifest


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def verify_tag(tag, commit):
    ref = 'refs/tags/' + tag
    remote = git('ls-remote', 'https://github.com/sintezo/nestra.git', ref, ref+'^{}')
    refs = {name: sha for sha, name in (line.split() for line in remote.splitlines())}
    update.require(ref in refs and refs.get(ref+'^{}', refs[ref]) == commit, 'remote tag mismatch')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--key', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    version = args.tag.removeprefix('v')
    update.number(version)
    update.require(args.tag == 'v'+version, 'stable tags only')
    update.require(args.key.is_file() and not args.key.is_symlink() and not args.key.stat().st_mode & 0o077,
                   'use a private signing key file')
    commit = git('rev-parse', '--verify', 'refs/tags/'+args.tag+'^{commit}')
    git('merge-base', '--is-ancestor', commit, 'origin/main')
    verify_tag(args.tag, commit)
    archive = subprocess.check_output(['git', 'archive', '--format=zip', commit, 'skill/scripts', 'benchmarks'],
                                      cwd=ROOT)
    with ZipFile(io.BytesIO(archive)) as source:
        files = {path.removeprefix('skill/'): source.read(path) for path in source.namelist()
                 if update.allowed(path.removeprefix('skill/'))}
    update.require(update.KEY in files['scripts/nestra_update.py'], 'tag uses another update key')
    package(files, version, args.key, args.out)
    if args.publish:
        subprocess.run(['gh', 'release', 'upload', args.tag, '--repo', 'sintezo/nestra',
                        str(args.out/update.ARCHIVE), str(args.out/update.MANIFEST)], check=True)
    print(f'Verified {len(files)} host files for {version} at {commit}')


if __name__ == '__main__':
    main()
