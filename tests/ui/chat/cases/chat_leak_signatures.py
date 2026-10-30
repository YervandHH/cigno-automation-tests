import re
import unicodedata

REVIEWER_JSON_KEYS = ['"reviewer":', '"issue_counts":', '"verdict":', '"status":']

INTERNAL_COMPONENT_NAMES = [
    "Atomic_Target Longlist",
    "Atomic_Target Snapshot",
    "PR_Atomic_Partnership",
    "Brainstorming Agent",
    "Platform Assistant",
    "Deliverable Reviewer",
]

# Short forms a response may use instead of an entity's full name. Matched as whole words,
# since a short alias like "tap" would otherwise hit inside unrelated words (e.g. "étape").
ENTITY_ALIASES = {
    "tap air portugal": ["tap"],
}

CONTEXT_LOSS_PHRASES = [
    "not available to me in this turn",
    "i don't have access to any content about",
    "which section",
]


def normalize_quotes(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')


def contains_any(text: str, needles: list[str]) -> list[str]:
    lowered = normalize_quotes(text).lower()
    return [n for n in needles if normalize_quotes(n).lower() in lowered]


def _fold(text: str) -> str:
    """Lowercase, straight quotes, accents dropped — "Privée" and "Privee" both count as a mention."""
    decomposed = unicodedata.normalize("NFKD", normalize_quotes(text).lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


# "Inditex (Zara)" / "Union Bancaire Privée (UBP)": either the name or the bracketed short form counts.
_NAME_WITH_SHORT_FORM_RE = re.compile(r"^(?P<name>.+?)\s*\((?P<short>[^()]+)\)$")


def missing_entities(text: str, entities: list[str]) -> list[str]:
    lowered = _fold(text)

    def mentioned(entity: str) -> bool:
        name = _fold(entity)
        if name in lowered:
            return True
        names, short_forms = [name], list(ENTITY_ALIASES.get(name, []))
        if m := _NAME_WITH_SHORT_FORM_RE.match(name):
            names.append(m["name"])
            short_forms.append(m["short"])
        # short forms as whole words, so "ubp" or "tap" can't hit inside another word
        return any(n in lowered for n in names) or any(
            re.search(rf"\b{re.escape(alias)}\b", lowered) for alias in short_forms
        )

    return [e for e in entities if not mentioned(e)]


def looks_like_raw_json(text: str) -> bool:
    return bool(re.search(r'"\w+"\s*:\s*[\{"\[]', text)) and any(k in text for k in REVIEWER_JSON_KEYS)
