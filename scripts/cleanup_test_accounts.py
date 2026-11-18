"""Delete what QA automation runs left behind: test workspaces (consulting firms), their users and import rows.

Every run records what it creates in .test-data/<run>.json (utils/test_accounts.py) and deletes it when it ends;
a file that is still there belongs to a run that crashed or couldn't delete something. This script works through
those files, then (with --sweep) deletes any remaining "QA-AUTO …" firm made by automation that no file mentions.

Usage:
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_test_accounts.py --dry-run
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_test_accounts.py                    # recorded runs only
    ENV=dev PYTHONPATH=. uv run python scripts/cleanup_test_accounts.py --sweep --hours 6  # + unrecorded firms >6h old

Clients and projects need the firm Owner's session, which a crashed run no longer has; deleting the firm is what
removes those. Deleting a firm also deletes its users, in the app and in Auth0.
"""

import argparse
import json
import sys

from playwright.sync_api import sync_playwright

from utils import config
from utils.admin_api import AdminApi
from utils.test_accounts import FIRM_PREFIX, TestDataRegistry, delete_entry, sweep_firms


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="list what would be deleted")
    parser.add_argument("--sweep", action="store_true", help=f"also delete unrecorded '{FIRM_PREFIX} …' firms")
    parser.add_argument("--hours", type=float, default=6, help="sweep only firms older than this (default 6)")
    args = parser.parse_args()

    files = sorted(config.TEST_DATA_DIR.glob("*.json")) if config.TEST_DATA_DIR.is_dir() else []
    failed = 0
    with sync_playwright() as p:
        admin = AdminApi.login(p)
        for path in files:
            registry = TestDataRegistry(json.loads(path.read_text())["run_id"])
            print(f"{path.name}: {len(registry.entries)} item(s)")
            for entry in reversed(list(registry.entries)):
                label = f"  {entry['kind']:<10} {entry['label'] or entry['id']}"
                if args.dry_run:
                    print(label)
                    continue
                try:
                    delete_entry(admin, entry, owner_api=None)
                    registry.remove(entry)
                    print(f"{label}  deleted")
                except Exception as e:
                    failed += 1
                    print(f"{label}  FAILED: {str(e).splitlines()[0][:200]}")

        if args.sweep:
            if args.dry_run:
                marker = f"{FIRM_PREFIX} "
                for firm in admin.firms():
                    if firm.get("name", "").startswith(marker):
                        print(f"sweep candidate: {firm['name']} (created {firm.get('createdAt')})")
            else:
                for name in sweep_firms(admin, args.hours):
                    print(f"swept firm {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
