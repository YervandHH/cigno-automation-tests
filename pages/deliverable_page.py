import contextlib
import re

import allure
from playwright.sync_api import Locator, Page, expect

from pages.base_page import BasePage

# The Content tab is usually hidden behind the Layout tab when its text is read, and innerText of a hidden element
# falls back to raw textContent, which glues table cells and paragraphs together ("Total revenues2,200,0004,400,000").
# This walk adds the separators itself, so the result doesn't depend on which tab is showing: one line per block or
# table row, table cells joined with " | ". Buttons are app controls, not content, and so is the "Weak points (N)"
# dropdown under each section: the app's review panel, which repeats the section's own sentences with "Reasons: …"
# lines when expanded (flagged as a technical leak, manual review 2026-10-23).
_READABLE_TEXT_JS = """
(root) => {
    const isWeakPointsPanel = (el) => el.tagName === 'SECTION'
        && /^\\s*Weak points\\s*\\(\\d+\\)/i.test(el.querySelector('button')?.textContent ?? '');
    const BLOCKS = new Set(['P', 'DIV', 'LI', 'UL', 'OL', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'TABLE', 'THEAD',
        'TBODY', 'TFOOT', 'TR', 'SECTION', 'ARTICLE', 'BLOCKQUOTE', 'PRE', 'HEADER', 'FOOTER']);
    const CELL_ROLES = new Set(['cell', 'gridcell', 'columnheader', 'rowheader']);
    const out = [];
    const walk = (node, inCell) => {
        if (node.nodeType === Node.TEXT_NODE) {
            out.push(node.nodeValue.replace(/\\s+/g, ' '));
            return;
        }
        if (node.nodeType !== Node.ELEMENT_NODE) return;
        const tag = node.tagName;
        if (['SCRIPT', 'STYLE', 'TEMPLATE', 'SVG', 'BUTTON'].includes(tag.toUpperCase())) return;
        if (isWeakPointsPanel(node)) return;
        // the root is hidden whenever its tab isn't showing; only skip what's hidden inside it
        if (node !== root && getComputedStyle(node).display === 'none') return;
        if (tag === 'BR') {
            out.push(inCell ? ' ' : '\\n');
            return;
        }
        const role = node.getAttribute('role');
        const isCell = tag === 'TD' || tag === 'TH' || CELL_ROLES.has(role);
        const isRow = tag === 'TR' || role === 'row';
        const isBlock = isRow || BLOCKS.has(tag);
        const breakMark = inCell ? ' ' : '\\n';
        // a <span> laid out as its own box (display: block/flex, or an item of a flex/grid row) sits apart from
        // its neighbours on screen with no whitespace between them in the DOM: "case" "," "Euronext",
        // "2024 growth: 7%" "2025 growth: 5.2%" (layout chart labels and source lines, 2026-10-31)
        const ownBox = !isCell && !isBlock && node !== root && (
            !getComputedStyle(node).display.startsWith('inline')
            || /flex|grid/.test(getComputedStyle(node.parentElement).display));
        if (isCell) out.push(' | ');
        else if (isBlock) out.push(breakMark);
        else if (ownBox) out.push(' ');
        for (const child of node.childNodes) walk(child, inCell || isCell);
        if (isBlock && !isCell) out.push(breakMark);
        else if (ownBox) out.push(' ');
    };
    walk(root, false);
    return out.join('').split('\\n')
        .map((line) => line.replace(/\\s+/g, ' ').trim().replace(/^\\|\\s*/, '').replace(/\\s*\\|$/, ''))
        .filter(Boolean)
        .join('\\n');
}
"""

# Slides come in three markups, all still in use (confirmed live 2026-10-31):
#  - "pptx" (older templates): each slide is a [data-output-unit] of absolutely positioned [data-pptx-type] blocks —
#    text, section-header, bullet-list (<ul>), sources, pagination, table (a <div> around a <table>), chart and image
#    (rendered images), shape/divider (decoration) — plus grid/compound containers whose cells are blocks themselves.
#  - ".el": the same slide built from ".el" elements — a <div> per text box, a <table> per table, an inline <svg> per
#    chart or shape (shapes carry data-shape), <div>s wrapping a logo/flag <img>. Elements nested in another .el
#    (table cell marks) belong to it.
#  - Templates with slide chrome (e.g. "HPO / ..."): a pptx slide whose logo and page footer come from a second,
#    nested [data-output-unit] of .el elements.
# Helpers shared by the layout scripts below: slidesOf() returns the outermost units (the nested chrome unit is part
# of its slide), topElementsOf() the top-level blocks/elements of a slide, leafElementsOf() the same with grid and
# compound containers replaced by their cells, kindOf() text|table|chart|image|other.
_LAYOUT_HELPERS_JS = """
    const ELEMENT = '.el, [data-pptx-type]';
    const PPTX_KINDS = {
        text: 'text', 'section-header': 'text', 'bullet-list': 'text', pagination: 'text',
        table: 'table', chart: 'chart', image: 'image', shape: 'other', divider: 'other', 'vertical-divider': 'other',
    };
    const slidesOf = (root) => Array.from(root.querySelectorAll('[data-output-unit]'))
        .filter((unit) => !unit.parentElement.closest('[data-output-unit]'));
    const topElementsOf = (slide) => Array.from(slide.querySelectorAll(ELEMENT))
        .filter((el) => !el.parentElement.closest(ELEMENT));
    const cellsOf = (el) => el.hasAttribute('data-pptx-type')
        ? Array.from(el.querySelectorAll('[data-pptx-type]'))
            .filter((cell) => cell.parentElement.closest('[data-pptx-type]') === el)
        : [];
    const leafElementsOf = (slide) => {
        const out = [];
        const visit = (el) => {
            const cells = cellsOf(el);
            if (cells.length) cells.forEach(visit);
            else out.push(el);
        };
        topElementsOf(slide).forEach(visit);
        return out;
    };
    const kindOf = (el, text) => {
        const type = el.getAttribute('data-pptx-type');
        if (type !== null) {
            if (type in PPTX_KINDS) return PPTX_KINDS[type];
            // "sources" is left empty on slides of sections that cite nothing (Approach & Framing, 2026-10-31), and
            // an unknown type may not be a text box at all: a text box only when it has text, never reported empty
            return text ? 'text' : 'other';
        }
        const tag = el.tagName.toLowerCase();
        if (tag === 'div') return !text && el.querySelector('img, svg, canvas') ? 'image' : 'text';
        if (tag === 'table') return 'table';
        if (tag === 'svg' && !el.hasAttribute('data-shape') && el.querySelector('text')) return 'chart';
        return 'other';
    };
"""

# [{id, kind: text|table|chart|image|other, text}] for every leaf element of every slide, in slide order. Text is read
# with _READABLE_TEXT_JS, so it doesn't depend on which tab is showing.
_LAYOUT_ELEMENTS_JS = f"""
(root) => {{
    {_LAYOUT_HELPERS_JS.strip()}
    const readable = {_READABLE_TEXT_JS.strip()};
    return slidesOf(root).flatMap((slide) => leafElementsOf(slide).map((el) => {{
        const text = readable(el).trim();
        return {{ id: el.getAttribute('data-id') || el.getAttribute('data-pptx-id') || '', kind: kindOf(el, text), text }};
    }}));
}}
"""

# One string per top-level element of every slide (a grid or compound block read whole), for the slide's full text.
_LAYOUT_TEXTS_JS = f"""
(root) => {{
    {_LAYOUT_HELPERS_JS.strip()}
    const readable = {_READABLE_TEXT_JS.strip()};
    return slidesOf(root).flatMap((slide) => topElementsOf(slide).map((el) => readable(el).trim())).filter(Boolean);
}}
"""

# Confirmed not a bug (manual review 2026-09-13 and 2026-09-15): this section's layout
# template always renders 3 empty header-style text boxes regardless of generated content.
EMPTY_TEXT_BOX_EXCLUDED_TAGS = ("Function Process User",)

# Executive Summary sections are never AI-confidence-graded by design (confirmed, manual
# review 2026-10-07) — flagging a missing confidence grade there is a false positive.
CONFIDENCE_GRADE_EXCLUDED_TAGS = ("Executive Summary",)

# Template boilerplate that should always get replaced by generated content. A box/title whose
# ENTIRE text matches one of these (case-insensitive) is unfilled, not just worded generically.
PLACEHOLDER_EXACT_PHRASES = (
    "section title",
    "click to add title",
    "click to add text",
    "your text here",
    "insert title",
    "insert text",
    "enter title",
    "enter text",
    "add a title",
    "add title here",
    "title goes here",
    "untitled section",
    "untitled",
    "placeholder",
    "placeholder text",
)
# Dummy filler text that can run long, so it's matched as a substring rather than an exact phrase.
PLACEHOLDER_SUBSTRINGS = ("lorem ipsum",)


def _is_placeholder_text(text: str) -> bool:
    normalized = text.strip().lower()
    if not normalized:
        return False
    if normalized in PLACEHOLDER_EXACT_PHRASES:
        return True
    return any(p in normalized for p in PLACEHOLDER_SUBSTRINGS)


# Geometry checks compare rendered text ("ink": the line boxes of each text node) rather than each element's
# box — label+body pairs routinely have touching or overlapping boxes with non-overlapping text (confirmed false
# positive via screenshot, e.g. a "Requirements" label sitting above its paragraph in the same bubble).
GEOMETRY_TOLERANCE_PX = 2

# Per slide: every text box's and table's ink rects (clipped by its own overflow, if hidden), whether the
# element is actually painted (elementFromPoint — leftover template nodes can sit fully covered under a panel),
# and the slide's own rect. The slide is scrolled into view first so elementFromPoint can see it.
_SLIDE_GEOMETRY_JS = f"""
(root) => {{
{_LAYOUT_HELPERS_JS.strip()}
return slidesOf(root).map((slide) => {{
    const transparent = (el) => {{
        const style = getComputedStyle(el);
        return style.backgroundImage === 'none' && /^rgba\\(.*, 0\\)$|^transparent$/.test(style.backgroundColor);
    }};
    slide.scrollIntoView({{ block: 'center' }});
    const sr = slide.getBoundingClientRect();
    const scale = slide.offsetWidth ? sr.width / slide.offsetWidth : 1;  // slides render scaled to fit the panel
    const elements = leafElementsOf(slide)
        .filter((el) => ['text', 'table'].includes(kindOf(el, (el.textContent || '').trim())))
        .map((el) => {{
            const box = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            const clipX = style.overflowX !== 'visible', clipY = style.overflowY !== 'visible';
            const rects = [];
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            for (let node = walker.nextNode(); node; node = walker.nextNode()) {{
                if (!node.textContent.trim()) continue;
                // a line's rect is the font's full content area, taller than the glyphs for display fonts
                // (a big "Over 98%" figure's rect reached into the caption under it with no visible contact),
                // so keep just the em box around each line's middle
                const fontSize = (parseFloat(getComputedStyle(node.parentElement).fontSize) || 0) * scale;
                const range = document.createRange();
                range.selectNodeContents(node);
                for (const r of range.getClientRects()) {{
                    if (r.width <= 0 || r.height <= 0) continue;
                    const trim = fontSize && r.height > fontSize ? (r.height - fontSize) / 2 : 0;
                    const left = clipX ? Math.max(r.left, box.left) : r.left;
                    const right = clipX ? Math.min(r.right, box.right) : r.right;
                    const top = clipY ? Math.max(r.top + trim, box.top) : r.top + trim;
                    const bottom = clipY ? Math.min(r.bottom - trim, box.bottom) : r.bottom - trim;
                    if (right > left && bottom > top) rects.push({{ left, top, right, bottom }});
                }}
            }}
            // painted = on top somewhere, or showing through a transparent text box drawn over it (that
            // being the overlap this check is after)
            const painted = rects.some((r) => {{
                const hit = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
                if (!hit) return false;
                if (el.contains(hit)) return true;
                const cover = hit.closest(ELEMENT);
                return !!cover && kindOf(cover, (cover.textContent || '').trim()) === 'text' && transparent(cover);
            }});
            return {{
                kind: kindOf(el, (el.textContent || '').trim()) === 'table' ? 'table' : 'text box',
                text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 40),
                painted,
                rects,
            }};
        }})
        .filter((e) => e.rects.length);
    return {{ slide: {{ left: sr.left, top: sr.top, right: sr.right, bottom: sr.bottom }}, elements }};
}})
}}
"""

# A chart <svg> with labels but no drawn mark that has both width and height (axes and gridlines are flat
# lines; bars, dots, areas and data lines aren't) — axes and labels with nothing plotted. Only the .el markup draws
# charts as <svg>; pptx chart blocks are rendered images, which this can't look inside.
_EMPTY_CHARTS_JS = """
(root) => Array.from(root.querySelectorAll('[data-output-unit] svg.el:not([data-shape])'))
    .filter((svg) => !svg.parentElement.closest('.el') && svg.querySelector('text'))
    .filter((svg) => !Array.from(svg.querySelectorAll('rect, circle, ellipse, path, polygon, polyline, line'))
        .some((mark) => {
            const style = getComputedStyle(mark);
            const drawn = (style.fill !== 'none' && style.fillOpacity !== '0')
                || (style.stroke !== 'none' && style.strokeOpacity !== '0');
            try {
                const b = mark.getBBox();
                return drawn && b.width > 2 && b.height > 2;
            } catch {
                return true;  // not measurable: don't call the chart empty on that basis
            }
        }))
    .map((svg) => svg.getAttribute('data-id') || '')
"""

# DeliverableSection.screenshot() grows the viewport to fit the whole section. The margin keeps the
# panel's sticky bottom action bar clear of the section. The cap keeps a runaway section from
# requesting a viewport beyond what Chromium will render at device_scale_factor=2.
SCREENSHOT_VIEWPORT_MARGIN_PX = 200
SCREENSHOT_MAX_VIEWPORT_HEIGHT = 6000


class DeliverableSection:
    def __init__(self, locator: Locator):
        self.locator = locator
        self._header_spans = locator.locator("div.flex.items-start.gap-2 > span")
        # the rendered section body; normally one, but code below iterates over all where that matters
        self._layout_body = locator.locator('[data-layout-content="true"]')

    @property
    def tag(self) -> str:
        return self._header_spans.nth(1).inner_text().strip()

    @property
    def title(self) -> str:
        # Layout content can render extra <h2> insight-headline boxes alongside the real title
        # (confirmed live 2026-10-10) — .first relies on DOM order putting the title first.
        return self.locator.locator("h2").first.inner_text().strip()

    @property
    def confidence_label(self) -> str | None:
        el = self.locator.locator('[aria-label^="AI confidence"]')
        return el.first.get_attribute("aria-label") if el.count() else None

    def confidence_comment_issue(self) -> str | None:
        badge = self.locator.locator('[aria-label^="AI confidence"]')
        if badge.count() == 0:
            return None
        badge.first.hover()
        tooltip = self.locator.page.locator('[role="tooltip"]')
        try:
            expect(tooltip).to_be_visible(timeout=3_000)
            text = tooltip.inner_text().strip()
        except AssertionError:
            return "Hovering the confidence rating produced no comment tooltip."
        finally:
            self.locator.page.mouse.move(0, 0)
        if not text:
            return "Confidence rating's hover comment is empty."
        return None

    def expand(self, timeout_ms: int = 5_000) -> None:
        body = self._layout_body.first
        if body.count() > 0:
            return
        self.locator.locator('div[role="button"]').first.click()
        # wait for the section body to render instead of always sleeping timeout_ms; a body that never shows
        # still falls through after the timeout, and content_issues() reports it
        with contextlib.suppress(AssertionError):
            expect(body).to_be_attached(timeout=timeout_ms)
            expect(body).not_to_have_text("", timeout=timeout_ms)

    def tag_missing_issue(self) -> str | None:
        if self._header_spans.nth(1).count() == 0 or not self.tag:
            return "Section type tag is missing."
        return None

    def tag_title_issue(self) -> str | None:
        tag, title = self.tag, self.title
        if tag.lower() == title.lower():
            return f'Tag and title are identical ("{tag}") — the title looks unset.'
        return None

    @property
    def subtitle(self) -> str:
        subtitle = self.locator.locator("h2 + p")
        return subtitle.first.inner_text().strip() if subtitle.count() else ""

    def subtitle_issue(self) -> str | None:
        if not self.subtitle:
            return "Missing subtitle under the section title."
        return None

    def confidence_issue(self) -> str | None:
        if self.tag in CONFIDENCE_GRADE_EXCLUDED_TAGS:
            return None
        return None if self.confidence_label else "Missing confidence grade."

    def content_issues(self) -> list[str]:
        layout_container = self._layout_body
        if layout_container.count() == 0:
            return ["Content tab never rendered (section may not have finished generating)."]

        content_container = layout_container.first.locator("xpath=../preceding-sibling::div[1]")
        if content_container.count() == 0:
            return []

        text = content_container.inner_text().strip().removeprefix("Section’s content").strip()
        if not text:
            return ["Content tab appears empty."]
        if text.startswith(("{", "[")):
            return ["Content tab shows raw JSON instead of readable text."]
        return []

    def content_text(self) -> str:
        layout_container = self._layout_body
        if layout_container.count() == 0:
            return ""
        content_container = layout_container.first.locator("xpath=../preceding-sibling::div[1]")
        if content_container.count() == 0:
            return ""
        text = content_container.evaluate(_READABLE_TEXT_JS)
        return text.strip().removeprefix("Section’s content").strip()

    def source_titles(self, settle_ms: int = 1_200) -> list[str]:
        """Full titles of the sources this section cites, as the Sources side panel lists them. Clicking one of the
        section's "Show reference N in sources" citation buttons switches the (open-by-default) panel to a "Data
        sources" card scoped to this section; titles are read from each row's title attribute, since the visible text
        is ellipsis-truncated. N is not always the row index (document page citations share one row, confirmed
        2026-10-31), so this returns the whole card rather than mapping each reference. A section with no citation
        buttons cites no sources of its own and returns []."""
        refs = self.locator.locator('button[aria-label^="Show reference"]')
        if refs.count() == 0:
            return []
        # dispatched rather than clicked: the buttons live in the Content tab, usually hidden behind the Layout tab
        refs.first.dispatch_event("click")
        page = self.locator.page
        card_heading = page.locator("button span", has_text=re.compile(r"^\s*Data sources\s*$"))
        try:
            expect(card_heading.first).to_be_visible(timeout=5_000)
        except AssertionError:
            return []
        # the card swaps in place when moving between sections, so give it time to re-render with this section's rows
        page.wait_for_timeout(settle_ms)
        card = card_heading.first.locator("xpath=ancestor::div[contains(@class, 'rounded-lg')][1]")
        titles = card.locator('div[role="button"] > span.truncate[title]').evaluate_all(
            "spans => spans.map((s) => s.getAttribute('title').trim()).filter(Boolean)"
        )
        return list(dict.fromkeys(titles))

    def _layout_elements(self) -> list[dict]:
        """[{id, kind: text|table|chart|image|other, text}] for every top-level element of every slide."""
        return self._layout_body.first.evaluate(_LAYOUT_ELEMENTS_JS)

    def layout_text(self) -> str:
        if self._layout_body.count() == 0:
            return ""
        return "\n".join(self._layout_body.first.evaluate(_LAYOUT_TEXTS_JS))

    def layout_issues(self) -> list[str]:
        layout_container = self._layout_body
        if layout_container.count() == 0:
            return ["Layout tab never rendered (section may not have finished generating)."]

        elements = self._layout_elements()
        if not elements:
            raw_text = layout_container.first.inner_text().strip()
            if raw_text.startswith(("{", "[")):
                return ["Layout tab shows raw JSON instead of a rendered design."]
            return []

        if self.tag in EMPTY_TEXT_BOX_EXCLUDED_TAGS:
            return []
        return [
            f'Empty text box ("{e["id"]}") in the layout.' if e["id"] else "Empty text box in the layout."
            for e in elements
            if e["kind"] == "text" and not e["text"]
        ]

    def placeholder_issues(self) -> list[str]:
        issues = []
        title = self.title
        if _is_placeholder_text(title):
            issues.append(f'Title is unfilled placeholder text ("{title}").')

        if self._layout_body.count() == 0:
            return issues
        for e in self._layout_elements():
            if e["kind"] == "text" and _is_placeholder_text(e["text"]):
                issues.append(f'Layout box shows unfilled placeholder text ("{e["text"]}").')
        return issues

    def layout_geometry_issues(self) -> list[str]:
        if self._layout_body.count() == 0 or self.tag in EMPTY_TEXT_BOX_EXCLUDED_TAGS:
            return []
        self.show_layout_tab()  # elementFromPoint only sees what's on screen
        slides = self._layout_body.first.evaluate(_SLIDE_GEOMETRY_JS)
        tol = GEOMETRY_TOLERANCE_PX

        def label(el: dict) -> str:
            return f'{el["kind"]} ("{el["text"]}")' if el["text"] else el["kind"]

        def overlaps(a: dict, b: dict) -> bool:
            return (
                min(a["right"], b["right"]) - max(a["left"], b["left"]) > tol
                and min(a["bottom"], b["bottom"]) - max(a["top"], b["top"]) > tol
            )

        issues: list[str] = []
        for number, slide in enumerate(slides, start=1):
            where = f" on slide {number}" if len(slides) > 1 else ""
            bounds = slide["slide"]
            # the slide clips its overflow, so text past its edge is cut off — whether or not any of it still
            # shows, which is why this one doesn't need the element to be painted
            for el in slide["elements"]:
                if any(
                    r["left"] < bounds["left"] - tol
                    or r["top"] < bounds["top"] - tol
                    or r["right"] > bounds["right"] + tol
                    or r["bottom"] > bounds["bottom"] + tol
                    for r in el["rects"]
                ):
                    issues.append(f"{label(el)} runs past the slide edge{where} and is cut off.")
            painted = [el for el in slide["elements"] if el["painted"]]
            for i, a in enumerate(painted):
                for b in painted[i + 1 :]:
                    if any(overlaps(ra, rb) for ra in a["rects"] for rb in b["rects"]):
                        issues.append(f"{label(a)} overlaps {label(b)}{where}.")
        return issues

    def layout_chart_issues(self) -> list[str]:
        if self._layout_body.count() == 0 or self.tag in EMPTY_TEXT_BOX_EXCLUDED_TAGS:
            return []
        self.show_layout_tab()  # getBBox() needs the chart rendered
        return [
            f'chart ("{chart_id}") appears empty — no data plotted (axes/labels only).'
            if chart_id
            else "chart appears empty — no data plotted (axes/labels only)."
            for chart_id in self._layout_body.first.evaluate(_EMPTY_CHARTS_JS)
        ]

    def show_content_tab(self) -> None:
        tab = self.locator.get_by_role("tab", name="Content")
        if tab.count():
            tab.click()
            self.locator.page.wait_for_timeout(300)

    def show_layout_tab(self) -> None:
        tab = self.locator.get_by_role("tab", name="Layout")
        if tab.count():
            tab.click()
            self.locator.page.wait_for_timeout(300)

    def screenshot(self, path: str) -> None:
        # The layout container is its own scroll box (max-height: 85vh, overflow-y: auto), and the
        # deliverable panel scrolls independently of the window — so a plain element screenshot
        # stops at the viewport's bottom edge, with the panel's sticky action bar drawn over it.
        # Slides below the fold then read as "cut off at the bottom edge" to the visual review
        # (confirmed false positive, 2026-10-12). Un-cap the container and grow the viewport to fit
        # the whole section for the capture, then restore both.
        page = self.locator.page
        viewport = page.viewport_size
        containers = self._layout_body
        saved_styles = [
            containers.nth(i).evaluate(
                """(el) => {
                    const prev = [el.style.maxHeight, el.style.height, el.style.overflowY];
                    el.style.maxHeight = 'none';
                    el.style.height = 'auto';
                    el.style.overflowY = 'visible';
                    return prev;
                }"""
            )
            for i in range(containers.count())
        ]
        try:
            if viewport:
                for _ in range(2):  # re-measure once: vh-relative content can grow after the resize
                    section_height = self.locator.evaluate("(el) => el.getBoundingClientRect().height")
                    needed = min(int(section_height) + SCREENSHOT_VIEWPORT_MARGIN_PX, SCREENSHOT_MAX_VIEWPORT_HEIGHT)
                    if needed <= page.viewport_size["height"]:
                        break
                    page.set_viewport_size({"width": viewport["width"], "height": needed})
                    page.wait_for_timeout(300)
            self.locator.evaluate("(el) => el.scrollIntoView({block: 'start'})")
            page.wait_for_timeout(300)
            self.locator.screenshot(path=path)
        finally:
            for i, (max_height, height, overflow_y) in enumerate(saved_styles):
                containers.nth(i).evaluate(
                    "(el, s) => { el.style.maxHeight = s[0]; el.style.height = s[1]; el.style.overflowY = s[2]; }",
                    [max_height, height, overflow_y],
                )
            if viewport:
                page.set_viewport_size(viewport)

    def request_update(self, instruction: str, timeout_ms: int = 120_000) -> bool:
        page = self.locator.page
        expand_button = self.locator.get_by_role("button", name="Expand section", exact=True)
        if expand_button.count():
            expand_button.click()
        toggle = self.locator.get_by_role("button", name="Update section", exact=True, pressed=False)
        toggle.click()
        self.locator.get_by_role("textbox", name="Section instruction").fill(instruction)
        submit = self.locator.get_by_role("button", name="Update section", exact=True, pressed=False)
        submit.click()
        page.get_by_role("button", name="Update only this section").click()
        try:
            # get_by_text() matches a second, hidden "Updating section" node elsewhere in this
            # section's DOM alongside the real visible indicator — .first disambiguates so the
            # strict-mode check doesn't fail immediately regardless of the timeout (confirmed via
            # live inspection: <p ...>Updating section</p> visible=True, <span>...</span> visible=False).
            expect(self.locator.get_by_text("Updating section").first).to_be_visible(timeout=timeout_ms)
        except AssertionError:
            return False
        return True


class DeliverablePage(BasePage):
    def __init__(self, page: Page):
        super().__init__(page)
        self._sections_locator = page.locator(".storyline-section")
        header = page.get_by_role("button", name="Close deliverable").locator(
            "xpath=ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' grid ')][1]"
        )
        name_and_type = header.locator("div").first
        self._header_name_button = name_and_type.locator("button").first
        self._header_type_tag = name_and_type.locator("span").first

    def header_issues(self) -> list[str]:
        issues = []
        title = (
            (self._header_name_button.get_attribute("title") or "").strip() if self._header_name_button.count() else ""
        )
        if not title:
            issues.append("Deliverable name is missing from the panel header.")
        if self._header_type_tag.count() == 0 or not self._header_type_tag.inner_text().strip():
            issues.append("Deliverable type tag is missing from the panel header.")
        return issues

    @allure.step("Get deliverable sections")
    def sections(self) -> list[DeliverableSection]:
        return [DeliverableSection(self._sections_locator.nth(i)) for i in range(self._sections_locator.count())]

    def click_review(self) -> None:
        self.page.get_by_role("button", name="Review", exact=True).click()

    def apply_review_corrections(self, timeout_ms: int = 300_000) -> bool:
        push_buttons = self.page.get_by_role("button", name="Push", exact=True)
        ignore_buttons = self.page.get_by_role("button", name="Ignore", exact=True)
        try:
            expect(push_buttons.first).to_be_visible(timeout=timeout_ms)
        except AssertionError:
            return False

        total = ignore_buttons.count()
        for i in range(total):
            if i % 2 == 0 and push_buttons.first.is_enabled():
                push_buttons.first.click()
            else:
                ignore_buttons.first.click()
            self.page.wait_for_timeout(500)

        apply_button = self.page.get_by_role(
            "button", name=re.compile(r"^Apply (all|selected) corrections to sections$")
        )
        if apply_button.count() == 0:
            return False
        apply_button.first.click()
        try:
            expect(apply_button.first).to_be_hidden(timeout=30_000)
        except AssertionError:
            return False
        return True
