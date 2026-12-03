"""Query loaded users data."""

from __future__ import annotations

from api.chats_logic import compute_chats
from api.models import Membership, User, UsersPage
from api.peer import peer_type
from api.state import AppState

# Conversation types whose peer is a single person.
_DIRECT_TYPES = {"user", "bot", "secret"}
# Searchable label per membership type, matching the UI wording.
_MEMBERSHIP_LABELS = {"user": "direct chat", "bot": "bot chat", "secret": "secret chat"}


def _memberships_by_user(state: AppState) -> tuple[dict[str, list[Membership]], dict[str, list[Membership]]]:
    """Index direct conversations by peer id and by username."""
    by_id: dict[str, list[Membership]] = {}
    by_username: dict[str, list[Membership]] = {}
    for chat in compute_chats(state):
        if chat["type"] not in _DIRECT_TYPES:
            continue
        membership = Membership(
            chat_id=chat["id"],
            name=chat["name"],
            type=chat["type"],
            message_count=chat.get("message_count", 0),
        )
        for pid in chat["all_peer_ids"]:
            by_id.setdefault(pid, []).append(membership)
        if chat.get("username"):
            by_username.setdefault(chat["username"].lower(), []).append(membership)
    return by_id, by_username


def _collect_users(state: AppState) -> list[User]:
    by_id, by_username = _memberships_by_user(state)
    users: list[User] = []
    seen_ids: set = set()

    for db_name, db_data in state.databases.items():
        for peer in db_data.get("peers", []):
            pid = peer.get("id")
            if pid in seen_ids:
                continue
            # Groups and channels carry their title in first_name; they are not people.
            if isinstance(pid, int) and peer_type(pid) in ("group", "channel"):
                continue
            first_name = peer.get("first_name", "")
            if not first_name:
                continue
            name = first_name
            if peer.get("last_name"):
                name = f"{name} {peer['last_name']}"
            if not any(c.isalnum() for c in name):
                continue
            seen_ids.add(pid)

            username = peer.get("username", "") or ""
            memberships: dict[str, Membership] = {}
            for m in by_id.get(str(pid), []):
                memberships[m.chat_id] = m
            if username:
                for m in by_username.get(username.lower(), []):
                    memberships.setdefault(m.chat_id, m)

            users.append(
                User(
                    id=pid,
                    name=name,
                    username=username,
                    phone=peer.get("phone", "") or "",
                    database=db_name,
                    is_bot=bool(peer.get("is_bot")),
                    memberships=sorted(memberships.values(), key=lambda m: -m.message_count),
                )
            )
    return users


def list_users(
    state: AppState, *, search: str, page: int, per_page: int, conversation: str = ""
) -> UsersPage:
    needle = search.lower().lstrip("@")
    wanted = {c for c in conversation.split(",") if c}
    users: list[User] = []

    for user in _collect_users(state):
        if wanted and not any(m.chat_id in wanted for m in user.memberships):
            continue
        if needle:
            haystack = " ".join(
                [
                    user.name,
                    user.username,
                    user.phone,
                    *(f"{m.name} {_MEMBERSHIP_LABELS.get(m.type, m.type)}" for m in user.memberships),
                ]
            ).lower()
            if needle not in haystack:
                continue
        users.append(user)

    users.sort(key=lambda u: u.name.lower())

    total = len(users)
    start = (page - 1) * per_page
    end = start + per_page
    return UsersPage(
        users=users[start:end],
        total=total,
        page=page,
        per_page=per_page,
        total_pages=(total + per_page - 1) // per_page if per_page else 1,
    )


def get_user(state: AppState, user_id: str) -> User | None:
    for user in _collect_users(state):
        if str(user.id) == user_id:
            return user
    return None
