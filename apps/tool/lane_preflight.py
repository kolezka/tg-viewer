"""Report directory accessibility, not Telegram client compatibility."""
import argparse
import errno
import os
from pathlib import Path


LANES = ('appstore', 'stable')
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _status(error: OSError) -> str:
    if error.errno == errno.ENOENT:
        return 'missing'
    if error.errno in (errno.EACCES, errno.EPERM):
        return 'denied'
    if error.errno in (errno.ENOTDIR, errno.ELOOP):
        return 'not-directory'
    return 'unreadable'


def inspect_lanes(container: Path) -> dict[str, str]:
    try:
        root = os.open(container, _DIRECTORY)
    except OSError as error:
        return dict.fromkeys(LANES, _status(error))
    try:
        result = {}
        for lane in LANES:
            try:
                fd = os.open(lane, _DIRECTORY, dir_fd=root)
                try:
                    # Opening '.' verifies search permission without enumerating children.
                    os.close(os.open('.', _DIRECTORY, dir_fd=fd))
                finally:
                    os.close(fd)
            except OSError as error:
                result[lane] = _status(error)
            else:
                result[lane] = 'accessible'
        return result
    finally:
        os.close(root)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('container', type=Path, help='explicit container root (parent of appstore and stable)')
    statuses = inspect_lanes(parser.parse_args().container)
    for lane, status in statuses.items():
        print(f'{lane}: {status}')
    return 0 if 'accessible' in statuses.values() and all(s in ('accessible', 'missing') for s in statuses.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
