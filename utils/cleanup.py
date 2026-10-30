"""Shared runner for scripts/cleanup_old_*.py: list what's older than --days, then dry-run, confirm or delete.

Each script only says how to fetch its items and how to delete one. Login is over plain HTTP
(utils.api_auth) and every call goes through CignoApi, so it carries qa=true like the rest of the suite.
"""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from playwright.sync_api import sync_playwright

from utils import config
from utils.api_auth import api_login
from utils.cigno_api import CignoApi, CignoApiError


@dataclass
class CleanupItem:
    id: str
    created_at: datetime
    listing: str  # the line printed when listing what would be deleted
    short: str  # the line printed next to OK / FAILED while deleting
    raw: dict


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def older_than(items: list[CleanupItem], days: int) -> list[CleanupItem]:
    # 0 = everything created up to now, today's items included
    cutoff = datetime.now(UTC) - timedelta(days=days)
    return sorted((i for i in items if i.created_at < cutoff), key=lambda i: i.created_at)


def dedupe(items: list[CleanupItem]) -> list[CleanupItem]:
    """Offset pagination can return an item twice if the list changes mid-fetch; deleting it twice would
    report a false failure."""
    return list({i.id: i for i in items}.values())


def run_cleanup(
    *,
    description: str,
    noun: str,
    fetch: Callable[[CignoApi], list[CleanupItem]],
    delete: Callable[[CignoApi, CleanupItem], None],
    skipped: Callable[[], list[str]] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=2, help="Age threshold in days, 0 = everything (default: 2)")
    parser.add_argument("--dry-run", action="store_true", help="List what would be deleted without deleting")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    args = parser.parse_args()
    if args.days < 0:
        parser.error("--days must be 0 or more")
    if not config.TEST_USER_EMAIL or not config.TEST_USER_PASSWORD:
        sys.exit(f"TEST_USER_EMAIL / TEST_USER_PASSWORD not set in .env.{config.ENV}")

    with sync_playwright() as p:
        context = api_login(p, config.BASE_URL, config.TEST_USER_EMAIL, config.TEST_USER_PASSWORD)
        try:
            return _run(CignoApi(context), args, noun, fetch, delete, skipped)
        finally:
            context.dispose()


def _run(api: CignoApi, args, noun: str, fetch, delete, skipped) -> int:
    try:
        items = dedupe(fetch(api))
    except CignoApiError as e:
        sys.exit(f"Listing {noun}s failed: {e}")
    stale = older_than(items, args.days)

    print(f"{config.BASE_URL}: {len(items)} total {noun}(s), {len(stale)} older than {args.days} day(s).\n")
    for item in stale:
        print(f"  {item.listing}")
    for note in skipped() if skipped else []:
        print(f"  (not deleted) {note}")

    if not stale:
        print("Nothing to delete.")
        return 0

    if args.dry_run:
        print(f"\nDry run — {len(stale)} {noun}(s) would be deleted. Re-run without --dry-run to delete.")
        return 0

    if not args.yes:
        answer = input(f"\nDelete these {len(stale)} {noun}(s) on {config.BASE_URL}? Type 'yes' to confirm: ")
        if answer.strip().lower() != "yes":
            print("Aborted.")
            return 1

    print()
    failed = []
    for item in stale:
        try:
            delete(api, item)
            outcome = "OK"
        except CignoApiError as e:
            outcome = f"FAILED ({e.status})" if e.status else "FAILED"
            failed.append(item)
        print(f"  {outcome:<14} {item.short}")

    print(f"\nDeleted {len(stale) - len(failed)}/{len(stale)} {noun}(s).")
    if failed:
        print(f"\n{len(failed)} failed:", file=sys.stderr)
        for item in failed:
            print(f"  {item.id}  {item.short}", file=sys.stderr)
        return 1
    return 0
