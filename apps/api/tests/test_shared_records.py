"""Parsed records retain their on-disk shape; API-only defaults stay in responses."""

import json

import pytest

from api.loader import load_telegram_data
from api.services.messages import list_messages
from tg_core.models import MediaItem, Message, StorageEntry


@pytest.mark.parametrize(
    ("filename", "record"),
    [
        ("messages.json", Message),
        ("media_catalog.json", MediaItem),
        ("storage_catalog.json", StorageEntry),
    ],
)
def test_fixture_records_round_trip_without_adding_defaults(
    mini_data_dir, filename, record
):
    rows = json.loads((mini_data_dir / "account-1000000001" / filename).read_text())
    assert rows
    for row in rows:
        assert record.model_validate(row).model_dump(exclude_unset=True) == row


def test_query_messages_without_http(mini_data_dir):
    state = load_telegram_data(mini_data_dir)
    page = list_messages(
        state,
        database="",
        peer_id="",
        search="deleted message to bob",
        page=1,
        per_page=5,
    )
    assert page.total == 1
    assert isinstance(page.messages[0], Message)
    assert page.messages[0].text == "deleted message to bob"
