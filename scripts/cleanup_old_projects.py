"""Delete projects (and their deliverables) older than N days from a Cigno account.

Usage:
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_old_projects.py --dry-run
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_old_projects.py --days 2 --yes   # --days 0 = everything

Uses the authenticated test user from .env.<ENV> (see utils/config.py). Deletion
is via DELETE /api/projects?id=<id>, which cascades to the project's deliverables —
the same call the UI's three-dots "Delete" menu makes.
"""

import sys

from utils.cigno_api import CignoApi
from utils.cleanup import CleanupItem, parse_iso, run_cleanup

PAGE_SIZE = 100


def fetch(api: CignoApi) -> list[CleanupItem]:
    projects: list[dict] = []
    while True:
        data = api.get("/api/projects", limit=PAGE_SIZE, skip=len(projects))
        batch = data["projects"]
        projects.extend(batch)
        # advance by what actually came back, not the server's `limit` (0 or None would loop forever)
        if not batch or len(projects) >= data["pagination"]["total"]:
            break
    return [
        CleanupItem(
            id=p["_id"],
            created_at=parse_iso(p["created_at"]),
            listing=(
                f"{p['created_at']}  {p.get('clientName') or '-':<20} {p['name']}"
                f"  ({len(p.get('deliverables') or [])} deliverable(s))  id={p['_id']}"
            ),
            short=p["name"],
            raw=p,
        )
        for p in projects
    ]


def delete(api: CignoApi, item: CleanupItem) -> None:
    api.delete("/api/projects", id=item.id)


if __name__ == "__main__":
    sys.exit(run_cleanup(description=__doc__, noun="project", fetch=fetch, delete=delete))
