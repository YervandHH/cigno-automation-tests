"""Re-research the verified client facts files (utils/client_facts.py) with web search.

Usage:
    PYTHONPATH=. uv run python scripts/refresh_client_facts.py              # stale or missing files only
    PYTHONPATH=. uv run python scripts/refresh_client_facts.py --all        # every client
    PYTHONPATH=. uv run python scripts/refresh_client_facts.py UBS Pictet   # these clients

The collector refreshes stale files on its own before the Client Facts check; run this to refresh ahead of time or
to look at a client's facts before relying on them. Each research call takes a few minutes.
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

from utils import client_facts
from utils.deliverable_prompts import DATASET_BRIEFS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("clients", nargs="*", help="refresh these clients (default: stale or missing files only)")
    parser.add_argument("--all", action="store_true", help="refresh every client")
    parsed = parser.parse_args()
    args = parsed.clients
    all_clients = sorted({b.client for b in DATASET_BRIEFS})
    unknown = set(args) - set(all_clients)
    if unknown:
        print(f"unknown client(s) {sorted(unknown)} — known: {all_clients}", file=sys.stderr)
        return 2
    if args:
        clients = args
    elif parsed.all:
        clients = all_clients
    else:
        clients = [c for c in all_clients if client_facts.is_stale(client_facts.load(c))]
    if not clients:
        print("All client facts files are current.")
        return 0

    def run(client: str) -> str | None:
        try:
            data = client_facts.refresh(client)
        except client_facts.ClientFactsUnavailable as e:
            return str(e)
        print(f"{client}: {len(data['facts'])} facts → {client_facts.facts_path(client).name}", flush=True)
        return None

    print(f"Researching {len(clients)} client(s): {', '.join(clients)}", flush=True)
    with ThreadPoolExecutor(max_workers=3) as executor:
        errors = [e for e in executor.map(run, clients) if e]
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
