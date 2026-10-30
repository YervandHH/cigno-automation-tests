"""Delete chat sessions older than N days from a Cigno account.

Usage:
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_old_chats.py --dry-run
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_old_chats.py --days 2 --yes   # --days 0 = everything

Uses the authenticated test user from .env.<ENV> (see utils/config.py). Deletion
is via DELETE /api/chat/custom/<chatId>, the same call the chat UI's delete
action makes (route confirmed by reading the app's own bundled JS and verified
against a disposable test chat before writing this script).
"""

import sys
from urllib.parse import quote

from utils.cigno_api import CignoApi
from utils.cleanup import CleanupItem, parse_iso, run_cleanup

PAGE_SIZE = 50


def fetch(api: CignoApi) -> list[CleanupItem]:
    chats: list[dict] = []
    page_num = 1
    while True:
        data = api.get("/api/chat/custom/recent", page=page_num, limit=PAGE_SIZE)
        chats.extend(data["chats"])
        if not data["chats"] or page_num >= data["pagination"]["totalPages"]:
            break
        page_num += 1
    return [
        CleanupItem(
            id=c["chatId"],
            created_at=parse_iso(c["createdAt"]),
            listing=f"{c['createdAt']}  {c['title']!r}  ({c['messageCount']} message(s))  id={c['chatId']}",
            short=repr(c["title"]),
            raw=c,
        )
        for c in chats
    ]


def delete(api: CignoApi, item: CleanupItem) -> None:
    api.delete(f"/api/chat/custom/{quote(item.id)}")


if __name__ == "__main__":
    sys.exit(run_cleanup(description=__doc__, noun="chat", fetch=fetch, delete=delete))
