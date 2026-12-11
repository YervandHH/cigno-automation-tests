"""The Slide Rules check's rules that can be read off a section's slide facts and text without judgement (B2, B15,
B17 and the "Slide rules for project-eligible agents" doc). The rest are judged on the screenshot by the Slide Design
review."""

import re
from collections import Counter
from itertools import pairwise

# B15: share of the slide title's words that must come from the section title and subtitle.
TITLE_FIDELITY_MIN_SHARE = 0.5
# B2: a title or sources box below this share of the deliverable's usual size for it counts as shrunk.
FONT_SHRINK_RATIO = 0.9
# B2: fewer boxes than this give no usual size to compare against.
FONT_SHRINK_MIN_BOXES = 3


# Words too common to say whether a slide title and a section title make the same point.
_TITLE_STOPWORDS = {
    "with", "from", "that", "this", "into", "across", "their", "will", "than", "over", "under", "between",
    "while", "which", "where", "each", "only", "most", "more", "versus", "against", "through", "should", "must",
}  # fmt: skip
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 4 and w not in _TITLE_STOPWORDS}


def _numbers(text: str) -> set[str]:
    """Numbers as values, so "2.0" and "2", or "1,500" and "1500", count as the same figure."""
    out = set()
    for raw in _NUMBER_RE.findall(text):
        try:
            out.add(f"{float(raw.replace(',', '')):g}")
        except ValueError:
            out.add(raw)
    return out


def title_fidelity_issues(first_slide: dict, title: str, subtitle: str, content_text: str) -> list[str]:
    """B15: the slide's title box makes the same point as the section header. On the HPO template the slide title is a
    shortened section title followed by a shortened subtitle (confirmed 2026-11-03), so an exact match would fail every
    section: instead most of its words must come from the section's title and subtitle, and every number in it must
    appear in the section."""
    header = first_slide.get("header")
    if not header or not header["text"]:
        return []
    issues = []
    words = _words(header["text"])
    shared = words & _words(f"{title} {subtitle}")
    if words and len(shared) / len(words) < TITLE_FIDELITY_MIN_SHARE:
        issues.append(f'Slide title "{header["text"][:90]}" doesn\'t match the section title "{title[:90]}".')
    extra = _numbers(header["text"]) - _numbers(f"{title} {subtitle} {content_text}")
    if extra:
        issues.append(
            f'Slide title "{header["text"][:90]}" has figures the section doesn\'t: {", ".join(sorted(extra))}.'
        )
    return issues


_PAGE_NUMBER_RES = (
    re.compile(r"(?:seite|page|slide|folie)\s*(\d{1,3})\s*$", re.IGNORECASE),
    re.compile(r"^\s*(\d{1,3})\s*(?:/|of|von)\s*(\d{1,3})\s*$", re.IGNORECASE),
)


def pagination_issues(slides: list[dict]) -> list[str]:
    """B17: page numbers on a section's slides count up by one, and an "N / M" number never exceeds its total. Each
    section's slides are numbered on their own ("Seite 01" on every first slide, confirmed 2026-11-03)."""
    found = []
    for slide in slides:
        number = total = None
        for text in slide["pageTexts"]:
            for pattern in _PAGE_NUMBER_RES:
                if m := pattern.search(text):
                    number = int(m.group(1))
                    total = int(m.group(2)) if m.lastindex and m.lastindex > 1 else None
                    break
            if number is not None:
                break
        found.append((number, total))
    numbered = [(i, n, t) for i, (n, t) in enumerate(found, start=1) if n is not None]
    issues = [f"Slide {i} is numbered {n} of {t}." for i, n, t in numbered if t is not None and n > t]
    for (i1, n1, _), (i2, n2, _) in pairwise(numbered):
        if n2 - n1 != i2 - i1:
            issues.append(f"Page numbers jump from {n1} on slide {i1} to {n2} on slide {i2}.")
    return issues


# Rules from the "Slide rules for project-eligible agents" doc (2026-11-18). "Overarching" rules hold for every composed
# slide; "project" rules only for project-eligible (catalog) agents, i.e. this repo's custom workflow cases.
# Overarching 26: a label naming the slide's form ("CARD GRID", "PERSONA CARDS 1–3") instead of its content.
_FORM_LABEL_RE = re.compile(
    r"^(?:card|tile|panel|kpi|figure) (?:grid|row|tiles?)$|^(?:[a-z]+ )?(?:cards?|tiles?|panels?) \d+(?:\s*[–-]\s*\d+)?$",
    re.IGNORECASE,
)
# Overarching 24: scores written as digits ("4/3/3/4") instead of rating marks.
_DIGIT_SCORES_RE = re.compile(r"(?<![\d/.])[0-5](?:\s*/\s*[0-5]){2,}(?![\d/.])")
# Project 9: a block id or name ("AB-001") left on the slide.
_BLOCK_ID_RE = re.compile(r"\b[A-Z]{2}-\d{3}\b")
# Project 3: what a client-facing slide never shows — a box that is a methodology/assumptions/scope heading, a
# "Reading:" note, open items, and "n/a" for a missing value. Assumptions and exclusions are allowed on fee or contract
# sections.
_METHOD_HEADING_RE = re.compile(
    r"^(?:methodology|method|approach and method|sources and dating|sources & dating|assumptions|key assumptions"
    r"|caveats|limitations|scope|perimeter|scope and perimeter|glossary|definitions|open items|calculation)$",
    re.IGNORECASE,
)
_FEE_SECTION_RE = re.compile(r"\b(?:fee|fees|contract|pricing|price|terms)\b", re.IGNORECASE)
_OPEN_ITEM_RE = re.compile(r"\bto be confirmed\b|\binformation needed\b|\bTBC\b|^reading\s*:", re.IGNORECASE)
_NA_RE = re.compile(r"(?<![\w/])n/a(?![\w/])", re.IGNORECASE)
# Project 6: a figure (number with unit, currency or percent) on the slide must come from the section's text.
_SLIDE_FIGURE_RE = re.compile(
    r"(?:[$€£¥]|\b(?:USD|EUR|CHF|GBP)\s?)(\d+(?:[.,']\d+)*)|(\d+(?:[.,']\d+)*)\s?(?:%|bn\b|billion\b|m\b|million\b|k\b)",
    re.IGNORECASE,
)
# Overarching 10: bold phrases a slide may have outside the title.
BOLD_PER_SLIDE = 3
# Overarching 7: pages a Word document's Executive Summary may take, its cover not counted.
WORD_EXEC_SUMMARY_PAGES = 2


def _figure_value(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "").replace("'", ""))
    except ValueError:
        return None


def _decimals(raw: str) -> int:
    raw = raw.replace(",", "").replace("'", "")
    return len(raw.split(".")[1]) if "." in raw else 0


def invented_figures(layout_texts: list[str], source_text: str) -> list[str]:
    """Figures on the slide whose value appears nowhere in the section's text, allowing the slide to round a figure
    (12.34% in the text shown as 12.3% or 12%)."""
    known = [v for raw in _NUMBER_RE.findall(source_text) if (v := _figure_value(raw)) is not None]
    invented = []
    for text in layout_texts:
        for m in _SLIDE_FIGURE_RE.finditer(text):
            raw = m.group(1) or m.group(2)
            value = _figure_value(raw)
            if value is None:
                continue
            places = _decimals(raw)
            if not any(round(k, places) == value for k in known):
                invented.append(m.group(0).strip())
    return list(dict.fromkeys(invented))


def doc_slide_rule_issues(
    tag: str, slides: list[dict], layout_text: str, source_text: str, project_agent: bool
) -> list[str]:
    """The rules of the "Slide rules for project-eligible agents" doc that can be read off the slide's text and DOM
    without judgement. The rest of its rules are judged on the screenshot by the Slide Design review."""
    issues = []
    texts = [t for slide in slides for t in slide.get("texts", [])]
    all_text = layout_text  # every box including tables, which texts leaves out

    # Overarching 27: em-dashes are replaced by a comma, colon or parentheses (the engine fixes them, so any left is a bug)
    if dash_lines := [line for line in all_text.splitlines() if "—" in line]:
        issues.append(f'Em-dash on the slide ("{dash_lines[0][:60]}"); a comma, colon or parentheses belong there.')
    # Overarching 24
    if m := _DIGIT_SCORES_RE.search(all_text):
        issues.append(f'Scores written as digits ("{m.group(0)}") instead of rating marks.')
    # Overarching 26
    for text in dict.fromkeys(t for t in texts if _FORM_LABEL_RE.match(t.strip())):
        issues.append(f'Label names the form, not the content ("{text}").')
    # Overarching 10: at most one bold phrase per text block and three per slide, outside the title
    for number, slide in enumerate(slides, start=1):
        where = f" on slide {number}" if len(slides) > 1 else ""
        runs = slide.get("boldRuns", [])
        for box in runs:
            if box["runs"] > 1:
                issues.append(f'Text block "{box["text"]}" has {box["runs"]} bold phrases{where} (one at most).')
        total = sum(box["runs"] for box in runs)
        if total > BOLD_PER_SLIDE:
            issues.append(f"{total} bold phrases{where} outside the title ({BOLD_PER_SLIDE} at most per slide).")
    # Overarching 7 / project 4: the Executive Summary is one slide. A Word document's may run over two pages (confirmed
    # 2026-12-06), its cover page not counted.
    content_slides = [slide for slide in slides if not slide.get("cover")]
    if any(slide.get("doc") for slide in slides):
        if "executive summary" in tag.lower() and len(content_slides) > WORD_EXEC_SUMMARY_PAGES:
            issues.append(
                f"Executive Summary runs over {len(content_slides)} pages; it must fit on {WORD_EXEC_SUMMARY_PAGES}."
            )
    elif "executive summary" in tag.lower() and len(content_slides) > 1:
        issues.append(f"Executive Summary runs over {len(content_slides)} slides; it must be one slide.")
    # Project 5: market sizing always has its bar chart
    if "market siz" in tag.lower() and not any(slide.get("hasChart") for slide in slides):
        issues.append("Market sizing section has no chart; it always shows a bar chart, even with two values.")

    if not project_agent:
        return issues
    # Project 9
    if m := _BLOCK_ID_RE.search(all_text):
        issues.append(f'Block id "{m.group(0)}" shown on the slide.')
    # Project 3: client-facing only
    fee_section = bool(_FEE_SECTION_RE.search(tag))
    for text in dict.fromkeys(texts):
        stripped = text.strip().rstrip(":")
        if _METHOD_HEADING_RE.match(stripped) and not (fee_section and "assumption" in stripped.lower()):
            issues.append(f'Not client-facing: a "{stripped}" block on the slide.')
        elif m := _OPEN_ITEM_RE.search(text):
            issues.append(
                f'Not client-facing: open item or reading note on the slide ("{m.group(0)}" in "{text[:60]}").'
            )
    if m := _NA_RE.search(all_text):
        issues.append(f'Not client-facing: a missing value shown as "{m.group(0)}" instead of leaving the row out.')
    # Project 6: no made-up figures
    if invented := invented_figures(all_text.splitlines(), source_text):
        shown = ", ".join(invented[:5]) + (f" and {len(invented) - 5} more" if len(invented) > 5 else "")
        issues.append(f"Figures on the slide that the section's text doesn't have: {shown}.")
    return issues


def font_shrink_issues(deck_slides: list[tuple[str, list[dict]]]) -> list[tuple[str, str]]:
    """B2: slide titles and sources keep the template's font size. The template's size isn't readable from the page,
    so the most common size across the deliverable's slides stands in for it; a box well below it was shrunk to fit."""
    issues = []
    for role, label in (("header", "Slide title"), ("sources", "Sources line")):
        sizes = [
            (tag, number, box["font"])
            for tag, slides in deck_slides
            for number, slide in enumerate(slides, start=1)
            for box in ([slide["header"]] if role == "header" and slide["header"] else slide.get(role) or [])
        ]
        sizes = [(tag, number, size) for tag, number, size in sizes if size]
        if len(sizes) < FONT_SHRINK_MIN_BOXES:
            continue
        usual = Counter(size for _, _, size in sizes).most_common(1)[0][0]
        for tag, number, size in sizes:
            if size < usual * FONT_SHRINK_RATIO:
                issues.append(
                    (
                        tag,
                        f"{label} on slide {number} is set at {size:g}px, smaller than the usual {usual:g}px — shrunk to fit instead of shortened.",
                    )
                )
    return issues
