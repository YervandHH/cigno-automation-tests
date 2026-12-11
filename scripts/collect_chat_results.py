"""Save the chat regression's results from allure-results/ (with failure screenshots) to chat-results-<ENV>.json,
which the next QA report merges in."""

import argparse
import json
import re
import shutil
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from utils import config
from utils.report_doc import CHAT_RESULTS_ASSETS_DIR, CHAT_RESULTS_PATH, trim_whitespace

RESULTS_DIR = config.ROOT_DIR / "allure-results"


def _find_attachment(result: dict, name: str) -> Path | None:
    for attachment in result.get("attachments", []):
        if attachment.get("name") == name:
            path = RESULTS_DIR / attachment["source"]
            return path if path.is_file() else None
    return None


def _read_text_attachment(result: dict, name: str) -> str | None:
    path = _find_attachment(result, name)
    return path.read_text() if path else None


def _label(result: dict, name: str) -> str | None:
    for label in result.get("labels", []):
        if label.get("name") == name:
            return label.get("value")
    return None


def _failure_summary(assertion_message: str, response: str | None) -> str:
    label = assertion_message.splitlines()[0]
    label = re.sub(r"^[A-Za-z_][A-Za-z0-9_]*Error:\s*", "", label)
    if response:
        marker = response[:80]
        idx = label.find(marker)
        if idx != -1:
            label = label[:idx].rstrip(" :")
    if response:
        return f"{label}. Actual response: {response}"
    return label


def load_chat_test_results() -> list[dict]:
    sections = []
    for result_file in sorted(RESULTS_DIR.glob("*-result.json")):
        result = json.loads(result_file.read_text())
        if _label(result, "feature") != "Chat Assistant":
            continue

        status = result.get("status")
        section = {
            "title": _label(result, "story") or result.get("name", "Chat test"),
            "test_name": result.get("name"),
            "status": status,
            "severity": _label(result, "severity"),
            "failure_message": None,
            "screenshot_path": None,
        }

        if status != "passed":
            details = result.get("statusDetails") or {}
            raw_message = details.get("message") or details.get("trace") or ""
            response = _read_text_attachment(result, "assistant-response")
            section["failure_message"] = _failure_summary(raw_message, response)

            screenshot = _find_attachment(result, "failure-screenshot")
            if screenshot:
                CHAT_RESULTS_ASSETS_DIR.mkdir(exist_ok=True)
                dest = CHAT_RESULTS_ASSETS_DIR / f"{uuid.uuid4().hex}.png"
                shutil.copy(screenshot, dest)
                trim_whitespace(dest)
                section["screenshot_path"] = str(dest)

        sections.append(section)

    return sections


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    if not RESULTS_DIR.is_dir():
        print(f"{RESULTS_DIR} not found — did the chat regression suite run?", file=sys.stderr)
        return 0

    sections = load_chat_test_results()
    if not sections:
        print('No "Chat Assistant" results found in allure-results — nothing to save', file=sys.stderr)
        return 0

    CHAT_RESULTS_PATH.write_text(
        json.dumps({"generated_at": datetime.now(UTC).isoformat(), "sections": sections}, indent=2)
    )
    print(f"Saved {len(sections)} chat test result(s) to {CHAT_RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
