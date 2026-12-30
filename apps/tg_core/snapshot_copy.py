"""Isolate SQLite recovery and checkpoints from hardlinked snapshot files."""
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory


@contextmanager
def database_copy(source: Path):
    with TemporaryDirectory(prefix='tg-postbox-') as directory:
        target = Path(directory) / source.name
        copyfile(source, target)
        for suffix in ('-wal', '-shm', '-journal'):
            sidecar = source.with_name(source.name + suffix)
            if sidecar.exists():
                copyfile(sidecar, target.with_name(sidecar.name))
        yield target
