"""Delete "New work session" chat sessions older than N days from a Cigno account.

There are two flavors of these, both returned by GET /api/menu:
  - project-scoped: private_session nodes nested under a project's deliverable
    in the "My organization's resources" tree (data.rootItems).
  - standalone: private_session items with parentId null, listed separately
    under "My private work" in the sidebar (data.privateSessionItems).

Usage:
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_old_work_sessions.py --dry-run
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_old_work_sessions.py --days 2 --yes   # --days 0 = everything

Uses the authenticated test user from .env.<ENV> (see utils/config.py). Deletion
is via DELETE /api/private-work-sessions with a {"chatId": <metadata.chat_id>}
body — the same call the sidebar's "Session actions" > "Delete session" menu
makes, found by watching the network request that action fires (an earlier
guess based on the app's DELETE /api/menu route turned out to be a server-side
no-op, and DELETE /api/chat/custom/<id> 502s for these, so this was verified
live rather than trusted from source alone).

private_session items don't carry their own created-at field, so age is
derived from metadata.chat_id (format ccs_<epoch_ms>_<random>), falling back to
the creation time (in seconds) embedded in the Mongo ObjectId itself. A session with
no chat_id can't be deleted by this route, so it's listed but left alone.
"""

import sys
from datetime import UTC, datetime

from utils.cigno_api import CignoApi
from utils.cleanup import CleanupItem, run_cleanup

_skipped: list[str] = []


def _session_created_at(session_id: str, chat_id: str | None) -> datetime | None:
    if chat_id and chat_id.startswith("ccs_"):
        try:
            return datetime.fromtimestamp(int(chat_id.split("_")[1]) / 1000, tz=UTC)
        except (IndexError, ValueError):
            pass
    try:
        return datetime.fromtimestamp(int(session_id[:8], 16), tz=UTC)
    except ValueError:
        return None  # not an ObjectId — age unknown


def fetch(api: CignoApi) -> list[CleanupItem]:
    data = api.menu()
    items: list[CleanupItem] = []

    def walk(node: dict, client_title: str | None, project_title: str | None) -> None:
        node_type = node.get("type")
        if node_type == "client":
            client_title = node.get("title")
        elif node_type in ("project", "deliverable"):
            # An orphan deliverable (no client/project) shows up as a top-level
            # entry under "My private work" too — only its private_session
            # children are deletable "work sessions", not the deliverable itself.
            project_title = node.get("title") or node.get("name") or project_title
        elif node_type == "private_session":
            chat_id = (node.get("metadata") or {}).get("chat_id")
            title = node.get("title") or "(untitled)"
            location = f"{client_title} / {project_title}" if client_title else project_title
            created_at = _session_created_at(node["_id"], chat_id)
            if not chat_id or created_at is None:
                _skipped.append(
                    f"{location}  {title!r}  id={node['_id']} — {'no chat_id' if not chat_id else 'unknown age'}"
                )
                return
            items.append(
                CleanupItem(
                    id=chat_id,
                    created_at=created_at,
                    listing=f"{created_at.isoformat()}  {location}  {title!r}  chat_id={chat_id}",
                    short=str(location),
                    raw=node,
                )
            )
            return
        for child in node.get("children") or []:
            walk(child, client_title, project_title)

    for item in data["rootItems"]:
        walk(item, None, None)
    for item in data.get("privateSessionItems") or []:
        walk(item, None, "(My private work)")
    return items


def delete(api: CignoApi, item: CleanupItem) -> None:
    api.delete("/api/private-work-sessions", body={"chatId": item.id})


if __name__ == "__main__":
    sys.exit(
        run_cleanup(description=__doc__, noun="work session", fetch=fetch, delete=delete, skipped=lambda: _skipped)
    )
