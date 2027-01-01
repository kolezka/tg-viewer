"""/api/messages pages: same results as a full scan, cost bounded by page size
(synthetic data only)."""
from __future__ import annotations

import random

import pytest
from fastapi import HTTPException

from api.services import messages as svc
from api.state import AppState


def _archive(seed: int = 3) -> dict:
    rng = random.Random(seed)
    dbs = {}
    for a, db in enumerate(("account-1", "account-2")):
        msgs = [
            {
                "peer_id": rng.choice([11, 12, 13, (2 << 32) | 13]),
                # Repeated timestamps exercise the stable tie order.
                "text": rng.choice(["hello", "station", "plan", ""]) + f" {i % 7}",
                "timestamp": 1_700_000_000 + rng.randrange(400) * 60 + a,
                "outgoing": rng.random() < 0.5,
            }
            for i in range(300)
        ]
        fts = [
            {"peer_ref": rng.choice(["p11", "p13", "", "pp12"]), "text": f"recovered {i}", "fts_id": i + 1, "msg_ref": "r"}
            for i in range(40)
        ]
        dbs[db] = {"messages": msgs, "messages_fts": fts, "media_catalog": []}
    return {"databases": dbs}


def _reference(index: svc.MessageIndex, *, database, peer_id, since, until, search, order):
    """The pre-optimisation semantics: filter every row, then reverse for desc."""
    peers = {p for p in peer_id.split(",") if p}
    out = []
    for e in index.entries:
        if database and e.account != database:
            continue
        if peers and e.peer not in peers:
            continue
        if (since is not None or until is not None) and (
            not e.ts or (since is not None and e.ts < since) or (until is not None and e.ts > until)
        ):
            continue
        if search and search.lower() not in e.searchable:
            continue
        out.append(e)
    if order == "desc":
        out.reverse()
    totals: dict[str, int] = {}
    for e in out:
        k = str(e.row.get("peer_id", ""))
        totals[k] = totals.get(k, 0) + 1
    return out, totals


def test_windows_match_full_scan_reference():
    state = AppState(telegram_data=_archive())
    index = svc._index(state)
    rng = random.Random(11)
    lo_ts = 1_700_000_000
    for _ in range(400):
        q = dict(
            database=rng.choice(["", "", "account-1", "account-2", "account-9"]),
            peer_id=rng.choice(["", "", "11", "13", "11,13", str((2 << 32) | 13), "12", "p12", "99"]),
            since=rng.choice([None, None, lo_ts + rng.randrange(400) * 60]),
            until=rng.choice([None, None, lo_ts + rng.randrange(400) * 60 + 1]),
            search=rng.choice(["", "", "", "station", "recovered", "o 3"]),
            order=rng.choice(["asc", "desc"]),
        )
        ref, ref_totals = _reference(index, **q)
        per_page = rng.choice([1, 7, 50, 1000])
        offset = rng.choice([None, 0, rng.randrange(len(ref) + 5)])
        page = svc.list_messages(state, page=rng.randrange(1, 4), per_page=per_page, offset=offset, **q)
        start = page.offset
        assert page.total == len(ref), q
        assert page.peer_totals == ref_totals, q
        assert [m.key for m in page.messages] == [e.key for e in ref[start : start + per_page]], q
        if ref:
            target = rng.choice(ref)
            anchored = svc.list_messages(state, page=1, per_page=per_page, anchor=target.key, **q)
            assert anchored.anchor_offset == ref.index(target), q


class _Touches(list):
    """List that counts how many elements a query reads from it."""

    counter = [0]

    def __getitem__(self, i):
        res = super().__getitem__(i)
        type(self).counter[0] += len(res) if isinstance(i, slice) else 1
        return res

    def __iter__(self):
        type(self).counter[0] += len(self)
        return super().__iter__()


def test_page_reads_scale_with_page_not_archive():
    n = 20_000
    msgs = [{"peer_id": 100 + i % 50, "text": f"m{i}", "timestamp": 1_700_000_000 + i, "outgoing": False} for i in range(n)]
    state = AppState(telegram_data={"databases": {"account-1": {"messages": msgs, "media_catalog": []}}})
    index = svc._index(state)
    anchor = index.entries[n // 2].key
    index.entries = _Touches(index.entries)
    index.by_account = {k: _Touches(v) for k, v in index.by_account.items()}
    for g in index.groups:
        g.entries = _Touches(g.entries)
    queries = [
        dict(),
        dict(offset=n // 2),
        dict(order="asc"),
        dict(peer_id="117"),
        dict(peer_id="117,140", order="asc", offset=150),
        dict(database="account-1", since=1_700_000_000 + 5_000, until=1_700_000_000 + 9_000),
        dict(anchor=anchor),
    ]
    for q in queries:
        _Touches.counter[0] = 0
        page = svc.list_messages(state, **{"page": 1, "per_page": 50, "database": "", "search": "", "peer_id": "", **q})
        assert len(page.messages) == 50
        # 50 rows plus binary searches; a full scan would read 20k.
        assert _Touches.counter[0] < 2_000, (q, _Touches.counter[0])


def test_anchor_outside_filter_is_404():
    state = AppState(telegram_data=_archive())
    index = svc._index(state)
    other = next(e for e in index.entries if e.peer == "12")
    with pytest.raises(HTTPException) as err:
        svc.list_messages(state, page=1, per_page=10, database="", search="", peer_id="11", anchor=other.key)
    assert err.value.status_code == 404
