import sys

from utils import qa_report


def main() -> int:
    payload = qa_report.commit_pending_history()
    if payload is None:
        print(f"No pending history at {qa_report.PENDING_HISTORY_PATH} — nothing to commit.", file=sys.stderr)
        return 0

    open_issues = payload.get("open_issues", {})
    print(f"Committed {qa_report.PENDING_HISTORY_PATH.name} -> {qa_report.HISTORY_PATH.name} for {payload['date']}.")
    print(f"Journey status: {payload.get('journey_status', {})}")
    print(f"{len(open_issues)} open issue(s) now on record.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
