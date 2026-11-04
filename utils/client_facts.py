"""Client facts check (criterion C2 of the Agent QA Lifecycle doc: basic client facts correct and current).

Each brief's client has a facts file of current, web-verified facts — ownership, leadership, latest reported figures,
recent corporate events — each with the page it was taken from and an as-of date. The daily check compares a
deliverable against that fixed file (cheap and stable run to run); the file itself is re-researched with web search
once it is older than MAX_AGE_DAYS (scripts/refresh_client_facts.py, or automatically by the collector).
"""

import json
import re
from datetime import UTC, date, datetime

from utils import config
from utils.content_coherence import MAX_DELIVERABLE_CHARS, SectionText, _clean_quote, _normalize
from utils.deliverable_prompts import brief_for_question
from utils.report_doc import run_claude
from utils.slug import param_id as slugify

FACTS_DIR = config.ROOT_DIR / "tests" / "ui" / "deliverables" / "fixtures" / "client_facts"
MAX_AGE_DAYS = 30
MIN_FACTS = 8

RESEARCH_SYSTEM_PROMPT = (
    "You are building a fact sheet of CURRENT, VERIFIED basic facts about one company, used to check "
    "consulting deliverables written about it. Today is {today}. Use web search, then OPEN the pages you take "
    "facts from — a search snippet is not a source. Prefer official sources: the company's own investor "
    "relations pages, annual and quarterly reports, press releases, regulator and stock-exchange filings; "
    "reputable financial press only when no official page has the fact.\n\n"
    "Collect 12 to 20 facts of these kinds, only ones you confirmed on a page you opened:\n"
    "- legal name, headquarters, listing (exchanges, ticker), ownership or major shareholders\n"
    "- current CEO and chair, with the date they took office when stated\n"
    "- group structure: divisions or business units as the company currently reports them\n"
    "- latest reported key figures (revenue or operating income, net profit, total assets or invested assets / "
    "AuM where relevant, headcount), each with its exact reporting period\n"
    "- corporate events of the last 3 years (mergers, acquisitions, disposals, major regulatory actions), dated\n\n"
    "Each fact is one short self-contained sentence with its figure, unit and period, e.g. "
    '"Net profit attributable to shareholders: USD 5.1bn for FY2024". Always use the MOST RECENT published '
    "period. Do not include forecasts, ratings opinions or anything you could not confirm; leave out a "
    "fact you only saw in a search snippet rather than add it with a caveat.\n\n"
    "Respond with ONLY a JSON object, no prose and no code fence, in exactly this shape:\n"
    '{{"client": "<company name>", "facts": [{{"fact": "<sentence>", "source": "<URL of the page you opened>", '
    '"as_of": "<period or date the fact refers to>"}}]}}'
)

REVIEW_SYSTEM_PROMPT = (
    "You are checking an auto-generated consulting deliverable about the client {client} against a "
    "VERIFIED FACTS list: current facts about {client}, each confirmed on an official or reputable source. "
    "Flag ONLY statements in the deliverable about {client} itself that disagree with a listed fact:\n"
    "- WRONG_FACT: the deliverable states a different value, name, date, owner or structure than the listed "
    "fact (e.g. a different CEO, headquarters, division list, or figure for the same period).\n"
    "- OUTDATED_FACT: the deliverable presents an older value as the current or latest one when the list has a "
    'more recent one (e.g. FY2022 revenue called "latest" when FY2024 is listed, a former CEO named as '
    "current).\n\n"
    "Do NOT flag: anything about other companies, the market or the industry; statements the list doesn't "
    "cover (absence from the list is not an error); figures for an explicitly different, clearly labelled "
    "period; rounding (USD 5.1bn vs 5.08bn); estimates, targets or forecasts that are labelled as such; "
    "wording or style. When in doubt, don't flag.\n\n"
    "Every finding MUST quote the deliverable verbatim, copied character-for-character — findings whose "
    "quote can't be found in the deliverable are discarded automatically, so never paraphrase, translate, "
    "shorten with an ellipsis, or merge quotes. Keep each quote short (a phrase or one sentence).\n\n"
    "Respond with one line per finding and nothing else, in exactly this format:\n"
    'ISSUE: <WRONG_FACT or OUTDATED_FACT> | <number of the listed fact> | "<verbatim quote>" | <one short '
    "sentence explaining the disagreement>\n"
    'If there are no findings, your entire response must be just the word "OK" — no preamble, no caveats.'
)

UNAVAILABLE_ERROR = "client facts review unavailable (claude CLI failed or timed out)"
RESEARCH_FAILED_ERROR = "client facts research failed (claude CLI failed, timed out or returned no usable facts)"

_CATEGORY_LABELS = {"WRONG_FACT": "Wrong client fact", "OUTDATED_FACT": "Outdated client fact"}


class ClientFactsUnavailable(Exception):
    """The claude CLI failed or timed out — a tooling problem, not a finding about the deliverable."""


def client_for_question(question: str | None) -> str | None:
    """The dataset brief's client for a manifest case — the manifest records the brief text, not the client."""
    brief = brief_for_question(question)
    return brief.client if brief else None


def facts_path(client: str):
    return FACTS_DIR / f"{slugify(client)}.facts.json"


def load(client: str) -> dict | None:
    try:
        data = json.loads(facts_path(client).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if data.get("facts") else None


def is_stale(data: dict | None) -> bool:
    if not data:
        return True
    try:
        verified = date.fromisoformat(data["verified_at"])
    except (KeyError, TypeError, ValueError):
        return True
    return (datetime.now(UTC).date() - verified).days > MAX_AGE_DAYS


def _parse_research(verdict: str) -> list[dict]:
    match = re.search(r"\{.*\}", verdict, re.S)
    if not match:
        return []
    try:
        raw = json.loads(match.group(0)).get("facts") or []
    except (ValueError, AttributeError):
        return []
    facts = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fact, source, as_of = (str(item.get(k) or "").strip() for k in ("fact", "source", "as_of"))
        if fact and source.startswith(("http://", "https://")):  # a fact without the page it came from isn't verified
            facts.append({"fact": fact, "source": source, "as_of": as_of})
    return facts


def refresh(client: str) -> dict:
    """Re-research the client's facts with web search and overwrite its facts file. Keeps the old file and raises
    ClientFactsUnavailable when the research fails or returns too few sourced facts."""
    today = datetime.now(UTC).date().isoformat()
    verdict = run_claude(
        f"Build the verified fact sheet for: {client}",
        RESEARCH_SYSTEM_PROMPT.format(today=today),
        timeout=900,
        allow_web=True,
    )
    facts = _parse_research(verdict or "")
    if len(facts) < MIN_FACTS:
        raise ClientFactsUnavailable(f"{client}: {RESEARCH_FAILED_ERROR} — got {len(facts)} sourced fact(s)")
    data = {"client": client, "verified_at": today, "facts": facts}
    FACTS_DIR.mkdir(parents=True, exist_ok=True)
    facts_path(client).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data


def _parse_review(verdict: str, facts: list[dict], source_text: str) -> list[str]:
    haystack = _normalize(source_text)
    issues = []
    for line in verdict.splitlines():
        line = line.strip()
        if not line.upper().startswith("ISSUE:"):
            continue
        parts = [part.strip() for part in line.split(":", 1)[1].split(" | ")]
        if len(parts) != 4:
            continue
        category, number, quote, why = parts[0].upper(), parts[1], _clean_quote(parts[2]), parts[3]
        if category not in _CATEGORY_LABELS or not quote or _normalize(quote) not in haystack:
            continue
        index = int(number) - 1 if number.isdigit() else -1
        if not 0 <= index < len(facts):
            continue
        fact = facts[index]
        as_of = f", as of {fact['as_of']}" if fact.get("as_of") else ""
        issues.append(
            f'{_CATEGORY_LABELS[category]}: "{quote}" — {why} Verified: {fact["fact"]} ({fact["source"]}{as_of})'
        )
    return issues


def review(client: str, sections: list[SectionText]) -> list[str]:
    data = load(client)
    sections = [s for s in sections if s.content]
    if not data or not sections:
        return []
    facts = data["facts"]
    numbered = "\n".join(f"{i}. {f['fact']} (as of {f.get('as_of') or 'n/a'})" for i, f in enumerate(facts, start=1))
    body = "\n\n".join(f"## Section {i}: {s.tag} — {s.title}\n{s.content}" for i, s in enumerate(sections, start=1))
    body = body[:MAX_DELIVERABLE_CHARS]
    prompt = f"VERIFIED FACTS about {client}:\n{numbered}\n\nDELIVERABLE:\n{body}"
    verdict = run_claude(prompt, REVIEW_SYSTEM_PROMPT.format(client=client), timeout=300)
    if verdict is None:
        raise ClientFactsUnavailable(UNAVAILABLE_ERROR)
    return _parse_review(verdict, facts, body)
