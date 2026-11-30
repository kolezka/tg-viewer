"""Record the byte contents of a completed backup, without following links."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


MANIFEST = 'snapshot-manifest.json'
DERIVED = {'parsed_data', 'decrypted_data'}
FORMAT = 'tg-viewer/snapshot-sha256/v1'


def regular_file(name, directory=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    stream = os.fdopen(fd, 'rb')
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        stream.close()
        raise ValueError(f'not a regular file: {str(name)!r}')
    return stream


def fail(error):
    raise error


def inventory(root):
    files = {}
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError('expected a snapshot directory, not a link')
    for base, dirs, names, fd in os.fwalk(root, onerror=fail):
        relative = Path(base).relative_to(root)
        if Path(base) == root:
            dirs[:] = [d for d in dirs if d not in DERIVED]
            names = [n for n in names if n != MANIFEST]
        for d in dirs:
            if not stat.S_ISDIR(os.stat(d, dir_fd=fd, follow_symlinks=False).st_mode):
                raise ValueError(f'linked directory: {str(relative / d)!r}')
        in_media = (len(relative.parts) >= 3 and relative.parts[0].startswith('account-')
                    and relative.parts[1:3] == ('postbox', 'media'))
        for name in names:
            if in_media and stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                files[str(relative / name)] = {'symlink': os.readlink(name, dir_fd=fd)}
                continue
            digest = hashlib.sha256()
            with regular_file(name, fd) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            files[str(relative / name)] = digest.hexdigest()
    return files


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate manifest key')
    return obj


def verify(root):
    with regular_file(root / MANIFEST) as stream:
        data = stream.read()
    manifest = json.loads(data, object_pairs_hook=unique_keys)
    if not isinstance(manifest, dict) or manifest.get('format') != FORMAT or not isinstance(manifest.get('files'), dict):
        raise ValueError('invalid manifest format')
    expected = manifest['files']
    actual = inventory(root)
    for path in sorted(expected.keys() | actual.keys()):
        if path not in actual or path not in expected or actual[path] != expected[path]:
            reason = 'missing' if path not in actual else 'added' if path not in expected else 'changed'
            raise ValueError(f'{reason}: {path!r}')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('create', 'verify', 'timestamp-request', 'verify-timestamp'):
        cmd = commands.add_parser(command)
        cmd.add_argument('snapshot', type=Path)
        if command == 'verify-timestamp':
            cmd.add_argument('response', type=Path)
            cmd.add_argument('trusted_ca', type=Path)
    args = parser.parse_args()
    root = args.snapshot.absolute()
    if args.command == 'create':
        data = {'format': FORMAT, 'files': inventory(root)}
        with (root / MANIFEST).open('x', encoding='ascii') as out:
            json.dump(data, out, indent=2, sort_keys=True)
            out.write('\n')
        return
    data = verify(root)
    if args.command == 'timestamp-request':
        subprocess.run(['openssl', 'ts', '-query', '-sha256', '-cert', '-digest', hashlib.sha256(data).hexdigest()], check=True)
    elif args.command == 'verify-timestamp':
        subprocess.run(['openssl', 'ts', '-verify', '-digest', hashlib.sha256(data).hexdigest(),
                        '-in', str(args.response), '-CAfile', str(args.trusted_ca)], check=True)
    else:
        print('Snapshot matches manifest (timestamp not checked).')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'Snapshot integrity error: {exc}')
