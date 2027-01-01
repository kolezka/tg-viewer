"""Query loaded media data."""

from __future__ import annotations

from api.models import MediaItem, MediaPage
from api.state import AppState

# Types that live in the same media directory but would drown the gallery.
# Both stay reachable through their own type filter.
#   avatar  — peer profile pictures, not conversation media (7:1 vs photos)
#   deleted — tombstones for purged media; they have no bytes to display, so
#             showing them by default would be a wall of placeholders
HIDDEN_UNLESS_REQUESTED = {"avatar", "deleted"}


def _in_scope(entry: dict, peer_ids: set[str], since: int | None, until: int | None) -> bool:
    """Conversation and date filters, both read from the linked message."""
    if not peer_ids and since is None and until is None:
        return True
    linked = entry.get("linked_message") or {}
    if peer_ids and str(linked.get("peer_id", "")) not in peer_ids:
        return False
    if since is not None or until is not None:
        ts = linked.get("timestamp")
        if not isinstance(ts, (int, float)):
            return False
        if (since is not None and ts < since) or (until is not None and ts > until):
            return False
    return True


def list_media(
    state: AppState,
    *,
    search: str,
    type: str,
    account: str,
    page: int,
    per_page: int,
    peer_ids: set[str] | None = None,
    since: int | None = None,
    until: int | None = None,
) -> MediaPage:
    needle = search.lower()
    peer_ids = peer_ids or set()

    items: list[dict] = []
    for db_name, db_data in state.databases.items():
        if account and db_name != account:
            continue
        for entry in db_data.get("media_catalog", []):
            if not _in_scope(entry, peer_ids, since, until):
                continue
            if type:
                if entry.get("media_type") != type:
                    continue
            elif entry.get("media_type") in HIDDEN_UNLESS_REQUESTED:
                continue
            if needle:
                hay_parts = [
                    entry.get("filename", ""),
                    entry.get("mime_type", ""),
                    entry.get("media_type", ""),
                ]
                linked = entry.get("linked_message") or {}
                hay_parts.append(linked.get("peer_name") or "")
                if needle not in " ".join(hay_parts).lower():
                    continue
            items.append({**entry, "account": db_name})

    def _sort_key(e: dict) -> int:
        linked = e.get("linked_message") or {}
        return -(linked.get("timestamp") or 0)

    items.sort(key=_sort_key)

    # "all" must match what the unfiltered gallery actually shows, so the
    # hidden types are counted under their own key but excluded from the total.
    # Conversation and date scope apply to the counts; search and type do not.
    counts: dict[str, int] = {"all": 0}
    for db_name, db_data in state.databases.items():
        if account and db_name != account:
            continue
        for entry in db_data.get("media_catalog", []):
            if not _in_scope(entry, peer_ids, since, until):
                continue
            mt = entry.get("media_type") or "document"
            if mt not in HIDDEN_UNLESS_REQUESTED:
                counts["all"] += 1
            counts[mt] = counts.get(mt, 0) + 1

    total = len(items)
    start = (page - 1) * per_page
    end = start + per_page

    return MediaPage(
        media=[MediaItem(**i) for i in items[start:end]],
        total=total,
        page=page,
        per_page=per_page,
        total_pages=(total + per_page - 1) // per_page if per_page else 1,
        counts=counts,
    )
