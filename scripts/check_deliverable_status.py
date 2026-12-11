"""Check whether the deliverables in a manifest have finished generating — API only, nothing is opened or changed.

Usage:
    ENV=dev PYTHONPATH=. uv run python scripts/check_deliverable_status.py                 # the pending manifest
    ENV=dev PYTHONPATH=. uv run python scripts/check_deliverable_status.py --manifest .deliverable-manifest-archive-dev/<name>.json
    ENV=dev PYTHONPATH=. uv run python scripts/check_deliverable_status.py --json          # for the control panel

Read-only: unlike the collector it never archives the pending manifest. See utils/deliverable_status.py for how
the status is worked out. Exit code 0 when every started deliverable has finished, 1 otherwise.
"""

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from utils import config
from utils.api_auth import api_login
from utils.cigno_api import CignoApi
from utils.deliverable_status import FINISHED, NOT_STARTED, check_cases

PENDING_MANIFEST = config.ROOT_DIR / f"deliverable-manifest-{config.ENV}.json"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs:02d}s"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=PENDING_MANIFEST)
    parser.add_argument("--json", action="store_true", help="print the results as JSON")
    args = parser.parse_args()

    if not args.manifest.is_file():
        print(f"No manifest at {args.manifest}", file=sys.stderr)
        return 2
    cases = json.loads(args.manifest.read_text())["cases"]

    with sync_playwright() as playwright:
        context = api_login(playwright, config.BASE_URL, config.TEST_USER_EMAIL, config.TEST_USER_PASSWORD)
        try:
            results = check_cases(CignoApi(context), cases)
        finally:
            context.dispose()

    if args.json:
        print(json.dumps({"manifest": args.manifest.name, "results": results}))
    else:
        width = max((len(r["type_label"] or "") for r in results), default=10)
        for r in results:
            detail = r["karapp_status"] or ""
            if r["seconds"] is not None:
                detail += (
                    f" after {_duration(r['seconds'])}" if r["completed_at"] else f" for {_duration(r['seconds'])}"
                )
            if r["error"]:
                detail += f" — {r['error']}"
            print(f"{r['type_label']:<{width}}  {r['state']:<11}  {detail.strip()}")
    started = [r for r in results if r["state"] != NOT_STARTED]
    return 0 if all(r["state"] == FINISHED for r in started) else 1


if __name__ == "__main__":
    sys.exit(main())
