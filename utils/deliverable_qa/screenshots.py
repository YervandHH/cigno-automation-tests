"""Screenshots of a deliverable page and its sections, saved as report evidence."""

import contextlib
import uuid
from pathlib import Path

from utils.deliverable_qa.common import EVIDENCE_ASSETS_DIR
from utils.report_doc import trim_whitespace

RENDER_SETTLE_MS = 800


def new_evidence_path() -> Path:
    EVIDENCE_ASSETS_DIR.mkdir(exist_ok=True)
    return EVIDENCE_ASSETS_DIR / f"{uuid.uuid4().hex}.png"


def settle_before_screenshot(page) -> None:
    with contextlib.suppress(Exception):
        page.evaluate("document.fonts.ready")
    page.wait_for_timeout(RENDER_SETTLE_MS)


def screenshot_section(section, show: str | None) -> Path:
    if show == "content":
        section.show_content_tab()
    elif show == "layout":
        section.show_layout_tab()
    settle_before_screenshot(section.locator.page)
    path = new_evidence_path()
    section.screenshot(str(path))
    trim_whitespace(path)
    return path
