import random

from tests.ui.chat.cases.multiturn_context_cases import BANKS, REGULATORY_CONTEXTS
from tests.ui.chat.cases.seeding import generate_cases
from utils.slug import slug

TRIGGERING_EVENTS = [
    "a cross-border acquisition",
    "a major competitor's collapse",
    "an expansion into a new booking centre",
    "a core banking system migration",
    "a leadership change at board level",
]

SEED_ENV_VAR = "REGULATORY_CASE_SEED"


def _event_triggered_case(rng: random.Random) -> dict:
    bank = rng.choice(BANKS)
    event = rng.choice(TRIGGERING_EVENTS)
    ctx = rng.choice(REGULATORY_CONTEXTS)
    regime = ctx["regimes"][0]
    return {
        "id": f"event-triggered-{slug(bank)}-{slug(regime)}",
        "prompt": f"Draft the {regime} workstreams for {bank} after {event}.",
    }


CASE_GENERATORS = [
    _event_triggered_case,
]


def make_random_cases(count: int) -> list[dict]:
    return generate_cases(SEED_ENV_VAR, CASE_GENERATORS, count)
