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
    return store.execute(
        "SELECT l.key, o.name, o.complete FROM links l JOIN objects o USING(sha256)").fetchall()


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
