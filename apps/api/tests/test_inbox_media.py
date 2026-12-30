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
    capture_file(store, objects, media / f"secret-file-{FID}-4_partial", now=2.0, account="acc")
    assert link_pending(store, "acc") == 1
    assert _links(store) == [(b"k1", f"secret-file-{FID}-4_partial", 0)]
    (media / f"secret-file-{FID}-4").write_bytes(b"whole file")
    capture_file(store, objects, media / f"secret-file-{FID}-4", now=3.0, account="acc")
    link_pending(store, "acc")
    assert _links(store) == [(b"k1", f"secret-file-{FID}-4", 1)]


def test_file_before_message_links_later(store, objects, tmp_path):
    f = tmp_path / f"secret-file-{FID}-4.jpg"
    f.write_bytes(b"\xff\xd8jpeg")
    sha = capture_file(store, objects, f, now=1.0, account="acc")
    f.unlink()  # Telegram purges it before the message row is read
    assert (objects / sha).read_bytes() == b"\xff\xd8jpeg"
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=2.0, wal_event_at=None, source="db")
    assert link_pending(store, "acc") == 1


def test_ignored_names_not_captured(store, objects, tmp_path):
    f = tmp_path / "db_sqlite-wal"
    f.write_bytes(b"x")
    assert capture_file(store, objects, f, now=1.0, account="acc") is None


def test_prune_keeps_linked(store, objects, tmp_path):
    a = tmp_path / f"secret-file-{FID}-4"
    a.write_bytes(b"linked")
    b = tmp_path / "secret-file-6000000000000000001-4"
    b.write_bytes(b"orphan")
    sha_a = capture_file(store, objects, a, now=0.0, account="acc")
    sha_b = capture_file(store, objects, b, now=0.0, account="acc")
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    link_pending(store, "acc")
    assert prune_unlinked(store, objects, now=100000.0) == 1
    assert (objects / sha_a).exists() and not (objects / sha_b).exists()
    assert store.execute("SELECT count(*) FROM objects").fetchone()[0] == 1


def test_prune_spares_young_orphans(store, objects, tmp_path):
    b = tmp_path / "secret-file-6000000000000000001-4"
    b.write_bytes(b"orphan")
    capture_file(store, objects, b, now=0.0, account="acc")
    assert prune_unlinked(store, objects, now=3600.0) == 0


def test_backfill_media(store, objects, tmp_path):
    media = tmp_path / "media"
    (media / "sub").mkdir(parents=True)
    (media / f"secret-file-{FID}-4").write_bytes(b"one")
    (media / "sub" / f"telegram-cloud-document-2-{FID + 1}").write_bytes(b"two")
    (media / "random.bin").write_bytes(b"skip")
    assert backfill_media(store, objects, media, now=1.0, account="acc") == 2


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
        capture_file(store, objects, src, now=1.0, account="acc")


def test_vanished_source_is_not_an_error(store, objects, tmp_path):
    assert capture_file(store, objects, tmp_path / f"secret-file-{FID}-4", now=1.0, account="acc") is None


def test_identical_bytes_partial_then_final_is_complete(store, objects, tmp_path):
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    p = tmp_path / f"secret-file-{FID}-4_partial"
    p.write_bytes(b"same bytes")
    capture_file(store, objects, p, now=2.0, account="acc")
    final = tmp_path / f"secret-file-{FID}-4"
    p.rename(final)
    capture_file(store, objects, final, now=3.0, account="acc")
    link_pending(store, "acc")
    assert _links(store) == [(b"k1", f"secret-file-{FID}-4", 1)]


def test_identical_bytes_two_file_ids_both_link(store, objects, tmp_path):
    other = FID + 7
    upsert_rows(store, [_msg(b"k1", FID), _msg(b"k2", other)], seen_at=1.0, wal_event_at=None, source="db")
    for fid in (FID, other):
        f = tmp_path / f"secret-file-{fid}-4"
        f.write_bytes(b"forwarded twice")
        capture_file(store, objects, f, now=2.0, account="acc")
    assert link_pending(store, "acc") == 2


def test_document_preview_not_complete(store, objects, tmp_path):
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    f = tmp_path / f"telegram-cloud-document-size-2-{FID}-m"
    f.write_bytes(b"thumb")
    capture_file(store, objects, f, now=2.0, account="acc")
    link_pending(store, "acc")
    assert _links(store) == [(b"k1", f.name, 0)]


def test_prune_waits_for_concurrent_link(store, objects, tmp_path):
    import threading

    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"old")
    sha = capture_file(store, objects, f, now=0.0, account="acc")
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


def _msg_for(account: str, key: bytes, fid: int) -> InboxRow:
    return InboxRow(account=account, key=key, peer_id=258, peer_name=None, secret=True,
                    direction="incoming", timestamp=1700000000, text="",
                    media_refs=[{"file_id": fid, "dc_id": 4}], raw_value=b"v")


def test_file_from_other_account_never_links(store, objects, tmp_path):
    # Same file_id in two accounts: only the account whose folder held the file links it.
    upsert_rows(store, [_msg_for("A", b"ka", FID), _msg_for("B", b"kb", FID)],
                seen_at=1.0, wal_event_at=None, source="db")
    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"belongs to A")
    capture_file(store, objects, f, now=2.0, account="A")
    assert link_pending(store, "B") == 0
    assert link_pending(store, "A") == 1
    assert store.execute("SELECT account, key FROM links").fetchall() == [("A", b"ka")]


def test_unattributed_file_is_kept_but_never_links(store, objects, tmp_path):
    upsert_rows(store, [_msg(b"k1", FID)], seen_at=1.0, wal_event_at=None, source="db")
    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"from a shared folder")
    sha = capture_file(store, objects, f, now=2.0, account=None)
    assert (objects / sha).read_bytes() == b"from a shared folder"
    assert store.execute("SELECT account FROM observations").fetchall() == [(None,)]
    assert link_pending(store, "acc") == 0
    assert _links(store) == []


def test_empty_account_rejected(store, objects, tmp_path):
    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"x")
    with pytest.raises(ValueError):
        capture_file(store, objects, f, now=1.0, account="")


def test_same_bytes_in_two_accounts_both_link(store, objects, tmp_path):
    # Content dedup stays global: one object, one observation per account.
    upsert_rows(store, [_msg_for("A", b"ka", FID), _msg_for("B", b"kb", FID)],
                seen_at=1.0, wal_event_at=None, source="db")
    for acc in ("A", "B"):
        d = tmp_path / acc
        d.mkdir()
        (d / f"secret-file-{FID}-4").write_bytes(b"forwarded")
        capture_file(store, objects, d / f"secret-file-{FID}-4", now=2.0, account=acc)
    assert store.execute("SELECT count(*) FROM objects").fetchone()[0] == 1
    assert link_pending(store, "A") == 1
    assert link_pending(store, "B") == 1


def test_recapture_does_not_duplicate_unattributed_rows(store, objects, tmp_path):
    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"x")
    capture_file(store, objects, f, now=1.0, account=None)
    capture_file(store, objects, f, now=2.0, account=None)
    assert store.execute("SELECT count(*) FROM observations").fetchone()[0] == 1


def test_concurrent_captures_of_same_name_do_not_share_temp(store, objects, tmp_path):
    # Two folders hold different files under one name; thread B rewrites its
    # temp file after A finished copying but before A publishes.
    import hashlib
    import threading
    from tool import inbox_media

    name = f"secret-file-{FID}-4"
    src_a, src_b = tmp_path / "a" / name, tmp_path / "b" / name
    src_a.parent.mkdir()
    src_b.parent.mkdir()
    src_a.write_bytes(b"A" * 4096)
    src_b.write_bytes(b"B" * 16)
    a_copied, b_copied = threading.Event(), threading.Event()
    real = inbox_media._copy_hashing

    def ordered(src, tmp):
        if src == src_a:
            got = real(src, tmp)
            a_copied.set()
            b_copied.wait(5)
            return got
        a_copied.wait(5)
        got = real(src, tmp)
        b_copied.set()
        return got

    inbox_media._copy_hashing = ordered
    results, errors = {}, []

    def run(src, key):
        own = open_store(tmp_path / "inbox.sqlite")
        try:
            results[key] = capture_file(own, objects, src, now=1.0, account="acc")
        except BaseException as exc:
            errors.append(exc)
        finally:
            own.close()
    try:
        threads = [threading.Thread(target=run, args=(s, k)) for s, k in ((src_a, "a"), (src_b, "b"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    finally:
        inbox_media._copy_hashing = real
    assert errors == []
    for key, data in (("a", b"A" * 4096), ("b", b"B" * 16)):
        sha = results[key]
        assert sha == hashlib.sha256(data).hexdigest()
        assert hashlib.sha256((objects / sha).read_bytes()).hexdigest() == sha


def test_capture_during_prune_keeps_republished_bytes(store, objects, tmp_path, monkeypatch):
    # Prune has committed deleting a stale object but not removed its file yet;
    # a capture of the same bytes starts now. It must wait, then republish.
    import threading
    from contextlib import contextmanager
    from tool import inbox_media

    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"seen again")
    sha = capture_file(store, objects, f, now=0.0, account="acc")
    real = inbox_media.immediate
    result, errors, threads = {}, [], []

    def capture_again():
        own = open_store(tmp_path / "inbox.sqlite")
        try:
            result["sha"] = capture_file(own, objects, f, now=100000.0, account="acc")
        except BaseException as exc:
            errors.append(exc)
        finally:
            own.close()

    @contextmanager
    def hooked(db):
        with real(db):
            yield db
        if db is store and not threads:
            t = threading.Thread(target=capture_again)
            threads.append(t)
            t.start()
            t.join(0.3)  # give an unserialized capture time to finish first

    monkeypatch.setattr(inbox_media, "immediate", hooked)
    assert prune_unlinked(store, objects, now=100000.0) == 1
    threads[0].join(5)
    monkeypatch.undo()
    assert errors == [] and result["sha"] == sha
    assert store.execute("SELECT count(*) FROM objects WHERE sha256=?", (sha,)).fetchone()[0] == 1
    assert (objects / sha).read_bytes() == b"seen again"


def test_recaptured_old_object_is_not_pruned(store, objects, tmp_path):
    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"old but seen again")
    sha = capture_file(store, objects, f, now=0.0, account="acc")
    capture_file(store, objects, f, now=99000.0, account="acc")
    assert prune_unlinked(store, objects, now=100000.0) == 0
    assert (objects / sha).exists()


def test_failed_prune_commit_removes_no_files(store, objects, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from tool import inbox_media

    f = tmp_path / f"secret-file-{FID}-4"
    f.write_bytes(b"keep on failure")
    sha = capture_file(store, objects, f, now=0.0, account="acc")
    real = inbox_media.immediate

    @contextmanager
    def failing(db):
        with real(db):
            yield db
            raise RuntimeError("commit failed")

    monkeypatch.setattr(inbox_media, "immediate", failing)
    with pytest.raises(RuntimeError):
        prune_unlinked(store, objects, now=100000.0)
    monkeypatch.undo()
    assert (objects / sha).read_bytes() == b"keep on failure"
    assert store.execute("SELECT count(*) FROM objects").fetchone()[0] == 1
    assert [p.name for p in objects.iterdir()] == [sha]


@pytest.mark.parametrize("bad", ["../victim", "ABS", "AB" * 32, "ab" * 31, "ab" * 32 + "\n"])
def test_prune_rejects_invalid_hash_before_touching_files(store, objects, tmp_path, bad):
    # Hashes come from the archive, which may be supplied: a row naming a path
    # outside objects/ or a malformed hash must stop prune before any unlink.
    from tg_core.inbox_store import InboxStoreError

    victim = tmp_path / "victim"
    victim.write_bytes(b"not ours")
    if bad == "ABS":
        bad = str(victim)
    (objects / ("AB" * 32)).write_bytes(b"uppercase name")
    good = tmp_path / f"secret-file-{FID}-4"
    good.write_bytes(b"valid stale object")
    good_sha = capture_file(store, objects, good, now=0.0, account="acc")
    with store:
        store.execute("INSERT INTO objects(sha256,size,first_seen_at) VALUES (?,?,?)", (bad, 1, 0.0))
    with pytest.raises(InboxStoreError, match="invalid object hashes"):
        prune_unlinked(store, objects, now=100000.0)
    assert victim.read_bytes() == b"not ours"
    assert (objects / ("AB" * 32)).read_bytes() == b"uppercase name"
    assert (objects / good_sha).read_bytes() == b"valid stale object"
    assert store.execute("SELECT count(*) FROM objects").fetchone()[0] == 2  # rolled back


def test_leftover_temp_files_are_reported_not_deleted(objects):
    from tool.inbox_media import leftover_temp_files

    (objects / ("ab" * 32)).write_bytes(b"object")
    (objects / ".tmp-xyz").write_bytes(b"maybe the only copy")
    assert [p.name for p in leftover_temp_files(objects)] == [".tmp-xyz"]
    assert (objects / ".tmp-xyz").read_bytes() == b"maybe the only copy"
