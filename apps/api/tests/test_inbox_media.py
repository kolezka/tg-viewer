"""Attachment capture and linking for the DM inbox."""
from __future__ import annotations

import pytest

from tg_core.inbox_store import InboxRow, open_store, upsert_rows
from tool.inbox_media import backfill_media, capture_file, file_id_from_name, link_pending, prune_unlinked

FID = 5809961205153930870


@pytest.fixture
def store(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    yield db
    db.close()


@pytest.fixture
def objects(tmp_path):
    d = tmp_path / "objects"
    d.mkdir()
    return d


def _msg(key: bytes, fid: int) -> InboxRow:
    return InboxRow(account="acc", key=key, peer_id=258, peer_name=None, secret=True,
                    direction="incoming", timestamp=1700000000, text="",
                    media_refs=[{"file_id": fid, "dc_id": 4}], raw_value=b"v")


def _links(store):
    return store.execute("SELECT key, name, complete FROM links").fetchall()


@pytest.mark.parametrize("name,expected", [
    (f"secret-file-{FID}-4", FID),
    (f"secret-file-{FID}-4.mp4", FID),
    (f"secret-file-{FID}-4_partial", FID),
    (f"telegram-cloud-photo-size-2-{FID}-y", FID),
    (f"telegram-cloud-document-2-{FID}", FID),
    (f"telegram-cloud-document-size-2-{FID}-m", FID),
    ("local-file--123", -123),
    ("network-stats", None),
])
def test_file_id_from_name(name, expected):
    assert file_id_from_name(name) == expected


def test_partial_labelled_then_complete_wins(store, objects, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    (media / f"secret-file-{FID}-4_partial").write_bytes(b"half")
    capture_file(store, objects, media / f"secret-file-{FID}-4_partial", now=2.0)
    assert link_pending(store, "acc") == 1
    assert _links(store) == [(b"k1", f"secret-file-{FID}-4_partial", 0)]
    (media / f"secret-file-{FID}-4").write_bytes(b"whole file")
    capture_file(store, objects, media / f"secret-file-{FID}-4", now=3.0)
    link_pending(store, "acc")
    assert _links(store) == [(b"k1", f"secret-file-{FID}-4", 1)]


def test_file_before_message_links_later(store, objects, tmp_path):
    f = tmp_path / f"secret-file-{FID}-4.jpg"
    f.write_bytes(b"\xff\xd8jpeg")
    sha = capture_file(store, objects, f, now=1.0)
    f.unlink()  # Telegram purges it before the message row is read
    assert (objects / sha).read_bytes() == b"\xff\xd8jpeg"
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=2.0, wal_event_at=None, source="db")
    assert link_pending(store, "acc") == 1


def test_ignored_names_not_captured(store, objects, tmp_path):
    f = tmp_path / "db_sqlite-wal"
    f.write_bytes(b"x")
    assert capture_file(store, objects, f, now=1.0) is None


def test_prune_keeps_linked(store, objects, tmp_path):
    a = tmp_path / f"secret-file-{FID}-4"
    a.write_bytes(b"linked")
    b = tmp_path / "secret-file-6000000000000000001-4"
    b.write_bytes(b"orphan")
    sha_a = capture_file(store, objects, a, now=0.0)
    sha_b = capture_file(store, objects, b, now=0.0)
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    link_pending(store, "acc")
    assert prune_unlinked(store, objects, now=100000.0) == 1
    assert (objects / sha_a).exists() and not (objects / sha_b).exists()
    assert store.execute("SELECT count(*) FROM objects").fetchone()[0] == 1


def test_prune_spares_young_orphans(store, objects, tmp_path):
    b = tmp_path / "secret-file-6000000000000000001-4"
    b.write_bytes(b"orphan")
    capture_file(store, objects, b, now=0.0)
    assert prune_unlinked(store, objects, now=3600.0) == 0


def test_backfill_media(store, objects, tmp_path):
    media = tmp_path / "media"
    (media / "sub").mkdir(parents=True)
    (media / f"secret-file-{FID}-4").write_bytes(b"one")
    (media / "sub" / f"telegram-cloud-document-2-{FID + 1}").write_bytes(b"two")
    (media / "random.bin").write_bytes(b"skip")
    assert backfill_media(store, objects, media, now=1.0) == 2


def test_destination_failure_raises(store, objects, tmp_path, monkeypatch):
    import errno
    import builtins
    from tool import inbox_media

    src = tmp_path / f"secret-file-{FID}-4"
    src.write_bytes(b"data")
    real_open = builtins.open

    class Full:
        def __init__(self, f):
            self.f = f
        def write(self, b):
            raise OSError(errno.ENOSPC, "No space left on device")
        def __getattr__(self, name):
            return getattr(self.f, name)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            self.f.close()

    def fake_open(path, mode="r", *a, **kw):
        f = real_open(path, mode, *a, **kw)
        return Full(f) if "w" in mode and str(objects) in str(path) else f

    monkeypatch.setattr(inbox_media, "open", fake_open, raising=False)
    with pytest.raises(OSError):
        capture_file(store, objects, src, now=1.0)


def test_vanished_source_is_not_an_error(store, objects, tmp_path):
    assert capture_file(store, objects, tmp_path / f"secret-file-{FID}-4", now=1.0) is None


def test_identical_bytes_partial_then_final_is_complete(store, objects, tmp_path):
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    p = tmp_path / f"secret-file-{FID}-4_partial"
    p.write_bytes(b"same bytes")
    capture_file(store, objects, p, now=2.0)
    final = tmp_path / f"secret-file-{FID}-4"
    p.rename(final)
    capture_file(store, objects, final, now=3.0)
    link_pending(store, "acc")
    assert _links(store) == [(b"k1", f"secret-file-{FID}-4", 1)]


def test_identical_bytes_two_file_ids_both_link(store, objects, tmp_path):
    other = FID + 7
    upsert_rows(store, [_msg(b"k1", FID), _msg(b"k2", other)], seen_at=1.0, wal_event_at=None, source="db")
    for fid in (FID, other):
        f = tmp_path / f"secret-file-{fid}-4"
        f.write_bytes(b"forwarded twice")
        capture_file(store, objects, f, now=2.0)
    assert link_pending(store, "acc") == 2


def test_document_preview_not_complete(store, objects, tmp_path):
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    f = tmp_path / f"telegram-cloud-document-size-2-{FID}-m"
    f.write_bytes(b"thumb")
    capture_file(store, objects, f, now=2.0)
    link_pending(store, "acc")
    assert _links(store) == [(b"k1", f.name, 0)]


def test_prune_waits_for_concurrent_link(store, objects, tmp_path):
    import threading

    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"old")
    sha = capture_file(store, objects, f, now=0.0)
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    linker = open_store(tmp_path / "inbox.sqlite")
    linker.isolation_level = None
    linker.execute("BEGIN IMMEDIATE")
    linker.execute("INSERT INTO links(account,key,file_id,sha256,name,complete) VALUES (?,?,?,?,?,?)",
                   ("acc", b"k1", FID, sha, f.name, 1))
    result = {}
    def prune_in_thread():
        own = open_store(tmp_path / "inbox.sqlite")  # sqlite connections are per thread
        try:
            result["n"] = prune_unlinked(own, objects, now=100000.0)
        finally:
            own.close()

    t = threading.Thread(target=prune_in_thread)
    t.start()
    t.join(0.3)
    linker.execute("COMMIT")
    t.join(5)
    assert result["n"] == 0
    assert (objects / sha).exists()
    linker.close()
