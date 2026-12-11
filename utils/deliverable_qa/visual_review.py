"""AI reviews of one section through the claude CLI: a screenshot's visual defects, its slide design, and whether its
layout says what its content does."""

from pathlib import Path

from utils.deliverable_qa.common import options
from utils.report_doc import run_claude

VISUAL_REVIEW_TIMEOUT_S = 120
SLIDE_DESIGN_REVIEW_TIMEOUT_S = 180
CONTENT_LAYOUT_REVIEW_TIMEOUT_S = 120

VISION_SYSTEM_PROMPT = (
    "You are reviewing a screenshot of one section of an auto-generated business "
    "slide/report layout for visual defects. Report ONLY genuine visual problems: text "
    "overlapping or colliding with other text/shapes, visibly empty content boxes, text "
    "cut off or spilling outside its container, garbled or misaligned elements. A title "
    "truncated with an ellipsis (…) IS a defect: titles must be shortened to fit, never cut. "
    "This applies to the slide's own text only — the layout-template buttons above the slide (e.g. "
    '"HPO / Frame…", "Current layout") are app chrome. '
    "Do NOT flag a competitor/company "
    "logo tile showing an abbreviated name or initials instead of the full company name — "
    "logos aren't required to spell out the full name (confirmed false positives, manual "
    "review 2026-09-06). Do NOT flag a column header that appears "
    "to overlap or sit oddly against a decorative divider/arrow shape directly beneath it — "
    "that divider is an intentional design element of the template, not a collision "
    "(confirmed false positives, manual review 2026-09-09). Do NOT flag a text/description "
    "box that has empty space or a gap above its body text before the content starts — that's "
    "normal spacing, not a rendering defect (confirmed false positive, manual review "
    "2026-09-13). Do NOT flag two chart legend entries that use visually identical or "
    "hard-to-distinguish marker styles (e.g. two series both using a plain black dot) — "
    "legend marker/color assignment isn't judged here, only genuine layout defects (confirmed "
    "false positive, manual review 2026-09-13). Do NOT flag annotation/callout boxes on a "
    "chart that sit close together or nearly touch a neighboring box without actually "
    "overlapping its text — dense-but-non-overlapping annotation placement is expected, not a "
    "collision (confirmed false positive, manual review 2026-09-13). Do NOT flag annotation/"
    "callout labels stacked directly above a bar chart as overlapping each other or sitting on "
    "top of the bars/axis — this stacked-label-above-bars layout is an intentional template "
    "pattern, not a rendering defect, even when the labels appear dense or close to the chart "
    "area (confirmed false positives, manual review 2026-09-13 and 2026-09-15; e.g. Market Entry "
    'Strategy / "Roi", Business Unit Strategy / "Market In Scope"). Do NOT flag a decorative '
    "shape or its label (e.g. a curved arc/connector) for being cut off by the section's bottom "
    "boundary — some decorative elements are intentionally allowed to extend past the visible "
    'edge (confirmed false positive, manual review 2026-09-15; AI Strategy / "Use Case '
    'Deep-dive"). On a matrix, quadrant, scoring grid or rating chart, DO flag it when it '
    "doesn't differentiate: every option carries the same rating or score, or all points sit "
    "bunched in one spot so nothing is ranked; and DO flag a colour that contradicts its label "
    "(e.g. a high-risk or low-score item shown in green). On a chart, DO flag a bar or segment the "
    "chart's own labels promise but that isn't drawn, duplicated axis ticks or categories, and cut-off data "
    "labels. Do NOT flag icon tiles or similar decorative elements for straddling the "
    "boundary between two adjacent colored quadrant/section boxes — icons intentionally "
    "spanning both halves is a template design choice, not a collision (confirmed false "
    'positive, manual review 2026-09-15; Product Strategy / "Option Deep-dive"). Ignore '
    "the surrounding app chrome (sidebar, tabs, toolbar) — only judge the slide/report "
    "content itself. Do not explain your reasoning, and do not describe things that look "
    "fine. If there are no such problems, your entire response must be just the word "
    '"OK" and nothing else — no preamble, no caveats. If there ARE problems, list each '
    "one in one short sentence and do not include the word OK anywhere in your response."
)


class ReviewUnavailable(Exception):
    """The claude CLI failed or timed out — a tooling problem, not a finding about the deliverable."""


def _verdict_issue(verdict: str | None, unavailable: str) -> str | None:
    """claude ends a clean review with a bare "OK"; anything else is the issue text."""
    if verdict is None:
        raise ReviewUnavailable(unavailable)
    if not verdict:
        return None
    last_line = verdict.splitlines()[-1].strip().rstrip(".").upper()
    return None if last_line == "OK" else verdict


def review_layout_screenshot(image_path: Path) -> str | None:
    verdict = run_claude(
        f"Review this screenshot for visual defects: {image_path}",
        VISION_SYSTEM_PROMPT,
        timeout=VISUAL_REVIEW_TIMEOUT_S,
    )
    return _verdict_issue(verdict, "visual review unavailable (claude CLI failed or timed out)")


# The judgement rules of the "Slide rules for project-eligible agents" doc (2026-11-18) that the Slide Rules check
# can't read off the DOM: the overarching rules 1-9, 11, 13, 14, 16-23 and the look rules of project rule 9. Layout
# defects (overlap, cut-off text) are the Layout check's, so they're left out here.
SLIDE_DESIGN_SYSTEM_PROMPT = (
    "You are checking a screenshot of one section of an auto-generated consulting deck (one or more slides) against "
    "the deck's slide design rules. Judge only the slides themselves, not the app chrome around them (sidebar, tabs, "
    "toolbar, the layout-template buttons above the slide). Flag a rule only when the slide clearly breaks it:\n"
    "- One structure per set of items: the same items (trends, companies, options) appear twice on a slide, or "
    "again on a later slide of the section, instead of once in one table with their scores and statuses as marks "
    "inside it. Allowed: a drawing of the items (tree, waterfall, chart, 2x2) beside one table that adds owners, "
    "dates or an assessment.\n"
    "- One reading path: columns side by side and rows stacked on the same slide; a band of figures across the top "
    "of columns of another kind; a block above columns that spans half of two columns.\n"
    "- Position implies relationship: blocks in one row or column that are about different subjects.\n"
    "- Proximity: a label sitting nearer another block than the one it names; a note not directly under the block "
    "it qualifies.\n"
    "- Parallel columns: when each column is one entity (a bank, a persona), its figures aren't inside its own "
    "column, or the columns don't show the same figures in the same order.\n"
    "- Conclusion beneath: a conclusion or next steps placed as an extra column beside parallel columns instead of "
    "one line or block beneath them.\n"
    "- Executive summary: an executive summary that isn't three full-width blocks stacked, each a bold one-sentence "
    "message with three bullets, or that has figure tiles, columns or a side panel.\n"
    "- One focal point: two or more elements competing for the eye (two highlighted series, several accent-coloured "
    "bars), or a highlighted element that doesn't prove the title.\n"
    "- Colour has one meaning: the accent used on anything but the focal point; red/amber/green used for anything "
    "but status; a loss in the colour of a gain; a series changing colour between slides; decorative colour.\n"
    "- One container style: cards and panels mixed, a box inside a box, a dark or accent-filled panel with light "
    "text, a column header drawn as a dark filled band (it should be a caps label over a thin rule), or a banner "
    "repeating the title.\n"
    "- A box fits its content: a box or card more than a third empty.\n"
    "- Columns start on one line: side-by-side columns starting at different heights, or a column whose header "
    "isn't at its top.\n"
    "- Main message first: the block carrying the title's message isn't the left column or top band.\n"
    "- A chart earns its place: a chart of fewer than three data points (except a market sizing chart, which may "
    "have two), or a chart whose values are all about the same.\n"
    "- Big numbers: more than one row of figure tiles on a slide, or figure tiles set larger than the title.\n"
    "- Same data, same treatment: scores not drawn as Harvey balls, statuses not as status dots, shares not as a "
    "doughnut, or the same kind of data drawn two different ways in the section.\n"
    "- Every visual encoding explained: rating marks with no scale key in the section, colour tags or icons with no "
    "legend.\n"
    "- Every element carries information: a grid of cards each holding only a word or two and an icon; a company "
    "logo more than once on a slide.\n"
    "- Slides never repeat: a later slide of the section showing what an earlier one already shows.\n"
    '- Figure tiles carry input figures: a tile counting the slide\'s own items ("5 divisions") or stating the '
    'method\'s settings ("scale 1-5").\n'
    "- Takeaway: a takeaway line that repeats the title.\n"
    "Do NOT flag: a matrix, chart or diagram of the items beside cards or a table that add detail on them (allowed "
    "by the first rule); figure tiles because they restate or derive from each other; cards with a thin accent "
    "border beside a shaded chart (that is one container style); a note whose topic you'd have placed elsewhere. "
    "When in doubt, don't flag (a manual trial on 2026-11-18 found those flags weak).\n"
    "Section being reviewed: {tag}. Do not explain your reasoning, and do not describe things that follow the rules. "
    'If no rule is clearly broken, your entire response must be just the word "OK" and nothing else. If one is, '
    "list each problem in one short sentence naming the rule and, when there are several slides, the slide number, "
    "and do not include the word OK anywhere in your response."
)


def review_slide_design(image_path: Path, tag: str) -> str | None:
    verdict = run_claude(
        f"Check this screenshot against the slide design rules: {image_path}",
        SLIDE_DESIGN_SYSTEM_PROMPT.replace("{tag}", tag),
        timeout=SLIDE_DESIGN_REVIEW_TIMEOUT_S,
    )
    return _verdict_issue(verdict, "slide design review unavailable (claude CLI failed or timed out)")


CONTENT_LAYOUT_MATCH_SYSTEM_PROMPT = (
    "You are checking one section of an auto-generated business slide/report against "
    "itself: the SECTION as the app shows it (its title, subtitle, CONTENT TAB body text and "
    "the titles of the sources it cites) versus the text actually rendered in its LAYOUT TAB. "
    "Judge the layout against the section as a whole — the title and subtitle state its "
    "headline and main point. This is a high-level topic check only — do NOT nitpick wording, "
    "summarization, condensing, bullet-izing, reordering, paraphrasing, or dropped detail; "
    "all of that is expected and fine. Flag an issue ONLY if the layout is about a "
    "noticeably different subject or topic than the content — i.e. they are not talking "
    "about the same thing at all. Do not explain your reasoning, and do not describe "
    "things that match. If there is no such topic mismatch, your entire response must "
    'be just the word "OK" and nothing else — no preamble, no caveats. If the topics do '
    "mismatch, answer in exactly these three lines and nothing else:\n"
    "Content says: <a few words on what the section is about>\n"
    "Layout says: <a few words on what the slide is about>\n"
    "Explanation: <one short sentence in plain everyday language, understandable by someone "
    "who knows nothing about the topic>\n"
    "Do not include the word OK anywhere in your response."
)

# Used instead of CONTENT_LAYOUT_MATCH_SYSTEM_PROMPT when run with --strict-content-layout.
CONTENT_LAYOUT_MATCH_STRICT_SYSTEM_PROMPT = (
    "You are comparing one section of an auto-generated business slide/report against "
    "itself: the SECTION as the app shows it (its title, subtitle, CONTENT TAB body text and "
    "the titles of the sources it cites) versus the text actually rendered in its LAYOUT TAB. "
    "Judge the layout against the section as a whole: the title and subtitle state its main "
    "point, the body holds its facts, and the source list is what it draws on. The layout is expected to condense, bullet, reformat, paraphrase, or drop "
    "minor supporting detail to fit the slide — none of that alone is a defect. Flag ONLY "
    "genuine contextual mismatches between the two: the layout states a fact, figure, or "
    "claim that contradicts the content, the layout includes a claim with no basis anywhere "
    "in the content (hallucinated), or the layout's framing changes the section's main point "
    "or conclusion from what the section's title, subtitle and body say, or the layout attributes "
    'a claim to a source (e.g. a "Source:" line) that matches none of the section\'s sources. '
    'Layout source labels are routinely shortened or reworded ("JPMorganChase LLM Suite blog" '
    "for a longer page title) — only flag a source that plainly isn't in the list. When the "
    "section's source list is empty or absent, skip the source comparison. Do NOT flag normal summarization, reordering, "
    "rewording, or omission of minor secondary detail. Do not explain your reasoning, and do "
    "not describe things that match. If there are no such problems, your entire response must "
    'be just the word "OK" and nothing else — no preamble, no caveats. If there ARE problems, '
    "report each one in exactly these three lines, with a blank line between problems and "
    "nothing else around them:\n"
    "Content says: \"<the relevant words, quoted word-for-word from the section's title, "
    'subtitle, body or source list>"\n'
    'Layout says: "<the conflicting words, quoted word-for-word from the layout text>"\n'
    "Explanation: <one or two short sentences in plain everyday language that someone who "
    "knows nothing about the topic would understand: what is different and why it matters. "
    "No jargon or analyst terms such as prescriptive, framing or basis>\n"
    "Keep each quote to just the words that conflict, not whole paragraphs. When the layout "
    "says something the section has nothing on, write: Content says: (nothing about this). "
    "Do not include the word OK anywhere in your response."
)


def review_content_layout_match(
    title: str, subtitle: str, content_text: str, source_titles: list[str], layout_text: str
) -> str | None:
    if not content_text or not layout_text:
        return None
    if options.strict_content_layout:
        ask = "Compare these two versions of the same deliverable section for contextual mismatches."
        system_prompt = CONTENT_LAYOUT_MATCH_STRICT_SYSTEM_PROMPT
    else:
        ask = "Check whether these two versions of the same deliverable section are about the same topic."
        system_prompt = CONTENT_LAYOUT_MATCH_SYSTEM_PROMPT
    sources = "\n".join(f"- {t}" for t in source_titles) or "(none listed)"
    prompt = (
        f"{ask}\n\nSECTION TITLE:\n{title or '(none)'}\n\nSECTION SUBTITLE:\n{subtitle or '(none)'}\n\n"
        f"CONTENT TAB (section body):\n{content_text}\n\nSECTION SOURCES (titles):\n{sources}\n\n"
        f"LAYOUT TAB (rendered slide text):\n{layout_text}"
    )
    verdict = run_claude(prompt, system_prompt, timeout=CONTENT_LAYOUT_REVIEW_TIMEOUT_S)
    return _verdict_issue(verdict, "content/layout match review unavailable (claude CLI failed or timed out)")
