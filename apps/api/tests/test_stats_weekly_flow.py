"""Weekly sent/received series on /api/stats, on synthetic rows only."""

from __future__ import annotations

from datetime import datetime, timezone

from api.services.stats import get_stats, weekly_flow
from api.state import AppState


def _ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp())


# 2026-01-01 is a Thursday, so 2025-12-29 (Mon) .. 2026-01-04 (Sun) is ISO week 2026-W01.
# 2025-12-28 (Sun) is the last day of 2025-W52.
ROWS = [
    {"peer_id": 1, "text": "a", "timestamp": _ts("2025-12-28T23:59:59"), "outgoing": True},
    {"peer_id": 1, "text": "b", "timestamp": _ts("2025-12-29T00:00:00"), "outgoing": False},
    {"peer_id": 1, "text": "c", "timestamp": _ts("2025-12-31T12:00:00"), "outgoing": True},
    {"peer_id": 1, "text": "d", "timestamp": _ts("2026-01-04T23:59:59"), "outgoing": False},
    {"peer_id": 1, "text": "e", "timestamp": _ts("2026-01-05T00:00:00"), "outgoing": False},
    # Dated, direction missing or not a boolean.
    {"peer_id": 1, "text": "f", "timestamp": _ts("2026-01-02T08:00:00")},
    {"peer_id": 1, "text": "g", "timestamp": _ts("2026-01-02T09:00:00"), "outgoing": None},
    {"peer_id": 1, "text": "h", "timestamp": _ts("2026-01-02T10:00:00"), "outgoing": 1},
    # Undated: missing, zero, string, bool.
    {"peer_id": 1, "text": "i", "outgoing": True},
    {"peer_id": 1, "text": "j", "timestamp": 0, "outgoing": False},
    {"peer_id": 1, "text": "k", "timestamp": "2026-01-02T00:00:00+00:00", "outgoing": False},
    {"peer_id": 1, "text": "l", "timestamp": True},
]


def _weeks(flow):
    return {w.week: (w.start, w.sent, w.received, w.unknown_direction) for w in flow.weeks}


def test_iso_week_boundary_across_year_change():
    flow = weekly_flow(ROWS)
    assert flow.timezone == "UTC"
    assert [w.week for w in flow.weeks] == ["2025-W52", "2026-W01", "2026-W02"]
    weeks = _weeks(flow)
    # Sunday 23:59:59 stays in the old week; Monday 00:00:00 opens the new one.
    assert weeks["2025-W52"] == ("2025-12-22", 1, 0, 0)
    # Dec 29..31 of 2025 belong to ISO year 2026, not to a "2025" week.
    assert weeks["2026-W01"] == ("2025-12-29", 1, 2, 3)
    assert weeks["2026-W02"] == ("2026-01-05", 0, 1, 0)


def test_outgoing_vs_incoming_are_separate():
    flow = weekly_flow(
        [
            {"timestamp": _ts("2026-03-02T10:00:00"), "outgoing": True},
            {"timestamp": _ts("2026-03-03T10:00:00"), "outgoing": True},
            {"timestamp": _ts("2026-03-04T10:00:00"), "outgoing": False},
        ]
    )
    assert _weeks(flow) == {"2026-W10": ("2026-03-02", 2, 1, 0)}


def test_missing_date_and_direction_counted_separately():
    flow = weekly_flow(ROWS)
    assert (flow.undated_sent, flow.undated_received, flow.undated_unknown_direction) == (1, 2, 1)
    assert flow.undated_total == 4
    dated = sum(w.sent + w.received + w.unknown_direction for w in flow.weeks)
    assert dated + flow.undated_total == len(ROWS)


def test_empty_archive():
    flow = weekly_flow([])
    assert flow.weeks == []
    assert flow.undated_total == 0

    stats = get_stats(AppState(telegram_data={"databases": {}}))
    assert stats.total_messages == 0
    assert stats.total_people == 0
    assert stats.total_media == 0
    assert stats.weekly_flow.weeks == []
    assert stats.weekly_flow.undated_total == 0


def test_stats_aggregates_every_account_and_counts_people_and_media():
    state = AppState(
        telegram_data={
            "databases": {
                "account-1": {
                    "messages": ROWS[:3],
                    "peers": [{"id": 10, "first_name": "Ada"}, {"id": 11, "first_name": "Bo"}],
                    "media_catalog": [
                        {"filename": "p.jpg", "media_type": "photo"},
                        {"filename": "a.jpg", "media_type": "avatar"},
                        {"filename": "x", "media_type": "deleted"},
                        {"filename": "d.bin"},
                    ],
                },
                "account-2": {"messages": ROWS[3:5], "peers": [{"id": 10, "first_name": "Ada"}]},
            }
        }
    )
    stats = get_stats(state)
    assert stats.total_messages == 5
    assert stats.total_people == 2  # peer 10 appears in both accounts once
    assert stats.total_media == 2  # avatar and tombstone excluded, untyped counts as document
    assert _weeks(stats.weekly_flow) == {
        "2025-W52": ("2025-12-22", 1, 0, 0),
        "2026-W01": ("2025-12-29", 1, 2, 0),
        "2026-W02": ("2026-01-05", 0, 1, 0),
    }


def test_stats_endpoint_exposes_weekly_flow(fastapi_client):
    data = fastapi_client.get("/api/stats").json()
    # mini-parsed: three rows dated 2023-11-14 UTC (ISO 2023-W46), two outgoing, one incoming.
    assert data["weekly_flow"]["weeks"] == [
        {"week": "2023-W46", "start": "2023-11-13", "sent": 2, "received": 1, "unknown_direction": 0}
    ]
    assert data["weekly_flow"]["undated_total"] == 0
