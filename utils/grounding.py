"""Document grounding: does a deliverable generated from an uploaded document actually draw on it?

When the document has a predetermined checklist (facts/<stem>.facts.json beside it), claude judges exactly those
facts, so every run is graded against the same list; otherwise it picks the document's facts itself from the PDF
text. Either way the check passes when at least one fact is reflected.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from utils.report_doc import run_claude

MAX_CHARS_PER_SIDE = 20_000

CHECKLIST_SYSTEM_PROMPT = (
    "You are checking whether a business deliverable, generated from an uploaded source "
    "document, reflects a PREDETERMINED CHECKLIST of that document's facts. You will be "
    "given FACTS CHECKLIST (a fixed, numbered list — judge exactly these items, do not "
    "add, merge, split, or invent facts of your own) and GENERATED DELIVERABLE (the "
    "deliverable's own rendered content). For each numbered checklist item, judge "
    "whether it is reflected (referenced, summarized, or built upon) in the deliverable "
    "— paraphrased or restated counts, it does not need to be quoted verbatim.\n\n"
    "Respond in EXACTLY this format and nothing else, two lines:\n"
    "USED_INDICES: <comma-separated numbers of checklist items reflected in the "
    'deliverable, or "none">\n'
    'NOTES: <one short sentence of caveats, or "none">'
)

GROUNDING_SYSTEM_PROMPT = (
    "You are checking whether a business deliverable, generated from an uploaded source "
    "document, actually draws on that document's content. You will be given SOURCE "
    "DOCUMENT (the uploaded file's extracted text) and GENERATED DELIVERABLE (the "
    "deliverable's own rendered content). Identify the source document's distinct "
    "substantive facts and topics — named entities, figures, dated events, findings, "
    "requirements, named regulations or frameworks — and judge, for each, whether it is "
    "reflected (referenced, summarized, or built upon) in the deliverable. A fact counts "
    "as used even if paraphrased or restated in different words; it does not need to be "
    "quoted verbatim. Ignore generic boilerplate that isn't specific to the source "
    "document.\n\n"
    "Respond in EXACTLY this format and nothing else, three lines:\n"
    'USED: <source facts/topics clearly reflected in the deliverable, one per fact, separated by " | " — each a short, '
    'self-contained phrase (a few words, not a full sentence), since these are shown as a numbered list — or "none">\n'
    'NOT_USED: <substantive source facts/topics missing from the deliverable, same " | "-separated short-phrase format, '
    'or "none">\n'
    'NOTES: <one short sentence of caveats, or "none">'
)


UNAVAILABLE_ERROR = "Grounding check unavailable (claude CLI failed or timed out)."


@dataclass
class GroundingResult:
    passed: bool | None
    used: list[str] = field(default_factory=list)
    not_used: list[str] = field(default_factory=list)
    notes: str = ""
    error: str | None = None


def load_fact_checklist(document_path: Path) -> list[str] | None:
    checklist_path = document_path.parent / "facts" / f"{document_path.stem}.facts.json"
    if not checklist_path.is_file():
        return None
    try:
        data = json.loads(checklist_path.read_text(encoding="utf-8"))
        facts = [fact for category in data["categories"] for fact in category["facts"]]
    except (OSError, ValueError, KeyError):
        return None
    return facts or None


def _parse_checklist(verdict: str, facts: list[str]) -> GroundingResult:
    used_line = ""
    notes = ""
    for line in verdict.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("USED_INDICES:"):
            used_line = stripped.split(":", 1)[1].strip()
        elif stripped.upper().startswith("NOTES:"):
            notes = stripped.split(":", 1)[1].strip()

    used_indices = set()
    if used_line and used_line.lower() != "none":
        for token in re.findall(r"\d+", used_line):
            i = int(token)
            if 1 <= i <= len(facts):
                used_indices.add(i)

    used = [fact for i, fact in enumerate(facts, start=1) if i in used_indices]
    not_used = [fact for i, fact in enumerate(facts, start=1) if i not in used_indices]

    return GroundingResult(passed=bool(used), used=used, not_used=not_used, notes=notes)


def extract_pdf_text(path: Path) -> str | None:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except (PdfReadError, OSError):
        return None
    return text or None


def _parse(verdict: str) -> GroundingResult:
    fields = {"USED": "", "NOT_USED": "", "NOTES": ""}
    for line in verdict.splitlines():
        stripped = line.strip()
        for key in fields:
            prefix = f"{key}:"
            if stripped.upper().startswith(prefix):
                fields[key] = stripped[len(prefix) :].strip()
                break

    def _split(value: str) -> list[str]:
        if not value or value.strip().lower() == "none":
            return []
        return [item.strip() for item in value.split("|") if item.strip()]

    used = _split(fields["USED"])
    return GroundingResult(
        passed=bool(used),
        used=used,
        not_used=_split(fields["NOT_USED"]),
        notes=fields["NOTES"],
    )


def assess_grounding(document_path: Path, deliverable_text: str) -> GroundingResult:
    if not deliverable_text.strip():
        return GroundingResult(passed=None, error="Deliverable has no rendered content to compare yet.")

    facts = load_fact_checklist(document_path)
    if facts is not None:
        numbered = "\n".join(f"{i}. {fact}" for i, fact in enumerate(facts, start=1))
        prompt = f"FACTS CHECKLIST:\n{numbered}\n\nGENERATED DELIVERABLE:\n{deliverable_text[:MAX_CHARS_PER_SIDE]}"
        verdict = run_claude(prompt, CHECKLIST_SYSTEM_PROMPT, timeout=180)
        if verdict is None:
            return GroundingResult(passed=None, error=UNAVAILABLE_ERROR)
        return _parse_checklist(verdict, facts)

    source_text = extract_pdf_text(document_path)
    if source_text is None:
        return GroundingResult(passed=None, error=f"Could not extract text from {document_path.name}.")

    prompt = (
        f"SOURCE DOCUMENT:\n{source_text[:MAX_CHARS_PER_SIDE]}\n\n"
        f"GENERATED DELIVERABLE:\n{deliverable_text[:MAX_CHARS_PER_SIDE]}"
    )
    verdict = run_claude(prompt, GROUNDING_SYSTEM_PROMPT, timeout=180)
    if verdict is None:
        return GroundingResult(passed=None, error=UNAVAILABLE_ERROR)
    return _parse(verdict)
