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
# lines when expanded (flagged as a technical leak, manual review 2026-10-23). Neither is the "Figure colours" legend
# at the top of the Content tab ("1.2 From the brief 24", dev 2026-11-12): a key to the highlighted figures, not text.
_READABLE_TEXT_JS = """
(root) => {
    const isWeakPointsPanel = (el) => el.tagName === 'SECTION'
        && /^\\s*Weak points\\s*\\(\\d+\\)/i.test(el.querySelector('button')?.textContent ?? '');
    const isFigureLegend = (el) => el.getAttribute('aria-label') === 'Figure colours';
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
        if (isWeakPointsPanel(node) || isFigureLegend(node)) return;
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
# Word output (a Word template picked, dev 2026-12) is a fourth: a ".fl-sheet" document whose pages are
# section[data-output-unit] of plain flow blocks — h2 (the page title), p.fl-eyebrow, p, h3, aside.fl-callout,
# div.fl-kpis, figure.fl-table, figure.fl-figure-chart (an inline <svg>), ol/ul.fl-list, div.fl-sources — some inside
# div.fl-columns columns; the first section opens with a "section.fl-cover" title page. Each block counts as one element.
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
    const isDocPage = (slide) => !!slide.closest('.fl-sheet') && !slide.querySelector(ELEMENT);
    const DOC_WRAPPER = '.fl-columns, .fl-columns > div, .fl-cover-main';
    const docBlocksOf = (parent) => Array.from(parent.children)
        .filter((el) => !['STYLE', 'SCRIPT'].includes(el.tagName))
        .flatMap((el) => (el.matches(DOC_WRAPPER) ? docBlocksOf(el) : [el]));
    const topElementsOf = (slide) => isDocPage(slide)
        ? docBlocksOf(slide)
        : Array.from(slide.querySelectorAll(ELEMENT)).filter((el) => !el.parentElement.closest(ELEMENT));
    const cellsOf = (el) => el.hasAttribute('data-pptx-type')
        ? Array.from(el.querySelectorAll('[data-pptx-type]'))
            .filter((cell) => cell.parentElement.closest('[data-pptx-type]') === el)
        : [];
    const leafElementsOf = (slide) => {
        const out = [];
        const visit = (el) => {
            // a Word list is one item per element (each may open with its own bold label), nested items included; a
            // KPI row one per tile
            if (el.matches('.fl-sheet ul, .fl-sheet ol')) return el.querySelectorAll('li').forEach((li) => out.push(li));
            if (el.matches('.fl-sheet .fl-kpis')) return Array.from(el.children).forEach((tile) => out.push(tile));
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
        if (tag === 'figure') {
            if (el.querySelector('table')) return 'table';
            if (el.querySelector('svg text')) return 'chart';
            return el.querySelector('img, svg, canvas') ? 'image' : text ? 'text' : 'other';
        }
        if (/^(h[1-6]|p|aside|ul|ol|li|blockquote)$/.test(tag)) return 'text';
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
# Designer placeholders left in templates (criterion B10 of the Agent QA Lifecycle doc): "Column 1", "[Series 2]" chart
# legends, and bracketed slots such as "[Player]" or "[00%]" — a whole box of one bracketed token, other than a numeric
# citation marker like "[1]" or "[2, 3]".
PLACEHOLDER_PATTERNS = (
    re.compile(r"^column \d+$"),
    re.compile(r"^\[?series \d+\]?$"),
    re.compile(r"^\[(?![\d,\s\u2013-]+\])[^\[\]]{1,30}\]$"),
)


def _is_placeholder_text(text: str) -> bool:
    normalized = text.strip().lower()
    if not normalized:
        return False
    if normalized in PLACEHOLDER_EXACT_PHRASES:
        return True
    if any(pattern.match(normalized) for pattern in PLACEHOLDER_PATTERNS):
        return True
    return any(p in normalized for p in PLACEHOLDER_SUBSTRINGS)


# Unfilled figures written out as text (criterion C4): a value the section relies on that was never found. "N/A" is
# left to the Section Coherence review, since a comparison grid can hold a genuinely not-applicable cell.
UNFILLED_FIGURE_RE = re.compile(
    r"not (?:supplied|provided|given|available) in (?:the )?brief|\bunverified estimate\b|\bdata not available\b"
    r"|\bTB[DC]\b|\[insert[^\]]*\]",
    re.IGNORECASE,
)

# A figure in prose: a number with a unit, currency or percent sign (bare years and list numbers don't count).
FIGURE_RE = re.compile(
    r"(?:[$€£¥]|\b(?:USD|EUR|CHF|GBP|BRL|R\$))\s?\d|\d(?:[\d.,']*\d)?\s?(?:%|percent\b|bn\b|billion\b|m\b|million\b|k\b|tn\b|trillion\b)",
    re.IGNORECASE,
)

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
                if (el.tagName === 'LI' && node.parentElement.closest('li') !== el) continue;  // a nested item's own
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

# Per slide, the facts the slide rules check (criteria B2, B15, B17, D6, B10/B12, and the "Slide rules for
# project-eligible agents" doc of 2026-11-18): the title box's text and font size (pptx "section-header": the slide
# title, often followed by its subtitle), every sources box's text and font size, page-number text, chart label text,
# every text box's text, whether the slide draws a chart, and per text box how many bold phrases it sets inside
# regular text. A box set wholly in bold, or a bold lead-in before its text (a card's name, "Takeaway:"), is a label,
# not emphasis, and isn't counted (8 card names on one slide flagged otherwise, AI Strategy on dev 2026-11-18).
_SLIDE_FACTS_JS = f"""
(root) => {{
{_LAYOUT_HELPERS_JS.strip()}
const maxFont = (el) => {{
    let max = 0;
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {{
        if (node.textContent.trim()) max = Math.max(max, parseFloat(getComputedStyle(node.parentElement).fontSize) || 0);
    }}
    return max;
}};
return slidesOf(root).map((slide) => {{
    const leaves = leafElementsOf(slide);
    const textOf = (el) => (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
    const doc = isDocPage(slide);
    // a Word page's title is its h2 (the cover's, its h1); its sources box is div.fl-sources
    const header = doc
        ? leaves.find((el) => /^H[12]$/.test(el.tagName))
        : leaves.find((el) => el.getAttribute('data-pptx-type') === 'section-header');
    const sources = leaves
        .filter((el) => (doc ? el.matches('.fl-sources') : el.getAttribute('data-pptx-type') === 'sources'))
        .map((el) => ({{ text: textOf(el), font: maxFont(el) }}));
    const pageTexts = leaves
        .filter((el) => el.getAttribute('data-pptx-type') === 'pagination' || textOf(el).length <= 80)
        .map(textOf).filter(Boolean);
    const chartTexts = Array.from(slide.querySelectorAll('svg.el:not([data-shape]) text, figure.fl-figure-chart svg text'))
        .map((t) => t.textContent.trim()).filter(Boolean);
    const textBoxes = leaves.filter((el) => kindOf(el, textOf(el)) === 'text');
    const boldRuns = (el) => {{
        let runs = 0, regular = false, inBold = false;
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {{
            if (!node.textContent.trim()) continue;
            if (el.tagName === 'LI' && node.parentElement.closest('li') !== el) continue;  // a nested item's own
            const bold = (parseInt(getComputedStyle(node.parentElement).fontWeight, 10) || 400) >= 600;
            if (bold && !inBold && regular) runs += 1;  // a bold lead-in ("Takeaway:", a card's name) is a label
            if (!bold) regular = true;
            inBold = bold;
        }}
        return runs;
    }};
    return {{
        header: header ? {{ text: textOf(header), font: maxFont(header) }} : null,
        sources, pageTexts, chartTexts,
        texts: textBoxes.map(textOf).filter(Boolean),
        boldRuns: textBoxes
            .filter((el) => el !== header && el.getAttribute('data-pptx-type') !== 'sources' && !el.matches('.fl-sources'))
            .map((el) => ({{ text: textOf(el).slice(0, 40), runs: boldRuns(el) }})).filter((b) => b.runs > 0),
        hasChart: leaves.some((el) => kindOf(el, textOf(el)) === 'chart'),
        // a Word document page; its title page isn't a page of the section's own content
        doc,
        cover: doc && slide.matches('.fl-cover'),
    }};
}});
}}
"""

# A chart <svg> with labels but no drawn mark that has both width and height (axes and gridlines are flat
# lines; bars, dots, areas and data lines aren't) — axes and labels with nothing plotted. The .el markup and Word
# output (figure.fl-figure-chart) draw charts as <svg>; pptx chart blocks are rendered images, which this can't look
# inside.
_EMPTY_CHARTS_JS = """
(root) => Array.from(root.querySelectorAll(
        '[data-output-unit] svg.el:not([data-shape]), [data-output-unit] figure.fl-figure-chart svg'))
    .filter((svg) => !svg.parentElement.closest('.el, svg') && svg.querySelector('text'))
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
    TOOLTIP_TIMEOUT_MS = 3_000
    EXPAND_TIMEOUT_MS = 5_000
    SOURCES_CARD_TIMEOUT_MS = 5_000
    # the Sources card swaps in place when moving between sections; time for it to re-render with this one's rows
    SOURCES_CARD_SETTLE_MS = 1_200
    SOURCE_OPEN_TIMEOUT_MS = 15_000
    # a tab switch or viewport resize re-laying out the section
    RENDER_SETTLE_MS = 300

    def __init__(self, locator: Locator):
        self.locator = locator
        # the section header's spans; the second one is the type tag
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
            expect(tooltip).to_be_visible(timeout=self.TOOLTIP_TIMEOUT_MS)
            text = tooltip.inner_text().strip()
        except AssertionError:
            return "Hovering the confidence rating produced no comment tooltip."
        finally:
            self.locator.page.mouse.move(0, 0)
        if not text:
            return "Confidence rating's hover comment is empty."
        return None

    def expand(self, timeout_ms: int = EXPAND_TIMEOUT_MS) -> None:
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
        subtitle = self.subtitle
        if not subtitle:
            return "Missing subtitle under the section title."
        norm = lambda text: re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()  # noqa: E731
        title, sub = norm(self.title), norm(subtitle)
        if title and (sub == title or sub.startswith(title) or title.startswith(sub)):
            return f'Subtitle repeats the title ("{subtitle[:80]}") instead of adding scope or a so-what.'
        return None

    def confidence_issue(self) -> str | None:
        if self.tag in CONFIDENCE_GRADE_EXCLUDED_TAGS:
            return None
        return None if self.confidence_label else "Missing confidence grade."

    def _content_container(self) -> Locator | None:
        """The Content tab's body: the element just before the Layout tab's."""
        if self._layout_body.count() == 0:
            return None
        container = self._layout_body.first.locator("xpath=../preceding-sibling::div[1]")
        return container if container.count() else None

    def content_issues(self) -> list[str]:
        if self._layout_body.count() == 0:
            return ["Content tab never rendered (section may not have finished generating)."]
        if self._content_container() is None:
            return []

        # the readable walk, not inner_text: the "Figure colours" legend above the text would hide an empty or raw
        # JSON body behind "1.2 From the brief …"
        text = self.content_text()
        if not text:
            return ["Content tab appears empty."]
        if text.startswith(("{", "[")):
            return ["Content tab shows raw JSON instead of readable text."]
        return []

    def content_text(self) -> str:
        content_container = self._content_container()
        if content_container is None:
            return ""
        text = content_container.evaluate(_READABLE_TEXT_JS)
        return text.strip().removeprefix("Section’s content").strip()

    def source_titles(self, settle_ms: int = SOURCES_CARD_SETTLE_MS) -> list[str]:
        return list(dict.fromkeys(title for title in self.source_rows(settle_ms) if title))

    def citation_count(self) -> int:
        return self.locator.locator('button[aria-label^="Show reference"]').count()

    def _open_sources_card(self) -> Locator | None:
        refs = self.locator.locator('button[aria-label^="Show reference"]')
        if refs.count() == 0:
            return None
        # dispatched rather than clicked: the buttons live in the Content tab, usually hidden behind the Layout tab
        refs.first.dispatch_event("click")
        card_heading = self.locator.page.locator("button span", has_text=re.compile(r"^\s*Data sources\s*$"))
        try:
            expect(card_heading.first).to_be_visible(timeout=self.SOURCES_CARD_TIMEOUT_MS)
        except AssertionError:
            return None
        return card_heading.first.locator("xpath=ancestor::div[contains(@class, 'rounded-lg')][1]")

    def source_rows(self, settle_ms: int = SOURCES_CARD_SETTLE_MS) -> list[str]:
        """Full titles of the sources this section cites, as the Sources side panel lists them. Clicking one of the
        section's "Show reference N in sources" citation buttons switches the (open-by-default) panel to a "Data
        sources" card scoped to this section; titles are read from each row's title attribute, since the visible text
        is ellipsis-truncated. N is not always the row index (document page citations share one row, confirmed
        2026-10-31), so this returns the whole card rather than mapping each reference. A section with no citation
        buttons cites no sources of its own and returns []. One entry per row as shown, blank where a row has no
        readable name — duplicates and blanks are what the Sources check looks for (source_titles() drops both)."""
        card = self._open_sources_card()
        if card is None:
            return []
        self.locator.page.wait_for_timeout(settle_ms)
        return card.locator('div[role="button"]').evaluate_all(
            """rows => rows.map((row) => {
                const span = row.querySelector('span.truncate');
                return ((span && (span.getAttribute('title') || span.textContent)) || '').trim();
            })"""
        )

    def source_click_issue(self, timeout_ms: int = SOURCE_OPEN_TIMEOUT_MS) -> str | None:
        """Clicks this section's first source (criterion D2) and checks something opens: a web source opens in a new
        tab (confirmed 2026-11-03), and a 404/410 or 5xx answer there is a broken link. Bot walls (401/403/429) aren't
        judged — publishers often refuse automated browsers. None when the section cites nothing."""
        card = self._open_sources_card()
        if card is None:
            return None
        page = self.locator.page
        page.wait_for_timeout(self.SOURCES_CARD_SETTLE_MS)
        row = card.locator('div[role="button"]').first
        if row.count() == 0:
            return None
        name = (row.inner_text() or "").strip()[:80]
        try:
            with page.context.expect_page(timeout=timeout_ms) as new_page_info:
                row.click()
        except Exception:
            dialog = page.locator('[role="dialog"]')
            if dialog.count() and dialog.first.is_visible():
                page.keyboard.press("Escape")
                return None  # opened in an in-app preview
            return f'Clicking source "{name}" opened nothing.'
        new_page = new_page_info.value
        try:
            with contextlib.suppress(Exception):
                new_page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
            url = new_page.url
            if not url.startswith("http"):
                return f'Clicking source "{name}" opened an empty tab ({url or "no URL"}).'
            try:
                status = page.request.get(url, timeout=timeout_ms, max_redirects=5).status
            except Exception as e:
                return f'Source "{name}" ({url}) could not be reached: {type(e).__name__}.'
            if status in (404, 410) or status >= 500:
                return f'Source "{name}" ({url}) returns HTTP {status}.'
            return None
        finally:
            new_page.close()

    def slide_facts(self) -> list[dict]:
        """Per slide: header {text, font} or None, sources [{text, font}], pageTexts, chartTexts, texts,
        boldRuns [{text, runs}], hasChart, doc, cover — see _SLIDE_FACTS_JS."""
        if self._layout_body.count() == 0:
            return []
        self.show_layout_tab()
        return self._layout_body.first.evaluate(_SLIDE_FACTS_JS)

    def _layout_elements(self) -> list[dict]:
        """[{id, kind: text|table|chart|image|other, text}] for every leaf element of every slide (grid and compound
        blocks replaced by their cells)."""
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

    def _show_tab(self, name: str) -> None:
        tab = self.locator.get_by_role("tab", name=name)
        if tab.count():
            tab.click()
            self.locator.page.wait_for_timeout(self.RENDER_SETTLE_MS)

    def show_content_tab(self) -> None:
        self._show_tab("Content")

    def show_layout_tab(self) -> None:
        self._show_tab("Layout")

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
                    page.wait_for_timeout(self.RENDER_SETTLE_MS)
            self.locator.evaluate("(el) => el.scrollIntoView({block: 'start'})")
            page.wait_for_timeout(self.RENDER_SETTLE_MS)
            self.locator.screenshot(path=path)
        finally:
            for i, (max_height, height, overflow_y) in enumerate(saved_styles):
                containers.nth(i).evaluate(
                    "(el, s) => { el.style.maxHeight = s[0]; el.style.height = s[1]; el.style.overflowY = s[2]; }",
                    [max_height, height, overflow_y],
                )
            if viewport:
                page.set_viewport_size(viewport)


class DeliverablePage(BasePage):
    def __init__(self, page: Page):
        super().__init__(page)
        self._sections_locator = page.locator(".storyline-section")
        # the panel header row: the name (full text in its title, the label is truncated) over a "Last updated" stamp,
        # then the Brief/Document switch and the Report/Close buttons. Since dev 2026-11-12 it is no longer a grid and
        # no longer shows the deliverable type tag.
        header = page.get_by_role("button", name="Close deliverable").locator(
            # the nearest ancestor holding both the view switch and the name button (titled, unlike the icon buttons)
            "xpath=ancestor::div[.//*[@role='tablist' and @aria-label='Deliverable view']"
            " and .//button[@title and not(@aria-label)]][1]"
        )
        name_and_stamp = header.locator("div.flex-col").first
        self._header_name_button = name_and_stamp.locator("button[title]").first
        self._header_updated_stamp = name_and_stamp.locator('span[title="Last updated"]')

    def header_issues(self) -> list[str]:
        issues = []
        title = (
            (self._header_name_button.get_attribute("title") or "").strip() if self._header_name_button.count() else ""
        )
        if not title:
            issues.append("Deliverable name is missing from the panel header.")
        if self._header_updated_stamp.count() == 0 or not self._header_updated_stamp.first.inner_text().strip():
            issues.append("Last-updated time is missing from the panel header.")
        return issues

    @allure.step("Get deliverable sections")
    def sections(self) -> list[DeliverableSection]:
        return [DeliverableSection(self._sections_locator.nth(i)) for i in range(self._sections_locator.count())]
