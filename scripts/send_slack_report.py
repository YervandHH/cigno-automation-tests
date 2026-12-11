import argparse
import sys
from pathlib import Path

import requests

from utils import config

REPORT_PATH = config.ROOT_DIR / "allure-report" / "index.html"


def upload_to_slack(report_path: Path, upload_name: str, title: str, initial_comment: str) -> None:
    headers = {"Authorization": f"Bearer {config.SLACK_BOT_TOKEN}"}

    get_url_resp = requests.post(
        "https://slack.com/api/files.getUploadURLExternal",
        headers=headers,
        data={"filename": upload_name, "length": report_path.stat().st_size},
        timeout=30,
    )
    get_url_resp.raise_for_status()
    get_url_data = get_url_resp.json()
    if not get_url_data.get("ok"):
        raise RuntimeError(f"files.getUploadURLExternal failed: {get_url_data}")

    with open(report_path, "rb") as f:
        upload_resp = requests.post(get_url_data["upload_url"], files={"file": f}, timeout=120)
    upload_resp.raise_for_status()

    complete_resp = requests.post(
        "https://slack.com/api/files.completeUploadExternal",
        headers={**headers, "Content-Type": "application/json"},
        json={
            "files": [{"id": get_url_data["file_id"], "title": title}],
            "channel_id": config.TARGET_CHANNEL_ID,
            "initial_comment": initial_comment,
        },
        timeout=30,
    )
    complete_resp.raise_for_status()
    complete_data = complete_resp.json()
    if not complete_data.get("ok"):
        raise RuntimeError(f"files.completeUploadExternal failed: {complete_data}")
    print(f"Uploaded {upload_name} to Slack channel {config.TARGET_CHANNEL_ID}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=f"Upload {REPORT_PATH.relative_to(config.ROOT_DIR)} to the Slack channel in TARGET_CHANNEL_ID."
    )
    parser.add_argument(
        "label", nargs="?", default="chat-regression", help="names the upload and its title (default: %(default)s)"
    )
    label = parser.parse_args().label
    upload_name = f"{label}-report.html"
    title = f"{label.replace('-', ' ').title()} report"
    initial_comment = f"Nightly {label.replace('-', ' ')} run — Allure report attached."

    if not config.SLACK_BOT_TOKEN or not config.TARGET_CHANNEL_ID:
        print("SLACK_BOT_TOKEN or TARGET_CHANNEL_ID not set — skipping Slack upload", file=sys.stderr)
        sys.exit(1)
    if not REPORT_PATH.is_file():
        print(f"{REPORT_PATH} not found — did the test run generate a report?", file=sys.stderr)
        sys.exit(1)
    upload_to_slack(REPORT_PATH, upload_name, title, initial_comment)
