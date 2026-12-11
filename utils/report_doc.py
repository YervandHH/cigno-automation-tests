"""Helpers shared by the report builders: the claude CLI runner, screenshot trimming and embedding, and the chat
results that scripts/collect_chat_results.py leaves for the next deliverable report."""

import base64
import html
import re
import shutil
import subprocess
import sys
from pathlib import Path

from utils import config

CHAT_RESULTS_PATH = config.ROOT_DIR / f"chat-results-{config.ENV}.json"
CHAT_RESULTS_ASSETS_DIR = config.ROOT_DIR / f".chat-results-assets-{config.ENV}"

CLAUDE_BIN = shutil.which("claude") or "/opt/homebrew/bin/claude"
CLAUDE_AVAILABLE = Path(CLAUDE_BIN).exists()
# Read stays allowed: the visual reviews hand claude a screenshot path (relative to the repo root, the cwd) to open.
CLAUDE_DISALLOWED_TOOLS = "Bash,Edit,Write,WebFetch,WebSearch,Agent,Artifact,NotebookEdit"
# allow_web=True (client facts research only): web search and page fetches allowed, everything else still off
CLAUDE_WEB_TOOLS = "WebSearch,WebFetch"
CLAUDE_DISALLOWED_TOOLS_WEB = "Bash,Edit,Write,Agent,Artifact,NotebookEdit"

# Findings quote the offending wording in double quotes (the coherence, client facts and strict Content/Layout Match
# reviews) — bolding the quoted spans lets a reviewer spot it at a glance. Runs on already-html.escape()'d text, so it
# only ever wraps text that's already safe.
_QUOTED_SPAN_RE = re.compile(r"&quot;.*?&quot;")  # not [^&]: escaped ' and & inside a quote are entities too


def _bold_quoted(escaped_text: str) -> str:
    return _QUOTED_SPAN_RE.sub(lambda m: f"<b>{m.group(0)}</b>", escaped_text)


def run_claude(
    prompt: str, system_prompt: str, input_text: str | None = None, timeout: int = 120, allow_web: bool = False
) -> str | None:
    tool_args = (
        ["--allowedTools", CLAUDE_WEB_TOOLS, "--disallowedTools", CLAUDE_DISALLOWED_TOOLS_WEB]
        if allow_web
        else ["--disallowedTools", CLAUDE_DISALLOWED_TOOLS]
    )
    try:
        result = subprocess.run(
            [
                CLAUDE_BIN,
                "-p",
                prompt,
                "--system-prompt",
                system_prompt,
                "--model",
                "sonnet",
                "--output-format",
                "text",
                "--no-session-persistence",
                *tool_args,
            ],
            input=input_text,
            cwd=config.ROOT_DIR,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(f"claude call timed out after {timeout}s", file=sys.stderr, flush=True)
        return None
    except OSError as e:  # the claude binary is missing or not executable
        print(f"claude call could not start — {e}", file=sys.stderr, flush=True)
        return None
    if result.returncode != 0:
        detail = (result.stderr.strip().splitlines() or ["no error output"])[0][:200]
        print(f"claude call exited with code {result.returncode} — {detail}", file=sys.stderr, flush=True)
        return None
    return result.stdout.strip()


def trim_whitespace(path: Path, padding: int = 12, threshold: int = 10) -> None:
    from PIL import Image, ImageChops

    img = Image.open(path).convert("RGB")
    background = Image.new("RGB", img.size, img.getpixel((0, 0)))
    diff = ImageChops.difference(img, background).convert("L").point(lambda p: 255 if p > threshold else 0)
    bbox = diff.getbbox()
    if bbox is None:
        return
    left, upper, right, lower = bbox
    left = max(0, left - padding)
    upper = max(0, upper - padding)
    right = min(img.width, right + padding)
    lower = min(img.height, lower + padding)
    img.crop((left, upper, right, lower)).save(path)


def image_to_data_uri(path) -> str | None:
    if not path or not Path(path).is_file():
        return None
    return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode()


def load_chat_results() -> list[dict] | None:
    """Read-only: the results stay on disk until consume_chat_results(), so a dry run or a failed report build
    doesn't lose them."""
    if not CHAT_RESULTS_PATH.is_file():
        return None
    import json

    return json.loads(CHAT_RESULTS_PATH.read_text())["sections"]


def consume_chat_results() -> None:
    """Drop the chat results once a real (non-dry-run) report has included them."""
    CHAT_RESULTS_PATH.unlink(missing_ok=True)
    shutil.rmtree(CHAT_RESULTS_ASSETS_DIR, ignore_errors=True)


def render_case_shot_grid(checks: dict, check_order: list[tuple[str, str]], case_name: str) -> str:
    grouped, order = {}, []
    for label, key in check_order:
        for item_id, issue, screenshot_path in checks.get(key, []):
            if item_id not in grouped:
                grouped[item_id] = {"screenshot": None, "issues": []}
                order.append(item_id)
            if grouped[item_id]["screenshot"] is None and screenshot_path:
                grouped[item_id]["screenshot"] = screenshot_path
            grouped[item_id]["issues"].append((label, issue))

    figures = []
    for item_id in order:
        info = grouped[item_id]
        data_uri = image_to_data_uri(info["screenshot"])
        img_html = (
            f'<span class="shot-zoom" tabindex="0" role="button">'
            f'<img src="{data_uri}" loading="lazy" alt="{html.escape(case_name)} screenshot"></span>'
            if data_uri
            else ""
        )
        # multi-line findings (e.g. Content/Layout Match's "Content says / Layout says / Explanation") keep their lines
        issues_html = "".join(
            f"<li>{html.escape(label)}: {_bold_quoted(html.escape(issue)).replace(chr(10), '<br>')}</li>"
            for label, issue in info["issues"]
        )
        figures.append(
            f'<figure class="shot-card"><div class="shot-label">{html.escape(item_id)}</div>{img_html}'
            f'<ul class="shot-issues">{issues_html}</ul></figure>'
        )
    return "".join(figures)
