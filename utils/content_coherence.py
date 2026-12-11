"""Claude reviews of what a deliverable says: each section on its own (Section Coherence), all sections together
(Cross-Section Coherence) and the whole against its brief (Brief Fidelity)."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from utils.report_doc import run_claude

# Whole-deliverable reviews read every section's content at once; generous, but capped so one huge deliverable
# can't blow the claude call's context or timeout.
MAX_DELIVERABLE_CHARS = 60_000

_FINDING_FORMAT = (
    "Every finding MUST quote the offending wording verbatim, copied character-for-character from the "
    "text you were given — findings whose quotes can't be found in the text are discarded automatically, "
    "so never paraphrase, translate, shorten with an ellipsis, or merge quotes. Keep each quote short "
    "(a phrase or one sentence).\n\n"
    "Respond with one line per finding and nothing else, in exactly this format:\n"
    'ISSUE: <CATEGORY> | "<verbatim quote>" | <one short sentence explaining the problem>\n'
    "{extra_format}"
    'If there are no findings, your entire response must be just the word "OK" — no preamble, no caveats.'
)

SECTION_SYSTEM_PROMPT = (
    "You are reviewing ONE section of an auto-generated consulting deliverable, produced by an agentic "
    "pipeline (a content agent writes the section, a layout agent places it on a slide). You get the "
    "section's CONTENT TAB (the agent's prose) and its LAYOUT TAB (a flat dump of the slide's text boxes, "
    "labels and table cells). Any breakdown the section makes — a list of options, segments, drivers, "
    "risks or criteria, a framework, a matrix, a table's rows or columns — should be MECE: mutually "
    "exclusive (no two items cover the same ground) and collectively exhaustive (together they cover the "
    "whole the section says they split up). Flag ONLY these defects:\n"
    "- TECHNICAL_LEAK: pipeline internals that leaked into client-facing text — raw JSON or key/value "
    "dumps, code or markdown syntax shown literally (```, **, ##), template variables ({{x}}, {client_name}), "
    "XML/HTML-like tags, tool or function-call text, agent/node/workflow names, the agent talking about "
    'itself or its instructions ("as an AI", "I will now", "according to my prompt", "the user asked"), '
    "notes to self, TODOs, error messages or stack traces.\n"
    "- ILLOGICAL: a statement or argument that doesn't make sense — a conclusion that doesn't follow from "
    "what precedes it, nonsensical or circular reasoning, a figure that is impossible on its face (e.g. "
    "shares summing far above 100%, a part larger than its whole).\n"
    "- SELF_CONTRADICTION: the section states two things that cannot both be true (different values for "
    "the same figure, opposite recommendations).\n"
    "- TRUNCATED: a sentence in the CONTENT TAB prose that stops mid-thought.\n"
    '- WEAK_TITLE: the section title (after the dash in SECTION:) is a topic label ("Market growth drivers", '
    '"Competitive landscape overview") instead of a sentence stating the section\'s point. Quote the title.\n'
    '- MISSING_FIGURE: a figure the section relies on is shown as "n/a", "N/A", "unknown", "not '
    'available" or left blank instead of a value or a labelled estimate. Not a cell that is genuinely not '
    "applicable in a comparison grid (an option that has no such fee).\n"
    "- MECE_OVERLAP (not mutually exclusive): two items of the same breakdown overlap or are the same "
    'thing under two names, so ground is covered or counted twice (e.g. segments "SMEs" and "companies '
    'under 250 staff" side by side).\n'
    "- MECE_GAP (not collectively exhaustive): the section promises a breakdown and delivers only part of "
    'it ("four options" with three described), or presents a split as complete when it visibly isn\'t (a '
    '"full cost split" whose shares sum well short of 100%). Judge only against what the section itself '
    "sets out; a promise made in one tab and kept in the other counts as kept.\n\n"
    "Shares summing far ABOVE 100% are ILLOGICAL; summing well short in a split presented as complete is "
    "MECE_GAP.\n\n"
    "Do NOT flag: the layout being shorter, condensed, reordered or reworded versus the content (another "
    "check covers that); fragments, labels, axis titles, table cells or bullet stubs in the LAYOUT TAB — "
    "it is a dump of separate boxes, so no flow is expected there; source citations or footnote markers "
    'like [1] or [VERIFY]; boilerplate such as "CONFIDENTIAL" or "CLIENT LOGO"; the language the section '
    "is written in; style, tone, wording preferences, or detail you'd have liked to see (only a part the "
    "section itself promised counts as a MECE_GAP); whether facts are true in the real world. When in "
    "doubt, don't flag.\n\n"
    + _FINDING_FORMAT.format(
        extra_format=(
            "For MECE_OVERLAP give two quotes, one for each overlapping item:\n"
            'ISSUE: MECE_OVERLAP | "<one item>" | "<the item it overlaps>" | <one short sentence explaining '
            "the overlap>\n"
        )
    )
)

DELIVERABLE_SYSTEM_PROMPT = (
    "You are reviewing a whole auto-generated consulting deliverable for coherence ACROSS its sections. "
    "Each section was written by a separate agent, so look for defects that only appear when the sections "
    "are read together. You get every section's heading and content in reading order. A consulting "
    "deliverable should be MECE — mutually exclusive (no two sections, options or categories cover the same "
    "ground) and collectively exhaustive (together they cover everything the deliverable says it covers). "
    "Flag ONLY these defects:\n"
    "- CONTRADICTION: two sections state incompatible things — different values for the same figure, "
    "date or count; opposite assessments or recommendations; a different ranking or prioritisation of the "
    "same items.\n"
    "- INCONSISTENT_ENTITY: the same client, company, product, framework or option is named or defined "
    "inconsistently in a way that changes meaning (a different company, a different scope), not mere "
    "abbreviation.\n"
    "- MECE_OVERLAP (not mutually exclusive): two sections repeat substantially the same content instead of "
    "each adding its own, or a breakdown the deliverable builds across sections (options, segments, drivers, "
    "workstreams, criteria) has items that overlap or are the same thing under two names, so ground is "
    "covered or counted twice.\n"
    "- MECE_GAP (not collectively exhaustive): the deliverable states its own scope or structure — the "
    "options it will compare, the segments or markets it covers, the questions it will answer, the "
    '"three drivers" it names — and the sections together leave part of it unaddressed; or a breakdown '
    "presented as complete visibly misses part of its own whole (shares summing well short of 100%, two "
    'items listed under "three drivers"). Judge only against what the deliverable itself promises, never '
    "against what you think it should have covered. Quote the wording that sets the scope.\n"
    "- DANGLING_REFERENCE: a section refers to an analysis, option, section or figure that no section "
    'contains ("as shown in the scoring above" with no scoring anywhere).\n'
    "- BROKEN_STORYLINE: the recommendation or conclusion is not supported by, or ignores, what the "
    "earlier sections established.\n"
    "- ANSWER_NOT_FIRST: the deliverable makes a recommendation or decision, but the executive summary or "
    "first section doesn't state it — the answer only appears later. Quote the recommendation where it "
    "finally appears. Not for deliverables that make no recommendation.\n"
    "- PLAN_MISMATCH: the plan or roadmap doesn't implement the recommended option, or a plan parameter "
    "(budget envelope, horizon, targets, scope) has different values in different sections.\n"
    "- OUTDATED_TIMELINE: judged against TODAY's date given with the deliverable: a plan, roadmap or "
    'milestone starts or falls in the past, or a period called "current" or "latest" is clearly not the '
    "most recent one.\n\n"
    "A promised part that no section covers is MECE_GAP; a specific analysis or figure referred to as if "
    "it already exists is DANGLING_REFERENCE.\n\n"
    "Do NOT flag: defects confined to a single section (another check covers those); an executive summary "
    "restating later findings — that's its job; normal overlap in context-setting; style, tone, or detail "
    "you'd have liked to see (only a part the deliverable itself promised counts as a MECE_GAP); whether "
    "facts are true in the real world. When in doubt, don't flag.\n\n"
    + _FINDING_FORMAT.format(
        extra_format=(
            "For CONTRADICTION, INCONSISTENT_ENTITY, MECE_OVERLAP and PLAN_MISMATCH give two quotes, one from each section "
            "involved:\n"
            'ISSUE: <CATEGORY> | "<quote from one section>" | "<quote from the other>" | <one short '
            "sentence naming both sections and the problem>\n"
        )
    )
)

UNAVAILABLE_ERROR = "coherence review unavailable (claude CLI failed or timed out)"

_CATEGORY_LABELS = {
    "TECHNICAL_LEAK": "Technical leak",
    "ILLOGICAL": "Illogical",
    "SELF_CONTRADICTION": "Self-contradiction",
    "TRUNCATED": "Truncated sentence",
    "CONTRADICTION": "Contradiction",
    "INCONSISTENT_ENTITY": "Inconsistent entity",
    "MECE_OVERLAP": "MECE overlap",
    "MECE_GAP": "MECE gap",
    "DANGLING_REFERENCE": "Dangling reference",
    "BROKEN_STORYLINE": "Broken storyline",
    "WEAK_TITLE": "Label title",
    "MISSING_FIGURE": "Missing figure",
    "ANSWER_NOT_FIRST": "Answer not up front",
    "PLAN_MISMATCH": "Plan doesn't follow the recommendation",
    "OUTDATED_TIMELINE": "Outdated timeline",
    "INPUT_CONTRADICTED": "Brief input contradicted",
    "INPUT_IGNORED": "Brief input ignored",
}


class CoherenceUnavailable(Exception):
    """The claude CLI failed or timed out — a tooling problem, not a finding about the deliverable."""


@dataclass
class SectionText:
    tag: str
    title: str
    content: str


def _normalize(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().lower()


def _clean_quote(quote: str) -> str:
    quote = quote.strip().strip('"“”').strip()
    return quote.rstrip("…").removesuffix("...").strip()


def _parse(verdict: str, valid_categories: set[str], source_text: str) -> list[str]:
    """Issue messages for every well-formed finding whose quotes all occur in source_text — the model's own
    hallucinated or paraphrased "evidence" is dropped, which is most of what makes LLM judges noisy."""
    haystack = _normalize(source_text)
    issues = []
    for line in verdict.splitlines():
        line = line.strip()
        if not line.upper().startswith("ISSUE:"):
            continue
        parts = [part.strip() for part in line.split(":", 1)[1].split(" | ")]
        if len(parts) < 3:
            continue
        category, quotes, why = parts[0].upper(), [_clean_quote(q) for q in parts[1:-1]], parts[-1]
        if category not in valid_categories or not all(quotes):
            continue
        if not all(_normalize(quote) in haystack for quote in quotes):
            continue
        quoted = " / ".join(f'"{quote}"' for quote in quotes)
        issues.append(f"{_CATEGORY_LABELS[category]}: {quoted} — {why}")
    return issues


def review_section(tag: str, title: str, content_text: str, layout_text: str) -> list[str]:
    if not content_text and not layout_text:
        return []
    prompt = (
        f"Review this section for the listed defects.\n\nSECTION: {tag} — {title}\n\n"
        f"CONTENT TAB:\n{content_text or '(empty)'}\n\nLAYOUT TAB:\n{layout_text or '(empty)'}"
    )
    verdict = run_claude(prompt, SECTION_SYSTEM_PROMPT, timeout=180)
    if verdict is None:
        raise CoherenceUnavailable(f"section {UNAVAILABLE_ERROR}")
    categories = {
        "TECHNICAL_LEAK",
        "ILLOGICAL",
        "SELF_CONTRADICTION",
        "TRUNCATED",
        "WEAK_TITLE",
        "MISSING_FIGURE",
        "MECE_OVERLAP",
        "MECE_GAP",
    }
    return _parse(verdict, categories, f"{title}\n{content_text}\n{layout_text}")


def review_deliverable(sections: list[SectionText]) -> list[str]:
    sections = [s for s in sections if s.content]
    if len(sections) < 2:
        return []
    body = "\n\n".join(f"## Section {i}: {s.tag} — {s.title}\n{s.content}" for i, s in enumerate(sections, start=1))
    today = datetime.now(UTC).date().isoformat()
    prompt = f"Review this deliverable for cross-section defects. TODAY is {today}.\n\n{body[:MAX_DELIVERABLE_CHARS]}"
    verdict = run_claude(prompt, DELIVERABLE_SYSTEM_PROMPT, timeout=300)
    if verdict is None:
        raise CoherenceUnavailable(f"cross-section {UNAVAILABLE_ERROR}")
    categories = {
        "CONTRADICTION",
        "INCONSISTENT_ENTITY",
        "MECE_OVERLAP",
        "MECE_GAP",
        "DANGLING_REFERENCE",
        "BROKEN_STORYLINE",
        "ANSWER_NOT_FIRST",
        "PLAN_MISMATCH",
        "OUTDATED_TIMELINE",
    }
    return _parse(verdict, categories, body)


BRIEF_SYSTEM_PROMPT = (
    "You are checking an auto-generated consulting deliverable against the BRIEF it was generated from (the "
    "client's request, plus any scope fields). Flag ONLY these defects:\n"
    "- INPUT_CONTRADICTED: the deliverable alters or contradicts something the brief states — a different "
    "figure, a different client, country, segment, product or regulation than the brief's, a scope the brief "
    "puts out of scope treated as in scope. Quote the DELIVERABLE.\n"
    "- INPUT_IGNORED: a load-bearing part of the brief — an expected output, a scope item, an analysis it "
    "asks for — is not addressed anywhere in the deliverable. Quote the BRIEF wording that asks for it.\n\n"
    "Do NOT flag: normal elaboration beyond the brief; wording or ordering choices; detail you'd have liked; "
    "parts of the brief the deliverable covers in other words. When in doubt, don't flag.\n\n"
    + _FINDING_FORMAT.format(extra_format="")
)


def review_brief(brief: str, scope: dict, sections: list[SectionText]) -> list[str]:
    """Criteria G3 (no input contradiction) and G9 (input use): the deliverable against its own brief."""
    sections = [s for s in sections if s.content]
    if not brief.strip() or not sections:
        return []
    scope_lines = "\n".join(
        f"- {key.replace('_', ' ')}: {', '.join(value) if isinstance(value, list) else value}"
        for key, value in scope.items()
    )
    brief_text = brief + (f"\nScope fields:\n{scope_lines}" if scope_lines else "")
    body = "\n\n".join(f"## Section {i}: {s.tag} — {s.title}\n{s.content}" for i, s in enumerate(sections, start=1))
    body = body[:MAX_DELIVERABLE_CHARS]
    verdict = run_claude(f"BRIEF:\n{brief_text}\n\nDELIVERABLE:\n{body}", BRIEF_SYSTEM_PROMPT, timeout=300)
    if verdict is None:
        raise CoherenceUnavailable(f"brief fidelity {UNAVAILABLE_ERROR}")
    # each category quotes a different text, so each is checked against its own
    return _parse(verdict, {"INPUT_CONTRADICTED"}, body) + _parse(verdict, {"INPUT_IGNORED"}, brief_text)
